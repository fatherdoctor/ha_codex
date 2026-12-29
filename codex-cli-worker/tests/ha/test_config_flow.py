"""Exercise the real config flow with Home Assistant and synthetic worker discovery."""

import importlib.util
import json
import sys
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    async_mock_service,
    mock_integration,
    mock_platform,
)

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "config_flow_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
integration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = integration
spec.loader.exec_module(integration)
flow = importlib.import_module(f"{spec.name}.config_flow")
worker_discovery = importlib.import_module(f"{spec.name}.discovery")
MANIFEST = json.loads((ROOT / "manifest.json").read_text())
ENGLISH = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
DOMAIN = MANIFEST["domain"]
WORKER_DATA = {"base_url": "http://worker"}


@pytest.fixture
def discovery(hass: HomeAssistant) -> Generator[AsyncMock]:
    """Keep config-entry setup and discovery offline; run the actual flow manager."""
    mock_integration(
        hass,
        MockModule(
            DOMAIN,
            async_setup_entry=AsyncMock(return_value=True),
            partial_manifest={
                "config_flow": MANIFEST["config_flow"],
                "single_config_entry": MANIFEST["single_config_entry"],
            },
        ),
        top_level_files={"config_flow.py"},
    )
    mock_platform(hass, f"{DOMAIN}.config_flow", flow)
    # Each test module loads its own copy of the integration, and every copy of
    # CodexCliConfigFlow registers itself as the handler for the domain. The flow
    # manager uses whichever copy loaded last, so pin the handler to this module's
    # copy; otherwise the patch below would not reach the flow under test.
    with (
        patch.dict(config_entries.HANDLERS, {DOMAIN: flow.CodexCliConfigFlow}),
        patch.object(
            flow,
            "async_discover_worker",
            return_value=SimpleNamespace(**WORKER_DATA),
        ) as discover,
    ):
        yield discover


async def _start_flow(hass: HomeAssistant, source: str) -> dict:
    """Start a setup flow; a Supervisor discovery first shows its confirm form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}
    )
    if source == config_entries.SOURCE_HASSIO:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "hassio_confirm"
        assert result["errors"] == {}
        assert hass.config_entries.async_entries(DOMAIN) == []
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    return result


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
)
async def test_discovery_creates_one_entry(
    hass: HomeAssistant, discovery: AsyncMock, source: str
) -> None:
    """Both setup entry points discover the worker without requesting credentials."""
    result = await _start_flow(hass, source)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Codex"
    assert result["data"] == WORKER_DATA
    assert result["result"].unique_id == DOMAIN
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    discovery.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "error_key"),
    [
        (flow.CodexCliApiError, "cannot_connect"),
        (flow.CodexCliAuthError, "invalid_auth"),
    ],
)
async def test_user_error_then_retry(
    hass: HomeAssistant, discovery: AsyncMock, error: type[Exception], error_key: str
) -> None:
    """Failed discovery shows an empty retry form and never stores credentials."""
    discovery.side_effect = error("synthetic discovery failure")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error_key}
    assert result["data_schema"]({}) == {}
    assert hass.config_entries.async_entries(DOMAIN) == []

    discovery.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == WORKER_DATA
    assert result["result"].unique_id == DOMAIN
    assert result["title"] == "Codex"
    assert discovery.await_count == 2


@pytest.mark.parametrize(
    ("failure", "error_key"),
    [
        ("supervisor", "supervisor_unavailable"),
        ("pairing", "worker_pairing_failed"),
        ("installation", "app_not_installed"),
        ("worker", "worker_unavailable"),
    ],
)
async def test_discovery_failures_have_distinct_form_messages(
    hass: HomeAssistant, discovery: AsyncMock, caplog: pytest.LogCaptureFixture,
    failure: str, error_key: str,
) -> None:
    """Show a specific translated error for each failure at the pairing boundaries."""
    addon = SimpleNamespace(slug="codex_cli_worker", name="Codex", hostname="worker")
    addons = SimpleNamespace(
        list=AsyncMock(
            return_value=[] if failure == "installation" else [addon],
            side_effect=LookupError("Supervisor unavailable") if failure == "supervisor" else None,
        ),
        addon_info=AsyncMock(return_value=addon),
    )
    if failure != "pairing":
        async_mock_service(hass, "hassio", "app_stdin")
    client = SimpleNamespace(status=AsyncMock(side_effect=flow.CodexCliApiError("No status")))
    discovery.side_effect = worker_discovery.async_discover_worker
    with (
        patch.object(worker_discovery, "get_supervisor_client", return_value=SimpleNamespace(addons=addons)),
        patch.object(worker_discovery, "CodexCliApiClient", return_value=client),
    ):
        result = await _start_flow(hass, config_entries.SOURCE_USER)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error_key}
    messages = ENGLISH["config"]["error"]
    message = messages[error_key].strip()
    assert message
    assert sum(text.strip() == message for text in messages.values()) == 1
    assert sum(record.name == flow.__name__ for record in caplog.records) == 1


@pytest.mark.parametrize(
    ("error", "error_key"),
    [
        (flow.CodexCliApiError, "cannot_connect"),
        (flow.CodexCliAuthError, "invalid_auth"),
    ],
)
async def test_hassio_discovery_failure_keeps_confirm_form(
    hass: HomeAssistant, discovery: AsyncMock, error: type[Exception], error_key: str
) -> None:
    """A failed confirm after Supervisor discovery shows the error and adds no entry.

    Confirming again once the worker answers adds the entry from the same form.
    """
    discovery.side_effect = error("synthetic discovery failure")
    result = await _start_flow(hass, config_entries.SOURCE_HASSIO)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": error_key}
    assert hass.config_entries.async_entries(DOMAIN) == []
    discovery.assert_awaited_once()

    discovery.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == WORKER_DATA
    assert result["result"].unique_id == DOMAIN
    assert result["title"] == "Codex"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert discovery.await_count == 2


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
)
async def test_single_entry_aborts_before_discovery(
    hass: HomeAssistant, discovery: AsyncMock, source: str
) -> None:
    """An existing entry prevents either setup path from contacting the worker."""
    entry = MockConfigEntry(domain=DOMAIN, data=WORKER_DATA, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    discovery.assert_not_awaited()


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
)
async def test_flow_unique_id_guard_also_refuses_duplicate(
    hass: HomeAssistant, discovery: AsyncMock, source: str
) -> None:
    """Exercise the flow's own guard independently of Core's single-entry shortcut."""
    entry = MockConfigEntry(domain=DOMAIN, data=WORKER_DATA, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    handler = flow.CodexCliConfigFlow()
    handler.hass = hass
    handler.handler = DOMAIN
    handler.context = {"source": source}
    with pytest.raises(AbortFlow) as abort:
        if source == config_entries.SOURCE_USER:
            await handler.async_step_user()
        else:
            await handler.async_step_hassio({})
    assert abort.value.reason == "already_configured"
    discovery.assert_not_awaited()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
@pytest.mark.parametrize(
    ("error", "error_key"),
    [
        (flow.CodexCliApiError, "cannot_connect"),
        (flow.CodexCliAuthError, "invalid_auth"),
    ],
)
async def test_existing_entry_form_error_and_success(
    hass: HomeAssistant,
    discovery: AsyncMock,
    source: str,
    error: type[Exception],
    error_key: str,
) -> None:
    """Confirm explicitly; preserve data on failure, then rediscover and reload once."""
    original = {"base_url": "http://previous-worker"}
    entry = MockConfigEntry(
        domain=DOMAIN, data=original, options={"base_url": "legacy"}, unique_id=DOMAIN
    )
    entry.add_to_hass(hass)
    step = "reauth_confirm" if source == config_entries.SOURCE_REAUTH else "reconfigure"
    with patch.object(
        hass.config_entries, "async_reload", return_value=True
    ) as reload_entry:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": entry.entry_id},
            data=entry.data if source == config_entries.SOURCE_REAUTH else None,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == step
        assert result["errors"] == {}
        assert result["data_schema"]({}) == {}
        discovery.assert_not_awaited()
        reload_entry.assert_not_awaited()

        discovery.side_effect = error("synthetic discovery failure")
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == step
        assert result["errors"] == {"base": error_key}
        assert entry.data == original
        assert entry.options == {"base_url": "legacy"}
        reload_entry.assert_not_awaited()

        discovery.side_effect = None
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == f"{source}_successful"
        assert entry.data == WORKER_DATA
        assert entry.options == {}
        reload_entry.assert_awaited_once_with(entry.entry_id)
        assert discovery.await_count == 2


@pytest.mark.parametrize(
    ("source", "step"),
    [
        pytest.param(config_entries.SOURCE_REAUTH, "reauth_confirm", id="reload-reauth-refused"),
        pytest.param(config_entries.SOURCE_RECONFIGURE, "reconfigure", id="reload-reconfigure-refused"),
    ],
)
async def test_refused_reload_keeps_form_open(
    hass: HomeAssistant, discovery: AsyncMock, source: str, step: str
) -> None:
    """Keep the flow open so the owner can retry when Home Assistant refuses a reload."""
    entry = MockConfigEntry(domain=DOMAIN, data=WORKER_DATA, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_reload", return_value=False) as reload_entry:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source, "entry_id": entry.entry_id},
            data=entry.data if source == config_entries.SOURCE_REAUTH else None,
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    reload_entry.assert_awaited_once_with(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    assert result["errors"] == {"base": "reload_failed"}
    assert ENGLISH["config"]["error"]["reload_failed"].strip()


@pytest.mark.parametrize(
    "action", ["start_task", "get_login_status", "logout", "get_task", "cancel_task"]
)
def test_action_picker_text(action: str) -> None:
    """Each action has a visible name and description."""
    metadata = ENGLISH["services"][action]
    assert metadata["name"].strip()
    assert metadata["description"].strip()


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
async def test_missing_entry_aborts(
    hass: HomeAssistant, discovery: AsyncMock, source: str
) -> None:
    """A removed entry cannot be recreated by an old confirmation flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source, "entry_id": "missing-entry"}, data={}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"
    assert hass.config_entries.async_entries(DOMAIN) == []
    discovery.assert_not_awaited()
