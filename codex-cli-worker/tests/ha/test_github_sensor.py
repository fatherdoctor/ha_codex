"""GitHub sensor behavior from the polled worker contract, with synthetic data.

The state table and the missing-data test run with or without Home Assistant. The tests that need a real
coordinator, a config entry or the hass fixture run in the full test run, which installs Home Assistant
(AGENTS.md keeps this folder out of the worker-only run); elsewhere they skip.
"""

import json
import sys
from datetime import timedelta
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"

try:
    import homeassistant  # noqa: F401
    import pytest_homeassistant_custom_component  # noqa: F401
    HAS_HOME_ASSISTANT = True
except ImportError:
    HAS_HOME_ASSISTANT = False

NEEDS_HOME_ASSISTANT = pytest.mark.skipif(
    not HAS_HOME_ASSISTANT, reason="Needs Home Assistant and its pytest plugin; the full run installs them"
)

if HAS_HOME_ASSISTANT:
    from homeassistant.components.binary_sensor import BinarySensorDeviceClass
    from homeassistant.const import EntityCategory
    from homeassistant.helpers.device_registry import DeviceEntryType
    from homeassistant.setup import async_setup_component
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
        async_mock_service,
    )

    from test_github_repair import github_status, worker_status
    from test_integration_polling import integration

    binary_sensor = import_module(f"{integration.__name__}.binary_sensor")
else:
    # Worker-only run: no Home Assistant. Register the few names binary_sensor.py imports, then load the real
    # binary_sensor.py and const.py from the integration folder. The coordinator stub stands in for the real
    # one, which needs aiohttp and more of Home Assistant; the tests below never call the coordinator.
    def _register(name, **attributes):
        """Put a stub module with the given names into sys.modules."""
        module = ModuleType(name)
        for key, value in attributes.items():
            setattr(module, key, value)
        sys.modules[name] = module
        return module

    class _CoordinatorEntity:
        """Stand-in for Home Assistant's CoordinatorEntity: keep the coordinator, allow the [type] subscript."""

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @classmethod
        def __class_getitem__(cls, item):
            return cls

    _register("homeassistant")
    _register("homeassistant.components")
    _register("homeassistant.components.binary_sensor",
              BinarySensorDeviceClass=type("BinarySensorDeviceClass", (),
                                           {"RUNNING": "running", "CONNECTIVITY": "connectivity"}),
              BinarySensorEntity=type("BinarySensorEntity", (), {}))
    _register("homeassistant.config_entries", ConfigEntry=type("ConfigEntry", (), {}))
    _register("homeassistant.const", EntityCategory=type("EntityCategory", (), {"DIAGNOSTIC": "diagnostic"}))
    _register("homeassistant.core", HomeAssistant=type("HomeAssistant", (), {}))
    _register("homeassistant.helpers")
    _register("homeassistant.helpers.device_registry",
              DeviceEntryType=type("DeviceEntryType", (), {"SERVICE": "service"}))
    _register("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    _register("homeassistant.helpers.update_coordinator", CoordinatorEntity=_CoordinatorEntity)

    PACKAGE = "codex_cli_worker_only_sensor_test"
    package = ModuleType(PACKAGE)
    package.__path__ = [str(ROOT)]
    sys.modules[PACKAGE] = package
    _register(f"{PACKAGE}.coordinator", CodexCliCoordinator=type("CodexCliCoordinator", (), {}))
    binary_sensor = import_module(f"{PACKAGE}.binary_sensor")

    def github_status(state, **extra):
        """The worker's GitHub section, trimmed to what the sensor reads; the full fixture is in test_github_repair.py."""
        status = {"state": state, "account": None, "repositories": []}
        status.update(extra)
        return status

    def worker_status(github):
        """The /status object the worker reports, built as test_github_repair.py builds it."""
        data = {"codex_login": {"status_ok": True}, "account_access": {"needs_sign_in": False}}
        if github is not None:
            data["github"] = github
        return data


def make_sensor(hass):
    """The sensor on a real coordinator of a real config entry; only the Home Assistant tests call it."""
    coordinator = integration.CodexCliCoordinator(hass, AsyncMock())
    entry = MockConfigEntry(domain="codex_cli", data={})
    entry.runtime_data = SimpleNamespace(coordinator=coordinator)
    sensor = binary_sensor.CodexGitHubConnectedBinarySensor(coordinator, entry)
    return coordinator, entry, sensor


def sensor_for(data):
    """The sensor on a plain data holder; the state tests use it with or without Home Assistant."""
    coordinator = SimpleNamespace(data=data)
    entry = SimpleNamespace(entry_id="github-sensor-test")
    return binary_sensor.CodexGitHubConnectedBinarySensor(coordinator, entry)


# One row per answer the worker gives. True shows "on" on the entity, False shows "off", None shows "unknown".
@pytest.mark.parametrize(("state", "entity"), [
    ("ok", True),            # GitHub works.
    ("near_expiry", True),   # The sign-in expires within 7 days, but GitHub still works today.
    ("failed", None),        # The check could not run; the worker cannot say whether GitHub works.
    ("disconnected", False),
    ("connecting", False),
    ("expired", False),
    ("revoked", False),
    ("access_changed", False),  # The text says no repository can be read or written, so the entity is off.
])
def test_the_entity_state_follows_what_the_worker_says(state, entity):
    sensor = sensor_for(worker_status(github_status(state)))
    assert sensor.is_on is entity
    assert sensor.extra_state_attributes["state"] == state


# The release/0.8 test, kept under its name with the two rows the task drops: near_expiry and failed no longer
# match "only ok is on" (the entity is on for near_expiry, unknown for failed), and the table above covers both.
# The kept rows and the assertion are the original ones.
@pytest.mark.parametrize("state", [
    "disconnected", "connecting", "ok", "expired", "revoked", "access_changed",
])
def test_only_ok_is_on(state):
    sensor = sensor_for(worker_status(github_status(state)))
    assert sensor.is_on is (state == "ok")
    assert sensor.extra_state_attributes["state"] == state


# The release/0.8 test, kept under its name; the task changes its behavior, so the expected value is the new
# one: the entity shows unknown, not off, when the worker gives no GitHub data. The summary is the original.
@pytest.mark.parametrize("data", [None, {}, {"github": None}, {"github": {}}])
def test_missing_github_status_is_off_with_an_unknown_summary(data):
    sensor = sensor_for(data)
    assert sensor.is_on is None
    assert sensor.extra_state_attributes == {"state": "unknown", "account": None, "repository_count": 0}


@NEEDS_HOME_ASSISTANT
async def test_poll_updates_the_sensor_without_an_extra_request(hass):
    coordinator, _, sensor = make_sensor(hass)
    for state in ("ok", "revoked", "disconnected", "ok"):
        coordinator.client.status.return_value = worker_status(github_status(state))
        await coordinator.async_refresh()
        assert sensor.is_on is (state == "ok")
    assert coordinator.client.status.await_count == 4


@NEEDS_HOME_ASSISTANT
async def test_attributes_only_expose_the_state_login_and_repository_count(hass):
    coordinator, _, sensor = make_sensor(hass)
    # The account and flow carry extra fixture fields; the entity copies only the login.
    status = github_status("ok", account={"login": "synthetic-owner", "token": "SYNTHETIC-TOKEN"},
                           token="SYNTHETIC-TOKEN", device_code="TEST-0000",
                           flow={"user_code": "TEST-0000", "device_code": "TEST-0000"},
                           repositories=[{"full_name": "synthetic-owner/one"}, {"full_name": "synthetic-owner/two"}])
    coordinator.async_set_updated_data(worker_status(status))
    assert sensor.extra_state_attributes == {
        "state": "ok", "account": "synthetic-owner", "repository_count": 2,
    }
    status["account"]["login"] = "another-synthetic-owner"
    status["repositories"].pop()
    coordinator.async_set_updated_data(worker_status(status))
    assert sensor.extra_state_attributes == {
        "state": "ok", "account": "another-synthetic-owner", "repository_count": 1,
    }


@NEEDS_HOME_ASSISTANT
async def test_setup_keeps_the_existing_sensors_and_attaches_the_new_one(hass):
    coordinator, entry, _ = make_sensor(hass)
    add_entities = Mock()
    await binary_sensor.async_setup_entry(hass, entry, add_entities)
    sensors = add_entities.call_args.args[0]
    assert [type(sensor) for sensor in sensors] == [
        binary_sensor.CodexRunningBinarySensor,
        binary_sensor.CodexSignedInBinarySensor,
        binary_sensor.CodexGitHubConnectedBinarySensor,
    ]
    sensor = sensors[-1]
    assert sensor.coordinator is coordinator
    assert sensor.unique_id == f"{entry.entry_id}_github_connected"
    assert sensor.device_info == {
        "identifiers": {("codex_cli", entry.entry_id)}, "entry_type": DeviceEntryType.SERVICE,
    }
    assert sensor.device_class is BinarySensorDeviceClass.CONNECTIVITY
    assert sensor.entity_category is EntityCategory.DIAGNOSTIC
    assert sensor.has_entity_name is True
    assert sensor.translation_key == "github_connected"
    coordinator.async_set_updated_data(worker_status(github_status("ok")))
    assert sensor.available is True
    coordinator.last_update_success = False
    assert sensor.available is False


# The example automation of the guide, run as a user copies it. "changes" maps a minute to the sensor's new state;
# "alerts" lists the minutes at which a notification is sent.
@NEEDS_HOME_ASSISTANT
@pytest.mark.parametrize(("changes", "alerts"), [
    ({0: "off"}, [0]),                  # A direct loss.
    ({0: "unknown"}, [61]),             # The check keeps failing for an hour.
    ({0: "unknown", 5: "off"}, [5]),    # A loss that is confirmed after a failed check.
    ({0: "unknown", 5: "on"}, []),      # A short failure.
])
async def test_the_alert_of_the_guide(hass, hass_storage, changes, alerts):
    guide = (ROOT.parents[1] / "codex-cli-worker" / "DOCS.md").read_text(encoding="utf-8")
    section = guide.split("\n### GitHub connected sensor\n", 1)[1].split("\n## ", 1)[0]
    automation = yaml.safe_load(section.split("```yaml\n", 1)[1].split("```", 1)[0])
    entity_id = automation["triggers"][0]["entity_id"]
    notifications = async_mock_service(hass, "persistent_notification", "create")
    hass.states.async_set(entity_id, "on")
    # Without the patch, the setup copies Home Assistant's example blueprints into the test config folder.
    with patch("homeassistant.components.blueprint.models.DomainBlueprints.async_populate"):
        assert await async_setup_component(hass, "automation", {"automation": [automation]})
        await hass.async_block_till_done()

    start = dt_util.utcnow()
    sent = []
    for minute in (0, 5, 59, 61):
        if minute in changes:
            hass.states.async_set(entity_id, changes[minute])
            await hass.async_block_till_done()
        async_fire_time_changed(hass, start + timedelta(minutes=minute))
        await hass.async_block_till_done()
        sent += [minute] * (len(notifications) - len(sent))
    assert sent == alerts


def test_the_english_catalog_names_the_sensor():
    root = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
    catalog = json.loads((root / "translations/en.json").read_text())
    assert catalog["entity"]["binary_sensor"]["github_connected"]["name"] == "GitHub connected"
