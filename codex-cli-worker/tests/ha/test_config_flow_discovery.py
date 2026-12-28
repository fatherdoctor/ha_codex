"""Supervisor discovery offers Codex setup and adds nothing until the owner confirms."""

import importlib
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, patch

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
# drive Home Assistant's own fixtures skip, and the real flow code still answers the checks below.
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
            """Raise the abort the flow manager turns into the abort result."""
            raise data_entry_flow.AbortFlow(reason)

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
    reason="These tests drive Home Assistant's own fixtures; the full test run installs them",
)

from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "flow_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
package = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = package
spec.loader.exec_module(package)
config_flow = importlib.import_module("flow_ha_test.config_flow")
api = importlib.import_module("flow_ha_test.api")
discovery = importlib.import_module("flow_ha_test.discovery")

WORKER = {"base_url": "http://codex-worker:9123"}


def discovery_flow(hass):
    """Return a config flow started by Supervisor discovery."""
    flow = config_flow.CodexCliConfigFlow()
    flow.hass = hass
    flow.handler = "codex_cli"
    flow.flow_id = "discovery"
    flow.context = {"source": "hassio"}
    return flow


@requires_home_assistant
async def test_discovery_shows_a_confirm_form_before_adding_the_entry(hass):
    """The discovered flow shows a form first; the worker is contacted and the entry made only on confirm."""
    flow = discovery_flow(hass)
    with patch.object(config_flow, "_discover_input", AsyncMock(return_value=WORKER)) as discover:
        result = await flow.async_step_hassio({})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "hassio_confirm"
        discover.assert_not_awaited()

        result = await flow.async_step_hassio_confirm({})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Codex"
    assert result["data"] == WORKER


@requires_home_assistant
async def test_confirm_shows_the_error_and_lets_the_owner_retry(hass):
    """A worker that cannot be reached on confirm keeps the form open with the connection error."""
    flow = discovery_flow(hass)
    await flow.async_step_hassio({})
    with patch.object(config_flow, "_discover_input", AsyncMock(side_effect=api.CodexCliApiError("down"))):
        result = await flow.async_step_hassio_confirm({})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


@requires_home_assistant
async def test_discovery_aborts_when_codex_is_already_set_up(hass):
    """The app announces itself at every start; an existing entry ends the discovered flow quietly."""
    MockConfigEntry(domain="codex_cli", unique_id="codex_cli", data=WORKER).add_to_hass(hass)
    with pytest.raises(AbortFlow) as aborted:  # the flow manager turns this into an abort result
        await discovery_flow(hass).async_step_hassio({})
    assert aborted.value.reason == "already_configured"


def test_an_error_without_a_cause_keeps_the_connection_key():
    """The card keeps cannot_connect for an error whose cause discovery does not know."""
    plain = api.CodexCliApiError("down")
    with patch.object(config_flow, "_LOGGER"):
        assert config_flow._form_errors(plain) == {"base": "cannot_connect"}


def test_a_cause_outside_the_four_still_keeps_the_connection_key():
    """A discovery error naming a cause the integration does not know keeps cannot_connect, not the raw cause.

    The guard at the cause check is the only thing that keeps an unknown cause out of the form: without it
    the unmapped key would reach the owner as it stands.
    """
    unknown = discovery.CodexCliDiscoveryError("a cause no raise site uses", "cause_never_raised")
    with patch.object(config_flow, "_LOGGER"):
        assert config_flow._form_errors(unknown) == {"base": "cannot_connect"}


def test_each_cause_the_discovery_names_keeps_its_own_key():
    """Each of the four causes of a failed pair keeps its own error key in the real flow code."""
    for cause in sorted(discovery.DISCOVERY_CAUSES):
        error = discovery.CodexCliDiscoveryError("failed to pair", cause)
        with patch.object(config_flow, "_LOGGER"):
            assert config_flow._form_errors(error) == {"base": cause}


def test_the_confirm_step_has_text():
    """The confirm form has a title and description in the integration's translations."""
    import json

    strings = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
    step = strings["config"]["step"]["hassio_confirm"]
    assert step["title"] and step["description"]
