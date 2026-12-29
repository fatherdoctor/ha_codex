"""Config flow for the Codex integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .api import CodexCliApiError, CodexCliAuthError
from .const import CONF_BASE_URL, DOMAIN
from .discovery import WorkerDiscoveryError, async_discover_worker

_LOGGER = logging.getLogger(__name__)


def _schema() -> vol.Schema:
    """Return the empty form schema; the worker is discovered, so the forms ask for no input."""
    return vol.Schema({})


async def _discover_input(hass: HomeAssistant) -> dict[str, Any]:
    """Discover and validate the local worker app."""
    worker = await async_discover_worker(hass, async_get_clientsession(hass))
    return {CONF_BASE_URL: worker.base_url}


def _error_for_exception(exc: CodexCliApiError) -> str:
    """Log the pairing failure and return its config flow error key."""
    _LOGGER.warning("Codex worker discovery failed: %s", exc)
    if isinstance(exc, WorkerDiscoveryError):
        return exc.error_key
    if isinstance(exc, CodexCliAuthError):
        return "invalid_auth"
    return "cannot_connect"


class CodexCliConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Codex."""

    VERSION = 1

    async def _async_discover_entry_data(self) -> dict[str, Any]:
        """Discover the worker and guard against duplicate entries."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await _discover_input(self.hass)

    async def async_step_hassio(self, discovery_info: dict[str, Any]):
        """Offer setup when the app announces itself through Supervisor discovery."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None):
        """Set up the discovered app once the owner confirms; nothing is added without that."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data = await self._async_discover_entry_data()
            except CodexCliApiError as exc:
                errors["base"] = _error_for_exception(exc)
            else:
                return self.async_create_entry(title="Codex", data=data)

        return self.async_show_form(
            step_id="hassio_confirm",
            data_schema=_schema(),
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Set up the integration from the Home Assistant UI."""
        errors: dict[str, str] = {}
        try:
            data = await self._async_discover_entry_data()
        except CodexCliApiError as exc:
            errors["base"] = _error_for_exception(exc)
        else:
            return self.async_create_entry(title="Codex", data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=_schema(),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        """Handle reauthentication requests."""
        return await self.async_step_reauth_confirm()

    async def _async_reconnect(self, entry: config_entries.ConfigEntry) -> str | None:
        """Update the entry and report an error if discovery or reload fails."""
        try:
            data = await _discover_input(self.hass)
        except CodexCliApiError as exc:
            return _error_for_exception(exc)

        self.hass.config_entries.async_update_entry(entry, data=data, options={})
        if not await self.hass.config_entries.async_reload(entry.entry_id):
            return "reload_failed"
        return None

    async def _async_reconnect_step(
        self, *, step_id: str, reason: str, user_input: dict[str, Any] | None = None
    ):
        """Rediscover the worker and reload the existing config entry for reauth or reconfigure."""
        entry_id = self.context.get("entry_id")
        entry = self.hass.config_entries.async_get_entry(entry_id) if isinstance(entry_id, str) else None
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}

        if user_input is not None:
            error = await self._async_reconnect(entry)
            if error is None:
                return self.async_abort(reason=reason)
            errors["base"] = error

        return self.async_show_form(
            step_id=step_id,
            data_schema=_schema(),
            errors=errors,
        )

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        """Confirm new worker credentials."""
        return await self._async_reconnect_step(
            step_id="reauth_confirm", reason="reauth_successful", user_input=user_input
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        """Handle UI reconfiguration."""
        return await self._async_reconnect_step(
            step_id="reconfigure", reason="reconfigure_successful", user_input=user_input
        )
