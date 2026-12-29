"""Discovery and pairing use Home Assistant's Supervisor connection."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

HA_TEST_STACK = (
    importlib.util.find_spec("homeassistant") is not None
    and importlib.util.find_spec("pytest_homeassistant_custom_component") is not None
)

if HA_TEST_STACK:
    from aiohasupervisor.exceptions import SupervisorConnectionError  # noqa: E402
    from homeassistant.config_entries import ConfigEntryState  # noqa: E402
    from homeassistant.exceptions import ConfigEntryNotReady  # noqa: E402
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service  # noqa: E402

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
if HA_TEST_STACK:
    spec = importlib.util.spec_from_file_location(
        "supervisor_transport_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    integration = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = integration
    spec.loader.exec_module(integration)
    discovery = sys.modules["supervisor_transport_ha_test.discovery"]

WORKER = "local_codex_cli_worker"
SUPERVISOR_TOKEN_VARIABLE = "SUPERVISOR_TOKEN"
NEEDS_THE_STACK = pytest.mark.skipif(not HA_TEST_STACK, reason="The Home Assistant test stack is not installed")


@pytest.fixture
def addons(monkeypatch):
    """Supervisor's app list, with one other app and the worker, and no Supervisor token in the environment."""
    monkeypatch.delenv(SUPERVISOR_TOKEN_VARIABLE, raising=False)
    fake = SimpleNamespace(
        list=AsyncMock(return_value=[SimpleNamespace(slug="core_other", name="Other app"),
                                     SimpleNamespace(slug=WORKER, name="Codex")]),
        addon_info=AsyncMock(return_value=SimpleNamespace(slug=WORKER, name="Codex", hostname="worker-host")),
    )
    with patch.object(discovery, "get_supervisor_client", return_value=SimpleNamespace(addons=fake)):
        yield fake


@NEEDS_THE_STACK
async def test_discovery_pairs_only_the_worker_and_uses_the_address_that_answers(hass, addons):
    """Only the worker's details are read, it gets the new token, and the second address is used when the first fails."""
    pairings = async_mock_service(hass, "hassio", "app_stdin")
    tried = []

    def client(session, base_url, api_token):
        """A worker client whose first address does not answer."""
        tried.append(base_url)
        error = discovery.CodexCliApiError("no answer") if len(tried) == 1 else None
        return SimpleNamespace(status=AsyncMock(side_effect=error, return_value={}))

    with patch.object(discovery, "CodexCliApiClient", side_effect=client):
        worker = await discovery.async_discover_worker(hass, Mock())

    addons.addon_info.assert_awaited_once_with(WORKER)
    assert tried == ["http://worker-host:9123", "http://local-codex-cli-worker:9123"]
    assert worker.base_url == tried[1]
    assert worker.api_token
    assert [call.data for call in pairings] == [
        {"app": WORKER, "input": {"command": "set_api_token", "token": worker.api_token}}]


@NEEDS_THE_STACK
@pytest.mark.parametrize("method", ["list", "addon_info"])
async def test_setup_is_retried_when_supervisor_does_not_answer(hass, addons, method):
    """A failed Supervisor read makes Home Assistant try the setup again later, and pairs nothing."""
    pairings = async_mock_service(hass, "hassio", "app_stdin")
    getattr(addons, method).side_effect = SupervisorConnectionError("fixture")
    entry = MockConfigEntry(domain="codex_cli", state=ConfigEntryState.SETUP_IN_PROGRESS)
    entry.add_to_hass(hass)
    with pytest.raises(ConfigEntryNotReady):
        await integration.async_setup_entry(hass, entry)
    assert not pairings
