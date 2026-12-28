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
from .discovery import DISCOVERY_CAUSES, CodexCliDiscoveryError, async_discover_worker

_LOGGER = logging.getLogger(__name__)

# Home Assistant refused the reload, so the new data is stored but the integration still runs the old one.
ERROR_RELOAD_REFUSED = "reload_refused"


def _schema() -> vol.Schema:
    """Return the empty form schema; the worker is discovered, so the forms ask for no input."""
    return vol.Schema({})


async def _discover_input(hass: HomeAssistant) -> dict[str, Any]:
    """Discover and validate the local worker app."""
    worker = await async_discover_worker(hass, async_get_clientsession(hass))
    return {CONF_BASE_URL: worker.base_url}


def _form_errors(exc: CodexCliApiError) -> dict[str, str]:
    """Log the text of the exception, which the owner's log keeps, and return the error the form must show.

    Each cause discovery names has its own key; an error with no known cause keeps "cannot_connect".
    """
    _LOGGER.warning("Codex discovery failed: %s", exc)
    if isinstance(exc, CodexCliAuthError):
        return {"base": "invalid_auth"}
    if isinstance(exc, CodexCliDiscoveryError) and exc.cause in DISCOVERY_CAUSES:
        return {"base": exc.cause}
    return {"base": "cannot_connect"}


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
                errors = _form_errors(exc)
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
            errors = _form_errors(exc)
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

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        """Confirm new worker credentials."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                data = await _discover_input(self.hass)
            except CodexCliApiError as exc:
                errors = _form_errors(exc)
            else:
                self.hass.config_entries.async_update_entry(entry, data=data, options={})
                if not await self.hass.config_entries.async_reload(entry.entry_id):
                    # The new data is stored, but the integration still runs what it ran before: not a success.
                    _LOGGER.warning("Home Assistant refused to reload the Codex entry after reauthentication")
                    errors = {"base": ERROR_RELOAD_REFUSED}
                else:
                    return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        """Handle UI reconfiguration."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                data = await _discover_input(self.hass)
            except CodexCliApiError as exc:
                errors = _form_errors(exc)
            else:
                self.hass.config_entries.async_update_entry(entry, data=data, options={})
                if not await self.hass.config_entries.async_reload(entry.entry_id):
                    # The new data is stored, but the integration still runs what it ran before: not a success.
                    _LOGGER.warning("Home Assistant refused to reload the Codex entry after reconfiguration")
                    errors = {"base": ERROR_RELOAD_REFUSED}
                else:
                    return self.async_abort(reason="reconfigure_successful")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema(),
            errors=errors,
        )
