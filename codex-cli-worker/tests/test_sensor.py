"""The integration's usage sensors, with and without each limit reported, its last-task sensor,
and its disk-space sensor."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any


SENSOR_PATH = (
    Path(__file__).resolve().parents[2] / "custom_components" / "codex_cli" / "sensor.py"
)


def _load_sensor_module() -> types.ModuleType:
    """Load the real sensor module without requiring Home Assistant."""

    class CoordinatorEntity:
        """Stand-in for Home Assistant's coordinator entity base class."""

        @classmethod
        def __class_getitem__(cls, _item: Any) -> type[CoordinatorEntity]:
            """Return the class itself for `CoordinatorEntity[...]`."""
            return cls

        def __init__(self, coordinator: Any, context: Any = None) -> None:
            """Keep the coordinator and context the entity is created with."""
            self.coordinator = coordinator
            self.coordinator_context = context

    class SensorEntity:
        """Stand-in for Home Assistant's sensor entity base class."""

        pass

    class SensorDeviceClass:
        """Stand-in with the device classes the reset sensors, the word sensors and the disk sensor use."""

        TIMESTAMP = "timestamp"
        ENUM = "enum"
        DATA_SIZE = "data_size"

    class SensorStateClass:
        """Stand-in with the state class the limit sensors use."""

        MEASUREMENT = "measurement"

    class EntityCategory:
        """Stand-in with the entity category the sensors use."""

        DIAGNOSTIC = "diagnostic"

    class UnitOfInformation:
        """Stand-in with the information units the disk sensor uses."""

        BYTES = "B"
        GIGABYTES = "GB"

    class DeviceEntryType:
        """Stand-in with the device entry type the sensors' device uses."""

        SERVICE = "service"

    package_name = "codex_sensor_test_package"
    module_name = f"{package_name}.sensor"
    package = types.ModuleType(package_name)
    package.__path__ = [str(SENSOR_PATH.parent)]

    const_module = types.ModuleType(f"{package_name}.const")
    const_module.CONF_BASE_URL = "base_url"
    const_module.DOMAIN = "codex_cli"

    coordinator_module = types.ModuleType(f"{package_name}.coordinator")
    coordinator_module.CodexCliCoordinator = type("CodexCliCoordinator", (), {})

    homeassistant = types.ModuleType("homeassistant")
    components = types.ModuleType("homeassistant.components")
    sensor_component = types.ModuleType("homeassistant.components.sensor")
    sensor_component.SensorDeviceClass = SensorDeviceClass
    sensor_component.SensorEntity = SensorEntity
    sensor_component.SensorStateClass = SensorStateClass

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = type("ConfigEntry", (), {})

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.EntityCategory = EntityCategory
    ha_const.PERCENTAGE = "%"
    ha_const.UnitOfInformation = UnitOfInformation

    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})

    helpers = types.ModuleType("homeassistant.helpers")
    device_registry = types.ModuleType("homeassistant.helpers.device_registry")
    device_registry.DeviceEntryType = DeviceEntryType
    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = object
    update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")
    update_coordinator.CoordinatorEntity = CoordinatorEntity

    stubs = {
        package_name: package,
        f"{package_name}.const": const_module,
        f"{package_name}.coordinator": coordinator_module,
        "homeassistant": homeassistant,
        "homeassistant.components": components,
        "homeassistant.components.sensor": sensor_component,
        "homeassistant.config_entries": config_entries,
        "homeassistant.const": ha_const,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.device_registry": device_registry,
        "homeassistant.helpers.entity_platform": entity_platform,
        "homeassistant.helpers.update_coordinator": update_coordinator,
    }
    original_modules = {name: sys.modules.get(name) for name in stubs}

    spec = importlib.util.spec_from_file_location(module_name, SENSOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        sys.modules.update(stubs)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
        for name, original in original_modules.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    return module


sensor = _load_sensor_module()


def _usage_sensors(usage: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    """Return the 5-hour limit, 5-hour reset, weekly limit, and weekly reset sensors for the usage data."""
    coordinator = SimpleNamespace(data={"codex_usage": usage})
    entry = SimpleNamespace(
        entry_id="test-entry",
        data={"base_url": "http://codex-worker.test"},
    )
    return (
        sensor.CodexFiveHourLimitSensor(coordinator, entry),
        sensor.CodexFiveHourResetSensor(coordinator, entry),
        sensor.CodexWeeklyLimitSensor(coordinator, entry),
        sensor.CodexWeeklyResetSensor(coordinator, entry),
    )


class UsageSensorTests(unittest.TestCase):
    """Values and attributes of the usage sensors, depending on which limits Codex reports."""

    def test_weekly_only_usage_is_reported_without_five_hour_values(self) -> None:
        """With only the weekly limit reported, its sensors have values and the 5-hour sensors stay unknown."""
        five_hour_limit, five_hour_reset, weekly_limit, weekly_reset = _usage_sensors(
            {
                "status": "ok",
                "weekly_percent": "87",
                "weekly_limit": "Weekly limit",
                "weekly_reset": "14:36 on 9 Aug",
                "weekly_reset_at": "2026-08-09T14:36:00+03:00",
                "updated_at": "2026-08-02T15:00:00+03:00",
            }
        )

        self.assertEqual(weekly_limit.native_value, 87)
        self.assertIs(weekly_limit.extra_state_attributes["reported"], True)
        self.assertEqual(weekly_limit.extra_state_attributes["limit"], "Weekly limit")
        self.assertEqual(
            weekly_limit.extra_state_attributes["reset"],
            "2026-08-09T14:36:00+03:00",
        )
        self.assertEqual(
            weekly_reset.native_value,
            datetime.fromisoformat("2026-08-09T14:36:00+03:00"),
        )
        self.assertIs(weekly_reset.extra_state_attributes["reported"], True)

        self.assertIsNone(five_hour_limit.native_value)
        self.assertIs(five_hour_limit.extra_state_attributes["reported"], False)
        self.assertIsNone(five_hour_reset.native_value)
        self.assertIs(five_hour_reset.extra_state_attributes["reported"], False)

    def test_missing_five_hour_metrics_stay_unknown_and_unreported(self) -> None:
        """Empty 5-hour values leave the 5-hour sensors unknown and marked as not reported."""
        five_hour_limit, five_hour_reset, _, _ = _usage_sensors(
            {
                "status": "ok",
                "five_hour_percent": "",
                "five_hour_reset_at": "",
                "weekly_percent": "42",
            }
        )

        self.assertIsNone(five_hour_limit.native_value)
        self.assertIs(five_hour_limit.extra_state_attributes["reported"], False)
        self.assertIsNone(five_hour_limit.extra_state_attributes["reset"])
        self.assertIsNone(five_hour_reset.native_value)
        self.assertIs(five_hour_reset.extra_state_attributes["reported"], False)

    def test_five_hour_and_weekly_usage_remain_compatible(self) -> None:
        """With both limits reported, all four sensors have values and each limit sensor shows the other's percent."""
        five_hour_limit, five_hour_reset, weekly_limit, weekly_reset = _usage_sensors(
            {
                "status": "ok",
                "five_hour_percent": "64",
                "five_hour_limit": "5h limit",
                "five_hour_reset": "19:20",
                "five_hour_reset_at": "2026-08-02T19:20:00+03:00",
                "weekly_percent": "91",
                "weekly_limit": "Weekly limit",
                "weekly_reset": "12:00 on 8 Aug",
                "weekly_reset_at": "2026-08-08T12:00:00+03:00",
            }
        )

        self.assertEqual(five_hour_limit.native_value, 64)
        self.assertIs(five_hour_limit.extra_state_attributes["reported"], True)
        self.assertEqual(five_hour_limit.extra_state_attributes["weekly_percent"], "91")
        self.assertEqual(
            five_hour_reset.native_value,
            datetime.fromisoformat("2026-08-02T19:20:00+03:00"),
        )
        self.assertIs(five_hour_reset.extra_state_attributes["reported"], True)

        self.assertEqual(weekly_limit.native_value, 91)
        self.assertIs(weekly_limit.extra_state_attributes["reported"], True)
        self.assertEqual(weekly_limit.extra_state_attributes["five_hour_percent"], "64")
        self.assertEqual(
            weekly_reset.native_value,
            datetime.fromisoformat("2026-08-08T12:00:00+03:00"),
        )
        self.assertIs(weekly_reset.extra_state_attributes["reported"], True)


class LastTaskSensorTests(unittest.TestCase):
    """State and attributes of the last-task sensor."""

    def test_attributes_come_from_the_latest_task(self) -> None:
        """The sensor shows the latest task's status, and its error is that task's own, not a field of the status."""
        latest = {"task_id": "chat", "status": "failed", "title": "Review", "summary": "Codex could not start", "error": "boom"}
        coordinator = SimpleNamespace(data={"latest_task": latest, "active_task_id": None, "error": "not the task's"})
        entry = SimpleNamespace(entry_id="test-entry", data={"base_url": "http://codex-worker.test"})
        last_task = sensor.CodexLastTaskSensor(coordinator, entry)

        self.assertEqual(last_task.native_value, "failed")
        self.assertEqual(last_task.extra_state_attributes["error"], "boom")
        # Every Home Assistant user reads the attributes, so the chat's own text is not one of them.
        self.assertNotIn("summary", last_task.extra_state_attributes)
        self.assertNotIn("title", last_task.extra_state_attributes)
        # Without any task the sensor is unknown (None) and has no error.
        coordinator.data = {}
        self.assertIsNone(last_task.native_value)
        self.assertIsNone(last_task.extra_state_attributes["error"])

    def test_waiting_task_reports_its_question_choices_and_turn(self) -> None:
        """A task that waits for an answer exposes the choices Codex offered and the turn to reply to."""
        latest = {"task_id": "chat", "status": "waiting_for_input", "question": "Remove the duplicate?",
                  "choices": ["Go ahead", "Don't change anything"], "current_turn_id": "0123456789abcdef0123456789abcdef"}
        coordinator = SimpleNamespace(data={"latest_task": latest, "active_task_id": None})
        entry = SimpleNamespace(entry_id="test-entry", data={"base_url": "http://codex-worker.test"})
        attributes = sensor.CodexLastTaskSensor(coordinator, entry).extra_state_attributes

        self.assertEqual(attributes["question"], "Remove the duplicate?")
        self.assertEqual(attributes["choices"], ["Go ahead", "Don't change anything"])
        self.assertEqual(attributes["turn_id"], "0123456789abcdef0123456789abcdef")
        # A task from a worker without choices reports an empty list, not a missing attribute.
        coordinator.data = {"latest_task": {"task_id": "chat", "status": "completed"}}
        self.assertEqual(sensor.CodexLastTaskSensor(coordinator, entry).extra_state_attributes["choices"], [])

    def test_prompt_counts_follow_the_latest_conversation(self) -> None:
        """The permission-prompt sensor shows the latest conversation's total and its counts by kind."""
        counts = {"command": 2, "command_input": 0, "file_change": 1, "other": 0, "total": 3}
        coordinator = SimpleNamespace(data={"latest_task": {"task_id": "chat", "approval_counts": counts}})
        entry = SimpleNamespace(entry_id="test-entry", data={"base_url": "http://codex-worker.test"})
        prompts = sensor.CodexPromptCountSensor(coordinator, entry)

        self.assertEqual(prompts.native_value, 3)
        self.assertEqual(prompts.extra_state_attributes,
                         {"task_id": "chat", "command": 2, "command_input": 0, "file_change": 1, "other": 0})
        # A conversation that raised none, or a worker too old to count, reads 0.
        coordinator.data = {"latest_task": {"task_id": "older"}}
        self.assertEqual(prompts.native_value, 0)
        self.assertEqual(prompts.extra_state_attributes["file_change"], 0)


class SensorZeroAndTypeTests(unittest.TestCase):
    """Sensors handle integer zero, booleans, and invalid values faithfully."""

    def _entry(self) -> SimpleNamespace:
        return SimpleNamespace(entry_id="entry-1", data={"base_url": "http://worker"})

    def test_zero_percent_is_reported_as_zero_not_unknown(self) -> None:
        coordinator = SimpleNamespace(
            data={
                "codex_usage": {
                    "status": "ok",
                    "five_hour_percent": 0,
                    "weekly_percent": 0,
                }
            }
        )
        entry = self._entry()
        five_hour = sensor.CodexFiveHourLimitSensor(coordinator, entry)
        weekly = sensor.CodexWeeklyLimitSensor(coordinator, entry)

        self.assertEqual(five_hour.native_value, 0)
        self.assertIs(five_hour.extra_state_attributes["reported"], True)
        self.assertEqual(weekly.native_value, 0)
        self.assertIs(weekly.extra_state_attributes["reported"], True)

    def test_non_numeric_percent_is_not_marked_reported(self) -> None:
        coordinator = SimpleNamespace(
            data={
                "codex_usage": {
                    "status": "ok",
                    "five_hour_percent": "n/a",
                    "weekly_percent": False,
                }
            }
        )
        entry = self._entry()
        five_hour = sensor.CodexFiveHourLimitSensor(coordinator, entry)
        weekly = sensor.CodexWeeklyLimitSensor(coordinator, entry)

        self.assertIsNone(five_hour.native_value)
        self.assertIs(five_hour.extra_state_attributes["reported"], False)
        self.assertIsNone(weekly.native_value)
        self.assertIs(weekly.extra_state_attributes["reported"], False)

    def test_explicit_zero_active_task_count_does_not_fall_back_to_task_count(self) -> None:
        coordinator = SimpleNamespace(data={"active_task_count": 0, "task_count": 4})
        count_sensor = sensor.CodexTaskCountSensor(coordinator, self._entry())
        self.assertEqual(count_sensor.native_value, 0)

    def test_prompt_count_ignores_boolean_total(self) -> None:
        coordinator = SimpleNamespace(data={"latest_task": {"task_id": "t1", "approval_counts": {"total": True}}})
        prompts = sensor.CodexPromptCountSensor(coordinator, self._entry())
        self.assertEqual(prompts.native_value, 0)
        self.assertIs(type(prompts.native_value), int)


class DiskSpaceSensorTests(unittest.TestCase):
    """The disk-space sensor reads the worker's disk_used_bytes field; anything else stays unknown, never 0."""

    def test_disk_space_value_in_one_table(self) -> None:
        """A measured number shows; no field, a non-number field, a boolean, and no data stay unknown."""
        entry = SimpleNamespace(entry_id="test-entry", data={"base_url": "http://codex-worker.test"})
        cases = (
            ("a measured number", {"disk_used_bytes": 12288}, 12288),
            ("an empty folder", {"disk_used_bytes": 0}, 0),
            ("an older worker sends no such field", {"codex_usage": {}}, None),
            ("a field that is no number", {"disk_used_bytes": "not a size"}, None),
            ("a numeric string", {"disk_used_bytes": "0"}, None),
            ("a nonfinite number", {"disk_used_bytes": float("inf")}, None),
            ("a boolean field", {"disk_used_bytes": True}, None),
            ("no data at all", None, None),
        )
        for name, data, expected in cases:
            with self.subTest(name):
                disk_sensor = sensor.CodexDiskSpaceSensor(SimpleNamespace(data=data), entry)
                self.assertEqual(disk_sensor.native_value, expected)
                if expected is None:
                    self.assertNotEqual(disk_sensor.native_value, 0)

    def test_the_disk_sensor_is_built_like_its_neighbors(self) -> None:
        """Device class data size, unit bytes, two decimals shown in gigabytes, measurement, diagnostic, hard-disk icon."""
        entry = SimpleNamespace(entry_id="test-entry", data={"base_url": "http://codex-worker.test"})
        disk_sensor = sensor.CodexDiskSpaceSensor(SimpleNamespace(data={}), entry)

        self.assertEqual(disk_sensor._key, "disk_space")
        self.assertEqual(disk_sensor._attr_unique_id, "test-entry_disk_space")
        self.assertEqual(disk_sensor._attr_device_class, "data_size")
        self.assertEqual(disk_sensor._attr_native_unit_of_measurement, "B")
        self.assertEqual(disk_sensor._attr_suggested_unit_of_measurement, "GB")
        self.assertEqual(disk_sensor._attr_suggested_display_precision, 2)
        self.assertEqual(disk_sensor._attr_state_class, "measurement")
        self.assertEqual(disk_sensor._attr_entity_category, "diagnostic")
        self.assertEqual(disk_sensor._attr_icon, "mdi:harddisk")
        self.assertEqual(disk_sensor._attr_translation_key, "disk_space")
        english = json.loads((SENSOR_PATH.parent / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(english["entity"]["sensor"]["disk_space"]["name"], "Disk space used")

    def test_the_setup_adds_the_disk_sensor_among_the_device_sensors(self) -> None:
        """The integration sets the disk sensor up with its neighbours, on the Codex device."""
        entry = SimpleNamespace(
            entry_id="test-entry",
            data={"base_url": "http://codex-worker.test"},
            runtime_data=SimpleNamespace(coordinator=SimpleNamespace(data={})),
        )
        added = []

        asyncio.run(sensor.async_setup_entry(None, entry, added.extend))

        self.assertEqual(
            [entity._key for entity in added],
            ["last_task", "task_count", "permission_prompts", "auth_status", "five_hour_limit",
             "five_hour_reset", "weekly_limit", "weekly_reset", "disk_space"],
        )


if __name__ == "__main__":
    unittest.main()
