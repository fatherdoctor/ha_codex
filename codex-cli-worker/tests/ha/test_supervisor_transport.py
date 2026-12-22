"""Discovery and the Core log view reach Supervisor through Home Assistant's own connection."""
import importlib.util
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohasupervisor.exceptions import SupervisorConnectionError
from aiohttp import ClientError, ClientPayloadError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service
from yarl import URL

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "supervisor_transport_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
integration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = integration
spec.loader.exec_module(integration)
discovery = sys.modules["supervisor_transport_ha_test.discovery"]
core_logs = sys.modules["supervisor_transport_ha_test.core_logs"]

WORKER = "local_codex_cli_worker"


@pytest.fixture
def addons(monkeypatch):
    """Supervisor's app list, with one other app and the worker, and no Supervisor token in the environment."""
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    fake = SimpleNamespace(
        list=AsyncMock(return_value=[SimpleNamespace(slug="core_other", name="Other app"),
                                     SimpleNamespace(slug=WORKER, name="Codex")]),
        addon_info=AsyncMock(return_value=SimpleNamespace(slug=WORKER, name="Codex", hostname="worker-host")),
    )
    with patch.object(discovery, "get_supervisor_client", return_value=SimpleNamespace(addons=fake)):
        yield fake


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


class FakeSession:
    """An HTTP session with one log answer: it can fail before the answer or in the middle of the body."""

    def __init__(self, status=200, body=b"", connect_error=None, read_error=None):
        """Keep the answer to give."""
        self.status, self.body = status, body
        self.connect_error, self.read_error = connect_error, read_error
        self.requests = []

    @asynccontextmanager
    async def get(self, url, **options):
        """Record the request, then answer or fail."""
        self.requests.append((str(url), options))
        if self.connect_error:
            raise self.connect_error
        yield SimpleNamespace(status=self.status, content=SimpleNamespace(iter_chunked=self.chunks))

    async def chunks(self, size):
        """Yield the body in pieces, then the read error if there is one."""
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]
        if self.read_error:
            raise self.read_error


FAILED = {"error": "Could not read Core logs from Supervisor"}


@pytest.mark.parametrize("own_connection", [True, False], ids=["core-connection", "before-2026.12"])
@pytest.mark.parametrize("answer,status,result", [
    ({"body": b"log line"}, 200, {"text": "log line", "truncated": False}),
    ({"body": b"x" * 32768}, 200, {"text": "x" * 32768, "truncated": False}),
    ({"body": b"x" * 50000}, 200, {"text": "x" * 32768, "truncated": True}),
    ({"status": 500}, 502, {"error": "Log read returned HTTP 500"}),
    ({"connect_error": ClientError("fixture")}, 502, FAILED),
    ({"connect_error": TimeoutError()}, 502, FAILED),
    ({"body": b"part", "read_error": ClientPayloadError("fixture")}, 502, FAILED),
], ids=["short", "at-limit", "over-limit", "http-500", "client-error", "timeout", "broken-body"])
async def test_core_log_read(hass, hass_client, monkeypatch, own_connection, answer, status, result):
    """Logs are cut at 32768 bytes, and every failure is a 502, with Core's connection and on an older Core."""
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain="codex_cli", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(worker_token="paired-worker")
    hass.http.register_view(core_logs.DiagnosticView(hass))
    client = await hass_client()
    session = FakeSession(**answer)
    if own_connection:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        connection = SimpleNamespace(session=session, base_url=URL("http://localhost"), auth_headers={})
        monkeypatch.setattr(core_logs, "get_supervisor_connection", lambda hass: connection)
        url, headers = "http://localhost/core/logs", {}
    else:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "fixture-token")
        monkeypatch.setattr(core_logs, "get_supervisor_connection", None)
        monkeypatch.setattr(core_logs, "async_get_clientsession", lambda hass: session)
        url, headers = "http://supervisor/core/logs", {"Authorization": "Bearer fixture-token"}

    refused = await client.post(core_logs.DiagnosticView.url, json={"worker_token": "wrong", "target": "core"})
    assert refused.status == 403
    assert not session.requests

    response = await client.post(core_logs.DiagnosticView.url,
                                 json={"worker_token": "paired-worker", "target": "core"})
    assert response.status == status
    assert await response.json() == result
    if status == 200:
        assert response.headers["Cache-Control"] == "no-store"
    [(asked, options)] = session.requests
    assert asked == url
    assert options["headers"] == headers
    assert options["params"] == {"lines": 100}
    assert options["allow_redirects"] is False


def no_supervisor(hass):
    """Fail as Core's own connection does without the SUPERVISOR variable."""
    raise KeyError("SUPERVISOR")


@pytest.mark.parametrize("connection", [no_supervisor, None], ids=["core-connection", "before-2026.12"])
async def test_core_log_read_without_supervisor_is_unavailable(hass, hass_client, monkeypatch, connection):
    """Home Assistant without a Supervisor answers 503."""
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain="codex_cli", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(worker_token="paired-worker")
    hass.http.register_view(core_logs.DiagnosticView(hass))
    client = await hass_client()
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr(core_logs, "get_supervisor_connection", connection)
    response = await client.post(core_logs.DiagnosticView.url,
                                 json={"worker_token": "paired-worker", "target": "core"})
    assert response.status == 503
