"""Exercise the real config flow with Home Assistant and synthetic worker discovery."""

import asyncio
import importlib.util
import json
import sys
import types
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest


def _package_at_hand(name: str) -> bool:
    """True when a package of the full test run is installed here."""
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # a missing parent package answers the same way as a missing one
        return False


HA_AVAILABLE = _package_at_hand("homeassistant") and _package_at_hand(
    "pytest_homeassistant_custom_component"
)

# Home Assistant, its test plugin and their own packages belong to the full test run (AGENTS.md). When they
# are not at hand, minimal stand-ins give the integration's imports something to stand on: the tests that
# drive Home Assistant's own flow manager and its `hass` fixture skip, and the card's table below runs
# against the real integration code with stand-ins for Home Assistant.
_STAND_IN_CLASSES: dict[str, type] = {}


class _StandIn(Exception):
    """The base every stand-in class inherits, so an error stand-in raises and catches like a real one."""

    def __init__(self, *args, **keywords):
        """Take the arguments a real constructor would be given; only the message is kept."""
        super().__init__(*args)


class _StandInMeta(type):
    """The metaclass of stand-in classes: it takes the keywords a class definition passes and allows subscripting."""

    def __init__(cls, name, bases, namespace, **keywords):
        super().__init__(name, bases, namespace)

    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _stub_class(name)

    def __getitem__(cls, item):
        return cls


def _stub_class(name: str) -> type:
    """One stand-in class per name, so identity comparisons hold across modules."""
    if name not in _STAND_IN_CLASSES:
        _STAND_IN_CLASSES[name] = _StandInMeta(name, (_StandIn,), {})
    return _STAND_IN_CLASSES[name]


def _module_getattr(name: str) -> type:
    """The attribute answer of a stand-in module: a stand-in class for every name it does not hold."""
    if name.startswith("__"):
        raise AttributeError(name)
    return _stub_class(name)


def _stub_module(name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__path__ = []
    module.__getattr__ = _module_getattr
    module.is_stand_in = True
    return module


def _install_stand_in(name: str, installed: dict[str, types.ModuleType]) -> None:
    """Register one stand-in module and hang it on its parent stand-in, passed in by the caller."""
    module = _stub_module(name)
    sys.modules[name] = module
    installed[name] = module
    parent_name, _, child = name.rpartition(".")
    parent = installed.get(parent_name) if parent_name else None
    if parent is not None:
        setattr(parent, child, module)


def _config_flow_stand_in(data_entry_flow: types.ModuleType) -> type:
    """The few pieces of Home Assistant's ConfigFlow that the integration's flow steps call directly."""

    class ConfigFlow:
        """The stand-in base of the Codex config flow."""

        def __init_subclass__(cls, domain: str | None = None, **keywords):
            """Take the domain the class definition names, as Home Assistant's base does."""
            return super().__init_subclass__()

        async def async_set_unique_id(self, unique_id: str, **keywords):
            """Keep the unique id the step sets before the duplicate check."""
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self):
            """A stand-in keeps no registry of entries, so no duplicate can abort the step."""
            return None

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema=None,
            errors=None,
            description_placeholders=None,
            last_step=False,
        ):
            """Return the form result in the shape Home Assistant's flow manager shows."""
            return {
                "type": data_entry_flow.FlowResultType.FORM,
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(self, *, title: str, data):
            """Return the create-entry result in the shape Home Assistant's flow manager shows."""
            return {
                "type": data_entry_flow.FlowResultType.CREATE_ENTRY,
                "title": title,
                "data": data,
            }

        def async_abort(self, *, reason: str, description_placeholders=None):
            """Return the abort result in the shape Home Assistant's flow manager shows."""
            return {
                "type": data_entry_flow.FlowResultType.ABORT,
                "reason": reason,
            }

    return ConfigFlow


def _install_home_assistant_stand_ins() -> None:
    """Stand in for every package the integration imports that this pool does not have."""
    if HA_AVAILABLE:
        return
    wanted = (
        "aiohttp",
        "yarl",
        "voluptuous",
        "aiohasupervisor",
        "aiohasupervisor.models",
        "homeassistant",
        "homeassistant.components",
        "homeassistant.components.hassio",
        "homeassistant.components.hassio.handler",
        "homeassistant.components.http",
        "homeassistant.components.http.const",
        "homeassistant.config_entries",
        "homeassistant.const",
        "homeassistant.core",
        "homeassistant.data_entry_flow",
        "homeassistant.exceptions",
        "homeassistant.helpers",
        "homeassistant.helpers.aiohttp_client",
        "homeassistant.helpers.config_validation",
        "homeassistant.helpers.device_registry",
        "homeassistant.helpers.entity_registry",
        "homeassistant.helpers.issue_registry",
        "homeassistant.helpers.storage",
        "homeassistant.helpers.update_coordinator",
        "pytest_homeassistant_custom_component",
        "pytest_homeassistant_custom_component.common",
    )
    installed: dict[str, types.ModuleType] = {}
    for name in wanted:
        if name not in sys.modules and not _package_at_hand(name):
            _install_stand_in(name, installed)

    data_entry_flow = sys.modules.get("homeassistant.data_entry_flow")
    if getattr(data_entry_flow, "is_stand_in", False) and "AbortFlow" not in vars(data_entry_flow):

        class AbortFlow(Exception):
            """The abort the real flow raises; it keeps the reason the flow manager and the tests read."""

            def __init__(self, reason: str, description_placeholders=None):
                """Keep the reason, as the real abort does."""
                super().__init__(reason)
                self.reason = reason

        data_entry_flow.AbortFlow = AbortFlow

    config_entries = sys.modules.get("homeassistant.config_entries")
    if getattr(config_entries, "is_stand_in", False):
        config_entries.HANDLERS = {}
        config_entries.SOURCE_USER = "user"
        config_entries.SOURCE_HASSIO = "hassio"
        config_entries.SOURCE_REAUTH = "reauth"
        config_entries.SOURCE_RECONFIGURE = "reconfigure"
        config_entries.ConfigFlow = _config_flow_stand_in(
            sys.modules["homeassistant.data_entry_flow"]
        )
    core = sys.modules.get("homeassistant.core")
    if getattr(core, "is_stand_in", False):
        core.callback = lambda function: function


_install_home_assistant_stand_ins()

requires_home_assistant = pytest.mark.skipif(
    not HA_AVAILABLE,
    reason="These tests drive Home Assistant's own flow manager and fixtures; the full test run installs them",
)

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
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
discovery_module = importlib.import_module(f"{spec.name}.discovery")
MANIFEST = json.loads((ROOT / "manifest.json").read_text())
DOMAIN = MANIFEST["domain"]
WORKER_DATA = {"base_url": "http://worker"}
WORKER_SLUG = "codex_cli_worker"

# One table for this card: each of the four causes of a failed pair gives its own error key and its own sentence,
# a reload the add-on refused is not a success, and each of the five actions has a name and a description.
CAUSE_ORDER = (
    discovery_module.ERROR_SUPERVISOR_QUERY,
    discovery_module.ERROR_CREDENTIALS,
    discovery_module.ERROR_NO_APP,
    discovery_module.ERROR_WORKER_SILENT,
)
CARD_ROWS = [
    pytest.param("cause", discovery_module.ERROR_SUPERVISOR_QUERY, id="cause-supervisor-silent"),
    pytest.param("cause", discovery_module.ERROR_CREDENTIALS, id="cause-credentials-not-shared"),
    pytest.param("cause", discovery_module.ERROR_NO_APP, id="cause-app-not-installed"),
    pytest.param("cause", discovery_module.ERROR_WORKER_SILENT, id="cause-worker-did-not-answer"),
    pytest.param("reload", config_entries.SOURCE_REAUTH, id="reload-reauth-refused"),
    pytest.param("reload", config_entries.SOURCE_RECONFIGURE, id="reload-reconfigure-refused"),
    pytest.param("action", "start_task", id="action-start_task"),
    pytest.param("action", "get_login_status", id="action-get_login_status"),
    pytest.param("action", "logout", id="action-logout"),
    pytest.param("action", "get_task", id="action-get_task"),
    pytest.param("action", "cancel_task", id="action-cancel_task"),
]


def _discovery_hass(stdin_error: Exception | None = None) -> SimpleNamespace:
    """A stand-in Home Assistant for the real discovery, which calls no service but the app's stdin."""
    return SimpleNamespace(services=SimpleNamespace(async_call=AsyncMock(side_effect=stdin_error)))


def _installed_worker() -> SimpleNamespace:
    """Supervisor's view of the one installed Codex worker app."""
    return SimpleNamespace(
        list=AsyncMock(return_value=[SimpleNamespace(slug=WORKER_SLUG, name="Codex")]),
        addon_info=AsyncMock(
            return_value=SimpleNamespace(slug=WORKER_SLUG, name="Codex", hostname="worker-host")
        ),
    )


async def _cause_error(cause: str) -> discovery_module.CodexCliDiscoveryError:
    """Run the real discovery the way this cause fails, and return the error it raises."""
    if cause == discovery_module.ERROR_SUPERVISOR_QUERY:
        with patch.object(
            discovery_module, "get_supervisor_client", side_effect=LookupError("no Supervisor")
        ):
            raised = await _discover_and_raise(_discovery_hass())
    elif cause == discovery_module.ERROR_NO_APP:
        nothing = SimpleNamespace(list=AsyncMock(return_value=[]), addon_info=AsyncMock())
        with patch.object(
            discovery_module,
            "get_supervisor_client",
            return_value=SimpleNamespace(addons=nothing),
        ):
            raised = await _discover_and_raise(_discovery_hass())
    elif cause == discovery_module.ERROR_CREDENTIALS:
        with patch.object(
            discovery_module,
            "get_supervisor_client",
            return_value=SimpleNamespace(addons=_installed_worker()),
        ):
            raised = await _discover_and_raise(
                _discovery_hass(HomeAssistantError("The app has no stdin"))
            )
    else:
        # The app is installed, its stdin takes the new token, and every address of it stays quiet.
        quiet = SimpleNamespace(
            status=AsyncMock(side_effect=discovery_module.CodexCliApiError("no answer"))
        )
        with (
            patch.object(
                discovery_module,
                "get_supervisor_client",
                return_value=SimpleNamespace(addons=_installed_worker()),
            ),
            patch.object(discovery_module, "CodexCliApiClient", return_value=quiet),
        ):
            raised = await _discover_and_raise(_discovery_hass())
    return raised


async def _discover_and_raise(stand_in: SimpleNamespace):
    """Run the real discovery once and return the discovery error it raises."""
    with pytest.raises(discovery_module.CodexCliDiscoveryError) as raised:
        await discovery_module.async_discover_worker(stand_in, Mock())
    return raised.value


@pytest.mark.parametrize("kind, name", CARD_ROWS)
@requires_home_assistant
async def test_one_table_for_this_card(
    hass: HomeAssistant, discovery: AsyncMock, kind: str, name: str
) -> None:
    """Each promise of the card, once: the cause's own key and sentence, the refused reload, the action's text."""
    strings = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))

    if kind == "cause":
        error = await _cause_error(name)
        assert error.cause == name

        discovery.side_effect = error
        with patch.object(flow, "_LOGGER") as logged:
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": name}
        assert hass.config_entries.async_entries(DOMAIN) == []
        # One line in the log keeps the text of the exception, which the form does not show.
        logged.warning.assert_called_once()
        assert any(str(error) in str(argument) for argument in logged.warning.call_args.args)

        errors = strings["config"]["error"]
        # Each cause has its own sentence, and no sentence in the whole section asks the owner to make sure
        # the app generated the worker token: this integration generates it (discovery.py).
        assert len({errors[cause] for cause in CAUSE_ORDER}) == len(CAUSE_ORDER)
        assert all("generated its worker" not in text for text in errors.values())
        assert all("has generated" not in text for text in errors.values())

        # The same form ends as a success once the worker answers.
        discovery.side_effect = None
        retry = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
        assert retry["type"] is FlowResultType.CREATE_ENTRY

    elif kind == "reload":
        entry = MockConfigEntry(
            domain=DOMAIN, data={"base_url": "http://previous-worker"}, unique_id=DOMAIN
        )
        entry.add_to_hass(hass)
        with patch.object(hass.config_entries, "async_reload", return_value=False) as reload_entry:
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": name, "entry_id": entry.entry_id},
                data=entry.data if name == config_entries.SOURCE_REAUTH else None,
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        # A reload the add-on refused keeps the form open with the error; it is no success.
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "reload_refused"}
        assert strings["config"]["error"]["reload_refused"].strip()
        reload_entry.assert_awaited_once_with(entry.entry_id)

        # The same form ends as a success once the add-on takes the reload.
        with patch.object(hass.config_entries, "async_reload", return_value=True) as retry:
            retried = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert retried["type"] is FlowResultType.ABORT
        assert retried["reason"] == f"{name}_successful"
        retry.assert_awaited_once_with(entry.entry_id)

    else:
        # The five names are the ones the integration registers, and each has a name and a description.
        assert name in [service for service, _handler, _schema in integration.SERVICES]
        service = strings["services"][name]
        assert service["name"].strip()
        assert service["description"].strip()


@pytest.mark.parametrize("kind, name", CARD_ROWS)
def test_the_card_table_against_the_real_flow_code(kind: str, name: str) -> None:
    """The card's table without Home Assistant's flow manager: the real flow code, stand-ins and asyncio.run."""
    strings = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))

    if kind == "cause":
        error = asyncio.run(_cause_error(name))
        assert error.cause == name

        with patch.object(flow, "_LOGGER") as logged:
            errors = flow._form_errors(error)
        assert errors == {"base": name}
        # One line in the log keeps the text of the exception, which the form does not show.
        logged.warning.assert_called_once()
        assert any(str(error) in str(argument) for argument in logged.warning.call_args.args)

        sentences = strings["config"]["error"]
        # Each cause has its own sentence, and no sentence in the whole section asks the owner to make sure
        # the app generated the worker token: this integration generates it (discovery.py).
        assert len({sentences[cause] for cause in CAUSE_ORDER}) == len(CAUSE_ORDER)
        assert all("generated its worker" not in text for text in sentences.values())
        assert all("has generated" not in text for text in sentences.values())

    elif kind == "reload":
        entry = SimpleNamespace(entry_id="entry-1", data={"base_url": "http://previous-worker"})
        stand_in = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_get_entry=Mock(return_value=entry),
                async_update_entry=Mock(),
                async_reload=AsyncMock(return_value=False),
            )
        )
        handler = flow.CodexCliConfigFlow()
        handler.hass = stand_in
        handler.handler = DOMAIN
        handler.flow_id = "card-table"
        handler.context = {"source": name, "entry_id": entry.entry_id}
        step = (
            handler.async_step_reauth_confirm
            if name == config_entries.SOURCE_REAUTH
            else handler.async_step_reconfigure
        )
        with patch.object(flow, "_discover_input", AsyncMock(return_value={"base_url": "http://worker"})):
            refused = asyncio.run(step({}))
        # A reload the add-on refused keeps the form open with the error; it is no success.
        assert refused["type"] is FlowResultType.FORM
        assert refused["errors"] == {"base": flow.ERROR_RELOAD_REFUSED}
        assert strings["config"]["error"]["reload_refused"].strip()

        # The same form ends as a success once the add-on takes the reload.
        stand_in.config_entries.async_reload.return_value = True
        with patch.object(flow, "_discover_input", AsyncMock(return_value={"base_url": "http://worker"})):
            aborted = asyncio.run(step({}))
        assert aborted["type"] is FlowResultType.ABORT
        assert aborted["reason"] == f"{name}_successful"

    else:
        # The five names are the ones the integration registers, and each has a name and a description.
        assert name in [service for service, _handler, _schema in integration.SERVICES]
        service = strings["services"][name]
        assert service["name"].strip()
        assert service["description"].strip()


@pytest.mark.parametrize(
    ("method", "user_input", "step_id"),
    [
        ("async_step_user", None, "user"),
        ("async_step_hassio_confirm", {}, "hassio_confirm"),
        ("async_step_reauth_confirm", {}, "reauth_confirm"),
        ("async_step_reconfigure", {}, "reconfigure"),
    ],
)
@pytest.mark.parametrize(
    ("error", "error_key"),
    [
        (flow.CodexCliApiError("worker down"), "cannot_connect"),
        (flow.CodexCliAuthError("worker refused the token"), "invalid_auth"),
        (
            discovery_module.CodexCliDiscoveryError("pair failed", discovery_module.ERROR_NO_APP),
            discovery_module.ERROR_NO_APP,
        ),
    ],
)
def test_each_step_shows_the_error_the_real_code_named(
    method: str, user_input, step_id: str, error: Exception, error_key: str
) -> None:
    """Every step of the real flow keeps the error _form_errors named; a step that drops it shows an empty form."""
    entry = SimpleNamespace(entry_id="entry-1", data={"base_url": "http://previous-worker"})
    handler = flow.CodexCliConfigFlow()
    handler.hass = SimpleNamespace(
        config_entries=Mock(
            async_get_entry=Mock(return_value=entry),
            async_update_entry=Mock(),
            async_reload=AsyncMock(return_value=True),
            async_entries=Mock(return_value=[]),
        )
    )
    handler.handler = DOMAIN
    handler.flow_id = "step-error"
    handler.context = {"source": "user", "entry_id": entry.entry_id}
    # The card gives the flow a logger: every failed step also writes one line with the text of the exception.
    with (
        patch.object(handler, "async_set_unique_id", AsyncMock()),
        patch.object(handler, "_abort_if_unique_id_configured", Mock()),
        patch.object(flow, "_discover_input", AsyncMock(side_effect=error)),
        patch.object(flow, "_LOGGER") as logged,
    ):
        result = asyncio.run(getattr(handler, method)(user_input))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error_key}
    logged.warning.assert_called_once()
    assert any(str(error) in str(argument) for argument in logged.warning.call_args.args)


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
@requires_home_assistant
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
@requires_home_assistant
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
    ("error", "error_key"),
    [
        (flow.CodexCliApiError, "cannot_connect"),
        (flow.CodexCliAuthError, "invalid_auth"),
    ],
)
@requires_home_assistant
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
@requires_home_assistant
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
@requires_home_assistant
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
@requires_home_assistant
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
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
@requires_home_assistant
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
