"""Sensors for the Codex CLI integration."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CodexCliCoordinator

PARALLEL_UPDATES = 0
# The worker's prompt kinds; keep in step with PROMPT_KINDS in codex-cli-worker/server.py.
PROMPT_KINDS = ("command", "command_input", "file_change", "other")
# The task states the worker reports (TASK_STATUSES in codex-cli-worker/worker_constants.py); the Last task sensor is an
# enum of these, and its state is unknown (None) while the worker has no task.
TASK_STATES = ["queued", "running", "waiting_for_input", "completed", "failed", "cancelled"]
AUTH_STATES = ["logged_in", "auth_file_present", "not_logged_in"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Codex CLI sensors."""
    coordinator: CodexCliCoordinator = entry.runtime_data.coordinator
    async_add_entities(
        [
            CodexLastTaskSensor(coordinator, entry),
            CodexTaskCountSensor(coordinator, entry),
            CodexPromptCountSensor(coordinator, entry),
            CodexAuthSensor(coordinator, entry),
            CodexFiveHourLimitSensor(coordinator, entry),
            CodexFiveHourResetSensor(coordinator, entry),
            CodexWeeklyLimitSensor(coordinator, entry),
            CodexWeeklyResetSensor(coordinator, entry),
            CodexDiskSpaceSensor(coordinator, entry),
        ]
    )


class _CodexSensor(CoordinatorEntity[CodexCliCoordinator], SensorEntity):
    """Base for the Codex sensors: diagnostic entities on the Codex device that read the coordinator's worker status."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry, key: str) -> None:
        """Set the unique ID from the entry ID and key, and attach the sensor to the Codex device of the config entry."""
        super().__init__(coordinator)
        self._entry = entry
        self._key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "entry_type": DeviceEntryType.SERVICE,
            "name": "Codex",
            "manufacturer": "OpenAI",
            "model": "Codex for Home Assistant",
        }


class CodexLastTaskSensor(_CodexSensor):
    """Show the latest Codex task status."""

    _attr_icon = "mdi:clipboard-text-clock-outline"
    _attr_translation_key = "last_task"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = TASK_STATES

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "last_task"."""
        super().__init__(coordinator, entry, "last_task")

    @property
    def native_value(self) -> str | None:
        """Return the status of the worker's latest task, or None (unknown) when there is none or it is not a known state."""
        latest = (self.coordinator.data or {}).get("latest_task") or {}
        status = latest.get("status")
        return status if status in TASK_STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the latest task's IDs, its question with the choices offered, and the active task ID.

        Every Home Assistant user can read these, and the recorder keeps them, so the chat's title and summary are
        left out (the codex_cli_task_result event carries them for automations). The question and its choices stay:
        an automation needs them to call codex_cli.reply_task.
        """
        latest = (self.coordinator.data or {}).get("latest_task") or {}
        return {
            "task_id": latest.get("task_id"),
            "question": latest.get("question"),
            "choices": latest.get("choices") or [],
            "turn_id": latest.get("current_turn_id"),
            "updated_at": latest.get("updated_at"),
            "active_task_id": (self.coordinator.data or {}).get("active_task_id"),
            "error": latest.get("error"),
        }


class CodexTaskCountSensor(_CodexSensor):
    """Show how many Codex tasks are active."""

    _attr_icon = "mdi:progress-clock"
    _attr_translation_key = "active_tasks"

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "task_count"."""
        super().__init__(coordinator, entry, "task_count")

    @property
    def native_value(self) -> int:
        """Return the worker's active task count, falling back to its task_count field, or 0 when neither is set."""
        data = self.coordinator.data or {}
        count = data.get("active_task_count")
        if count is None:
            count = data.get("task_count")
        return int(count or 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the active task ID and the total number of tasks the worker knows."""
        data = self.coordinator.data or {}
        return {
            "active_task_id": data.get("active_task_id"),
            "total_task_count": data.get("total_task_count"),
        }


class CodexPromptCountSensor(_CodexSensor):
    """Show how many permission requests the latest conversation raised, with the counts by kind."""

    _attr_icon = "mdi:hand-back-right-outline"
    _attr_translation_key = "permission_prompts"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "permission_prompts"."""
        super().__init__(coordinator, entry, "permission_prompts")

    def _counts(self) -> dict[str, Any]:
        """Return the latest conversation's prompt counts from the worker, or an empty dict."""
        latest = (self.coordinator.data or {}).get("latest_task") or {}
        counts = latest.get("approval_counts")
        return counts if isinstance(counts, dict) else {}

    @property
    def native_value(self) -> int:
        """Return the latest conversation's total number of permission requests, 0 when it raised none."""
        total = self._counts().get("total")
        return total if type(total) is int else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the conversation the counts belong to and its counts by kind."""
        latest = (self.coordinator.data or {}).get("latest_task") or {}
        counts = self._counts()
        return {
            "task_id": latest.get("task_id"),
            **{kind: int(counts.get(kind) or 0) for kind in PROMPT_KINDS},
        }


class CodexAuthSensor(_CodexSensor):
    """Show Codex login status."""

    _attr_icon = "mdi:account-key-outline"
    _attr_translation_key = "auth_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = AUTH_STATES

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "auth_status"."""
        super().__init__(coordinator, entry, "auth_status")

    @property
    def native_value(self) -> str:
        """Return "logged_in", "auth_file_present" (saved credentials that fail the login check) or "not_logged_in"."""
        login = (self.coordinator.data or {}).get("codex_login") or {}
        if login.get("status_ok"):
            return "logged_in"
        if login.get("has_auth_file"):
            return "auth_file_present"
        return "not_logged_in"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the login check message, the auth file flag and the login flow's status.

        The sign-in code and its addresses are not attributes: every Home Assistant user can read an attribute. The
        app page shows them, and codex_cli.get_login_status returns them to an administrator.
        """
        login = (self.coordinator.data or {}).get("codex_login") or {}
        auth_flow = (self.coordinator.data or {}).get("auth_flow") or {}
        return {
            "message": login.get("message"),
            "has_auth_file": login.get("has_auth_file"),
            "auth_flow_status": auth_flow.get("status"),
        }


def _parse_percent(value: Any) -> int | None:
    """Return an integer percentage, or None when it is missing, a boolean, or not an integer."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(str(value))
    except ValueError:
        return None


class CodexFiveHourLimitSensor(_CodexSensor):
    """Show Codex 5-hour usage line from interactive status."""

    _attr_icon = "mdi:timer-sand"
    _attr_translation_key = "five_hour_limit"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "five_hour_limit"."""
        super().__init__(coordinator, entry, "five_hour_limit")

    @property
    def native_value(self) -> int | None:
        """Return the percentage of the 5-hour limit that is left, or None when it is missing or not an integer."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return _parse_percent(usage.get("five_hour_percent"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the usage refresh state, the 5-hour, weekly and context figures, and where they come from."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return {
            "usage_status": usage.get("status"),
            "reported": _parse_percent(usage.get("five_hour_percent")) is not None,
            "updated_at": usage.get("updated_at"),
            "error": usage.get("error"),
            "limit": usage.get("five_hour_limit"),
            "reset": usage.get("five_hour_reset_at") or usage.get("five_hour_reset"),
            "reset_text": usage.get("five_hour_reset"),
            "weekly_limit": usage.get("weekly_limit"),
            "weekly_percent": usage.get("weekly_percent"),
            "weekly_reset": usage.get("weekly_reset_at") or usage.get("weekly_reset"),
            "weekly_reset_text": usage.get("weekly_reset"),
            "context_remaining": usage.get("context_remaining"),
            "context_percent": usage.get("context_percent"),
            # rate_limits (the account's own read), or empty when usage is unavailable (the error says why).
            "source": usage.get("source"),
            "note": usage.get("note"),
        }


def _parse_disk_bytes(value: Any) -> int | None:
    """Return a whole number of bytes, or None when the value is missing, a boolean, or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class CodexDiskSpaceSensor(_CodexSensor):
    """Show how much disk space the add-on keeps in its own data folder."""

    _attr_icon = "mdi:harddisk"
    _attr_translation_key = "disk_space"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_native_unit_of_measurement = UnitOfInformation.BYTES
    _attr_suggested_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 2
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "disk_space"."""
        super().__init__(coordinator, entry, "disk_space")

    @property
    def native_value(self) -> int | None:
        """Return the disk space the worker measured in bytes, or None (unknown) when it has not measured it.

        An older worker sends no disk_used_bytes field, and a field that is no number stays unknown too, never 0.
        """
        data = self.coordinator.data or {}
        return _parse_disk_bytes(data.get("disk_used_bytes"))


def _parse_timestamp(value: Any) -> datetime | None:
    """Return a datetime for an ISO 8601 value, or None when it is empty, invalid or has no timezone.

    A value that is already a datetime is returned unchanged.
    """
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


class CodexFiveHourResetSensor(_CodexSensor):
    """Show when the Codex 5-hour usage limit resets."""

    _attr_icon = "mdi:clock-time-five-outline"
    _attr_translation_key = "five_hour_reset"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "five_hour_reset"."""
        super().__init__(coordinator, entry, "five_hour_reset")

    @property
    def native_value(self) -> datetime | None:
        """Return when the 5-hour limit resets, from the worker's five_hour_reset_at, or None when it is not known."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return _parse_timestamp(usage.get("five_hour_reset_at"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the usage refresh state, plus the 5-hour reset text, limit text and percentage Codex reported."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return {
            "usage_status": usage.get("status"),
            "reported": bool(usage.get("five_hour_reset_at")),
            "updated_at": usage.get("updated_at"),
            "error": usage.get("error"),
            "reset_text": usage.get("five_hour_reset"),
            "limit": usage.get("five_hour_limit"),
            "percent": usage.get("five_hour_percent"),
        }


class CodexWeeklyLimitSensor(_CodexSensor):
    """Show Codex weekly usage line from interactive status."""

    _attr_icon = "mdi:calendar-week"
    _attr_translation_key = "weekly_limit"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "weekly_limit"."""
        super().__init__(coordinator, entry, "weekly_limit")

    @property
    def native_value(self) -> int | None:
        """Return the percentage of the weekly limit that is left, or None when it is missing or not an integer."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return _parse_percent(usage.get("weekly_percent"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the usage refresh state, the weekly, 5-hour and context figures, and where they come from."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return {
            "usage_status": usage.get("status"),
            "reported": _parse_percent(usage.get("weekly_percent")) is not None,
            "updated_at": usage.get("updated_at"),
            "error": usage.get("error"),
            "limit": usage.get("weekly_limit"),
            "reset": usage.get("weekly_reset_at") or usage.get("weekly_reset"),
            "reset_text": usage.get("weekly_reset"),
            "five_hour_limit": usage.get("five_hour_limit"),
            "five_hour_percent": usage.get("five_hour_percent"),
            "five_hour_reset": usage.get("five_hour_reset_at") or usage.get("five_hour_reset"),
            "five_hour_reset_text": usage.get("five_hour_reset"),
            "context_remaining": usage.get("context_remaining"),
            "context_percent": usage.get("context_percent"),
            # rate_limits (the account's own read), or empty when usage is unavailable (the error says why).
            "source": usage.get("source"),
            "note": usage.get("note"),
        }


class CodexWeeklyResetSensor(_CodexSensor):
    """Show when the Codex weekly usage limit resets."""

    _attr_icon = "mdi:calendar-clock"
    _attr_translation_key = "weekly_reset"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor with the unique ID key "weekly_reset"."""
        super().__init__(coordinator, entry, "weekly_reset")

    @property
    def native_value(self) -> datetime | None:
        """Return when the weekly limit resets, from the worker's weekly_reset_at, or None when it is not known."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return _parse_timestamp(usage.get("weekly_reset_at"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the usage refresh state, plus the weekly reset text, limit text and percentage Codex reported."""
        usage = (self.coordinator.data or {}).get("codex_usage") or {}
        return {
            "usage_status": usage.get("status"),
            "reported": bool(usage.get("weekly_reset_at")),
            "updated_at": usage.get("updated_at"),
            "error": usage.get("error"),
            "reset_text": usage.get("weekly_reset"),
            "limit": usage.get("weekly_limit"),
            "percent": usage.get("weekly_percent"),
        }
