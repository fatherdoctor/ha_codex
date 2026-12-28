"""The Gold checklist claims `devices` and `repair-issues` in quality_scale.yaml, held by the code."""
import json
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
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
# drive Home Assistant's own fixtures skip, and the checks that read the code and the texts still run.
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

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType
from pytest_homeassistant_custom_component.common import MockConfigEntry

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "gold_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
integration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = integration
spec.loader.exec_module(integration)
coordinator_module = sys.modules["gold_ha_test.coordinator"]
core_logs = sys.modules["gold_ha_test.core_logs"]

ISSUES = ("codex_not_signed_in", "github_access_lost")


def add_entry(hass, state=ConfigEntryState.LOADED):
    entry = MockConfigEntry(domain="codex_cli", data={"base_url": "http://worker"}, state=state)
    entry.add_to_hass(hass)
    return entry


def raise_every_issue(hass):
    for issue_id in ISSUES:
        ir.async_create_issue(hass, "codex_cli", issue_id, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                              translation_key=issue_id)


async def entities_of(hass, platform):
    module = importlib.import_module("gold_ha_test." + platform)
    entry = add_entry(hass)
    entry.runtime_data = SimpleNamespace(coordinator=SimpleNamespace(data={}))
    found = []
    await module.async_setup_entry(hass, entry, found.extend)
    return found


@pytest.mark.parametrize("platform", ["sensor", "binary_sensor"])
@requires_home_assistant
async def test_every_entity_is_on_a_service_device(hass, platform):
    """`devices: done`: the device is a service (a local worker, not hardware), on every entity that names it."""
    entities = await entities_of(hass, platform)
    assert entities
    for entity in entities:
        assert entity.device_info["entry_type"] is DeviceEntryType.SERVICE, type(entity).__name__


@requires_home_assistant
async def test_unload_deletes_every_repair_issue(hass):
    """`repair-issues: done`: an unloaded integration leaves no repair behind."""
    entry = add_entry(hass)
    raise_every_issue(hass)
    registry = ir.async_get(hass)
    assert all(registry.async_get_issue("codex_cli", i) for i in ISSUES)
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        assert await integration.async_unload_entry(hass, entry)
    assert not any(registry.async_get_issue("codex_cli", i) for i in ISSUES)


@requires_home_assistant
async def test_failed_unload_keeps_the_repairs(hass):
    """A platform that refuses to unload leaves the integration running, so its repairs stay true."""
    entry = add_entry(hass)
    raise_every_issue(hass)
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=False):
        assert not await integration.async_unload_entry(hass, entry)
    registry = ir.async_get(hass)
    assert all(registry.async_get_issue("codex_cli", i) for i in ISSUES)


@requires_home_assistant
async def test_removal_deletes_every_repair_issue(hass):
    """Removing an entry that never loaded (so never unloaded) still deletes its repairs."""
    entry = add_entry(hass, ConfigEntryState.SETUP_ERROR)
    raise_every_issue(hass)
    await integration.async_remove_entry(hass, entry)
    registry = ir.async_get(hass)
    assert not any(registry.async_get_issue("codex_cli", i) for i in ISSUES)


@requires_home_assistant
async def test_setup_clears_the_repair_that_no_version_raises_any_more(hass):
    """An installed box can still hold the old remote control repair; the coordinator that setup makes deletes it."""
    old = "remote_control_config_change"
    ir.async_create_issue(hass, "codex_cli", old, is_fixable=False, severity=ir.IssueSeverity.ERROR,
                          translation_key=old)
    coordinator_module.CodexCliCoordinator(hass, AsyncMock())
    assert ir.async_get(hass).async_get_issue("codex_cli", old) is None


def test_the_list_names_every_issue_the_coordinator_raises():
    """A new repair added to the coordinator must join REPAIR_ISSUES, or unload would leave it behind."""
    assert (ROOT / "coordinator.py").read_text().count("ir.async_create_issue(") == len(ISSUES)
    assert set(coordinator_module.REPAIR_ISSUES) == set(ISSUES)


def test_the_sign_in_repair_does_not_say_the_worker_is_reachable():
    """A failed poll raises before the repairs are looked at, and the entities say unavailable at that moment."""
    english = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
    description = english["issues"]["codex_not_signed_in"]["description"]
    assert "reachable" not in description


# Without Home Assistant there is no ConfigEntryState to enumerate; the marked test below skips anyway.
NON_LOADED_STATES = (
    [state for state in ConfigEntryState if state is not ConfigEntryState.LOADED]
    if HA_AVAILABLE
    else ["not-loaded"]
)


@pytest.mark.parametrize("state", NON_LOADED_STATES)
@requires_home_assistant
async def test_one_helper_picks_only_loaded_entries(hass, state):
    """Actions and the Core log view pick an entry through one helper, and it skips every entry not loaded."""
    idle = add_entry(hass, state)
    idle.runtime_data = "not loaded"
    loaded = add_entry(hass)
    loaded.runtime_data = "loaded"
    assert list(core_logs.loaded_runtime_data(hass)) == ["loaded"]
    assert "loaded_runtime_data(" in (ROOT / "__init__.py").read_text()
    assert "async_entries(" not in (ROOT / "__init__.py").read_text().split("def _first_runtime", 1)[1].split("\ndef ", 1)[0]
