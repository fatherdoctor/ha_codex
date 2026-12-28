"""Binary sensors for the Codex CLI integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CodexCliCoordinator

PARALLEL_UPDATES = 0
# The GitHub states in which the worker reads and writes repositories. near_expiry is one of them: the sign-in
# expires within 7 days and GitHub still works, as the repair text says, so an automation of the owner's that
# watches this sensor must not hear a loss that did not happen.
GITHUB_WORKING_STATES = ("ok", "near_expiry")
# "failed" means the check could not run, for example while GitHub is down for an hour. That is no answer about
# GitHub, so the sensor shows unknown rather than a loss.
GITHUB_UNKNOWN_STATES = ("failed",)


def _github_section(data: dict | None) -> dict:
    """The worker's GitHub section, or an empty one when it sent no data, no section, or one that is not an object."""
    github = (data or {}).get("github")
    return github if isinstance(github, dict) else {}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Codex CLI binary sensors."""
    coordinator: CodexCliCoordinator = entry.runtime_data.coordinator
    async_add_entities(
        [
            CodexRunningBinarySensor(coordinator, entry),
            CodexSignedInBinarySensor(coordinator, entry),
            CodexGitHubConnectedBinarySensor(coordinator, entry),
        ]
    )


class CodexRunningBinarySensor(CoordinatorEntity[CodexCliCoordinator], BinarySensorEntity):
    """Show whether a Codex task is running."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "task_running"

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Set the unique ID and attach the sensor to the Codex device of the config entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_task_running"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "entry_type": DeviceEntryType.SERVICE,
            "name": "Codex",
            "manufacturer": "OpenAI",
            "model": "Codex for Home Assistant",
        }

    @property
    def is_on(self) -> bool:
        """Return true if the worker status names an active task."""
        return bool((self.coordinator.data or {}).get("active_task_id"))


class CodexSignedInBinarySensor(CoordinatorEntity[CodexCliCoordinator], BinarySensorEntity):
    """Show whether Codex is signed in to ChatGPT, so an expired sign-in can drive an alert or a card."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "signed_in"

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Set the unique ID and attach the sensor to the Codex device of the config entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_signed_in"
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)}, "entry_type": DeviceEntryType.SERVICE}

    @property
    def is_on(self) -> bool:
        """Return true when the worker reports a working Codex sign-in."""
        return bool(((self.coordinator.data or {}).get("codex_login") or {}).get("status_ok"))

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return whether a sign-in is waiting for its code to be entered."""
        flow = (self.coordinator.data or {}).get("auth_flow") or {}
        return {"sign_in_waiting": bool(flow.get("pending"))}


class CodexGitHubConnectedBinarySensor(CoordinatorEntity[CodexCliCoordinator], BinarySensorEntity):
    """Show whether GitHub access works, and stay unknown while the worker cannot check it."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "github_connected"

    def __init__(self, coordinator: CodexCliCoordinator, entry: ConfigEntry) -> None:
        """Attach the sensor to the entry's existing Codex device."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_github_connected"
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)}, "entry_type": DeviceEntryType.SERVICE}

    @property
    def is_on(self) -> bool | None:
        """Return on while GitHub works, unknown when the worker cannot say, and off when access is lost."""
        state = _github_section(self.coordinator.data).get("state")
        if not isinstance(state, str) or not state:
            # Nothing to report: the worker sent no section, or a section without a state of its own.
            return None
        if state in GITHUB_WORKING_STATES:
            return True
        if state in GITHUB_UNKNOWN_STATES:
            return None
        return False

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose a summary without copying sign-in data or repository details."""
        github = _github_section(self.coordinator.data)
        return {
            "state": github.get("state", "unknown"),
            "account": (github.get("account") or {}).get("login"),
            "repository_count": len(github.get("repositories") or []),
        }
