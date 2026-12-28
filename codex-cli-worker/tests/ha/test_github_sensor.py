"""The state of the GitHub connected binary sensor, one row for every answer the worker gives about GitHub.

binary_sensor.py imports Home Assistant at the top of the file, so this file does not import it directly: it loads
the module under a stand-in package, with the real Home Assistant whenever it can be imported and a stand-in for
the names that module imports when it cannot. A run without Home Assistant therefore still collects and runs this
file, and the ignore list of the worker-only run stays as it is. The entity's own code always runs; only its base
classes and its coordinator are stood in for. The entity platform is set up with the real runtime in
tests/ha/test_entity_attributes.py. Every value here is invented.
"""

import asyncio
import importlib
import json
import sys
from enum import Enum
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
PACKAGE = "github_sensor_ha_test"


def _choices(name, *members):
    """A stand-in for one of Home Assistant's enums, holding the members the entity sets by name."""
    return Enum(name, {member.upper(): member for member in members})


def _stand_ins():
    """The names binary_sensor.py imports from Home Assistant, for the run where it is not installed."""

    class CoordinatorEntity:
        """Stand-in for the coordinator entity base: the entity keeps the coordinator it is given."""

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @classmethod
        def __class_getitem__(cls, item):
            # The entity names CoordinatorEntity[CodexCliCoordinator] as one of its bases.
            return cls

    class BinarySensorEntity:
        """Stand-in for the binary sensor base class."""

    def module(name, **attributes):
        """One stand-in module, holding the names binary_sensor.py imports from it."""
        created = ModuleType(name)
        for attribute, value in attributes.items():
            setattr(created, attribute, value)
        return created

    stand_ins = {
        "homeassistant.components.binary_sensor": module(
            "homeassistant.components.binary_sensor",
            BinarySensorDeviceClass=_choices("BinarySensorDeviceClass", "running", "connectivity"),
            BinarySensorEntity=BinarySensorEntity,
        ),
        "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=type("ConfigEntry", (), {})),
        "homeassistant.const": module("homeassistant.const", EntityCategory=_choices("EntityCategory", "diagnostic")),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=type("HomeAssistant", (), {})),
        "homeassistant.helpers.device_registry": module(
            "homeassistant.helpers.device_registry", DeviceEntryType=_choices("DeviceEntryType", "service")
        ),
        "homeassistant.helpers.entity_platform": module(
            "homeassistant.helpers.entity_platform", AddEntitiesCallback=object
        ),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity
        ),
    }
    for name in ("homeassistant", "homeassistant.components", "homeassistant.helpers"):
        parent = module(name)
        parent.__path__ = []
        stand_ins[name] = parent
    return stand_ins


def _load_binary_sensor():
    """Load the integration's binary_sensor.py under a stand-in package, so its relative imports resolve.

    The real Home Assistant is used whenever it can be imported; the stand-ins are what the run without it uses.
    """
    package = ModuleType(PACKAGE)
    package.__path__ = [str(ROOT)]
    sys.modules[PACKAGE] = package
    # The integration's own coordinator needs a running Home Assistant; the entity reads only its data.
    coordinator_module = ModuleType(f"{PACKAGE}.coordinator")
    coordinator_module.CodexCliCoordinator = type("CodexCliCoordinator", (), {})
    sys.modules[coordinator_module.__name__] = coordinator_module
    name = f"{PACKAGE}.binary_sensor"
    try:
        return importlib.import_module(name)
    except ImportError:
        stand_ins = _stand_ins()
        saved = {key: sys.modules.get(key) for key in stand_ins}
        sys.modules.update(stand_ins)
        try:
            return importlib.import_module(name)
        finally:
            for key, previous in saved.items():
                if previous is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = previous


binary_sensor = _load_binary_sensor()


def github_status(state, **extra):
    """The worker's "github" section of /status for one state, as the worker reports it."""
    connected = state not in ("disconnected", "connecting")
    status = {
        "state": state,
        "kind": "app" if connected else None,
        "account": {"login": "synthetic-owner"} if connected else None,
        "repositories": [{"full_name": "synthetic-owner/house", "push": True}] if connected else [],
        "permissions": {"contents": "write"} if connected else None,
        "expires_at": None,
        "last_check": None,
        "flow": {"status": "idle", "user_code": ""},
    }
    status.update(extra)
    return status


def worker_status(github):
    """The whole /status answer, with the GitHub section left out when the worker gives none."""
    data = {"codex_login": {"status_ok": True}}
    if github is not None:
        data["github"] = github
    return data


class Sensor(binary_sensor.CodexGitHubConnectedBinarySensor):
    """The entity of the integration without its setup, so a test hands it the worker's answer directly."""

    def __init__(self, coordinator):
        self.coordinator = coordinator


def make_sensor(data=None):
    """A coordinator holding the worker's answer, and the entity that reads it."""
    coordinator = SimpleNamespace(data=data)
    return coordinator, Sensor(coordinator)


# What the worker answers about GitHub, and the state of the entity for it. Home Assistant reads True as "on",
# False as "off" and None as "unknown".
WORKER_ANSWERS = [
    # On while the worker reads and writes repositories, and while the sign-in only expires soon: the repair text
    # says GitHub still works then, so there is no loss for an automation to hear.
    (worker_status(github_status("ok")), True),
    (worker_status(github_status("near_expiry")), True),
    # Unknown when the check could not run: "failed" means the worker could not reach GitHub, not that access
    # stopped.
    (worker_status(github_status("failed")), None),
    # Off for the rest: no connection, or access that stopped. access_changed stays off, because its text says
    # that no repository can be read or written.
    (worker_status(github_status("disconnected")), False),
    (worker_status(github_status("connecting")), False),
    (worker_status(github_status("expired")), False),
    (worker_status(github_status("revoked")), False),
    (worker_status(github_status("access_changed")), False),
    # Unknown when the worker gives no GitHub answer at all, in each shape it can leave: no data, no "github"
    # field, a null section, or an empty section.
    (None, None),
    (worker_status(None), None),
    ({"github": None}, None),
    ({"github": {}}, None),
    # Unknown for a section that carries no state of its own: an empty one, one that is not a string, or one that
    # is not an object at all. The worker sends an object or nothing, so these are the shapes a broken answer can
    # take; the entity shows unknown rather than raising inside a state write.
    ({"github": {"state": ""}}, None),
    ({"github": {"state": 7}}, None),
    ({"github": ["not a section"]}, None),
]


@pytest.mark.parametrize("data, expected", WORKER_ANSWERS, ids=[
    "ok", "near_expiry", "failed", "disconnected", "connecting", "expired", "revoked", "access_changed",
    "no_data", "no_github_field", "github_null", "github_empty",
    "state_empty", "state_not_a_string", "github_not_an_object",
])
def test_the_sensor_state_for_every_worker_answer(data, expected):
    """On while GitHub works, unknown when the worker cannot say, off when access is lost."""
    _, sensor = make_sensor(data)
    assert sensor.is_on is expected


def test_poll_updates_the_sensor_without_an_extra_request():
    """The entity reads the data of the last poll, so every answer of the worker shows at once, in both
    directions, and it asks the worker nothing itself. The polling loop and the one request it makes per tick need
    the real coordinator, and tests/ha/test_integration_polling.py checks them."""
    client = Mock(status=AsyncMock(return_value=None))
    coordinator = SimpleNamespace(data=None, client=client)
    sensor = Sensor(coordinator)
    for state, expected in (("ok", True), ("revoked", False), ("failed", None), ("near_expiry", True), ("ok", True)):
        coordinator.data = worker_status(github_status(state))
        assert sensor.is_on is expected
    client.status.assert_not_called()


@pytest.mark.parametrize("data", [None, {}, {"github": None}, {"github": {}}, {"github": ["not a section"]}])
def test_a_worker_without_github_status_still_summarizes_it_as_unknown(data):
    """With no GitHub section the entity shows unknown, not off, and the summary keeps its shape."""
    _, sensor = make_sensor(data)
    assert sensor.is_on is None
    assert sensor.extra_state_attributes == {"state": "unknown", "account": None, "repository_count": 0}


def test_attributes_only_expose_the_state_login_and_repository_count():
    """The account and the worker's other fields carry more than the summary shows; only the login is copied."""
    coordinator, sensor = make_sensor()
    status = github_status("ok", device_code="example-code", flow={"status": "idle", "user_code": "example-code"},
                           repositories=[{"full_name": "synthetic-owner/one"}, {"full_name": "synthetic-owner/two"}])
    coordinator.data = worker_status(status)
    assert sensor.extra_state_attributes == {
        "state": "ok", "account": "synthetic-owner", "repository_count": 2,
    }
    status["account"]["login"] = "another-synthetic-owner"
    status["repositories"].pop()
    assert sensor.extra_state_attributes == {
        "state": "ok", "account": "another-synthetic-owner", "repository_count": 1,
    }


def test_the_english_catalog_names_the_sensor():
    catalog = json.loads((ROOT / "translations" / "en.json").read_text())
    assert catalog["entity"]["binary_sensor"]["github_connected"]["name"] == "GitHub connected"


def test_setup_keeps_the_existing_sensors_and_attaches_the_new_one():
    """Setup adds the two sensors that were there and the GitHub one, each on the entry's Codex device."""
    coordinator = SimpleNamespace(data=None)
    entry = SimpleNamespace(entry_id="entry-id", runtime_data=SimpleNamespace(coordinator=coordinator))
    added = []
    # The setup only reads the entry and hands the entities over; Home Assistant itself is not needed here.
    asyncio.run(binary_sensor.async_setup_entry(None, entry, added.extend))
    assert [type(sensor) for sensor in added] == [
        binary_sensor.CodexRunningBinarySensor,
        binary_sensor.CodexSignedInBinarySensor,
        binary_sensor.CodexGitHubConnectedBinarySensor,
    ]
    sensor = added[-1]
    assert sensor.coordinator is coordinator
    # The _attr_ names are the ones Home Assistant reads off an entity, so both runs read the same values.
    assert sensor._attr_unique_id == f"{entry.entry_id}_github_connected"
    assert sensor._attr_device_info == {
        "identifiers": {(binary_sensor.DOMAIN, entry.entry_id)},
        "entry_type": binary_sensor.DeviceEntryType.SERVICE,
    }
    assert sensor._attr_device_class is binary_sensor.BinarySensorDeviceClass.CONNECTIVITY
    assert sensor._attr_entity_category is binary_sensor.EntityCategory.DIAGNOSTIC
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "github_connected"
