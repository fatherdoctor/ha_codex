"""Let the paired worker read bounded Core logs, never other apps' logs."""
from __future__ import annotations

from collections.abc import Iterator
import hmac
import json
import os
from typing import Any

from aiohttp import ClientError, ClientSession, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from yarl import URL

from .const import DOMAIN

# The bound the run fixes: the view asks Supervisor for the last 100 Core log lines, and keeps the newest
# 32768 bytes of them. The view does not guess these numbers.
LOG_LINES = 100
KEEP_BYTES = 32768

# This import, _supervisor_logs and the failed-request answer in DiagnosticView.post are adapted from
# https://github.com/moryoav/home-assistant-codex (custom_components/codex_cli/browser_auth.py),
# commit 2baae5b68b95, MIT License.
try:
    from homeassistant.components.hassio.handler import get_supervisor_connection
except ImportError:  # Home Assistant before 2026.12
    get_supervisor_connection = None


def _supervisor_logs(hass: HomeAssistant) -> tuple[ClientSession, URL, dict[str, str]]:
    """Return the session, the Core log address and the headers for Supervisor.

    Home Assistant's own connection is used when this version has one, so the Supervisor token stays out of this code.
    Raises HTTPServiceUnavailable when Home Assistant has no Supervisor.
    """
    if get_supervisor_connection is not None:
        try:
            connection = get_supervisor_connection(hass)
        except LookupError:
            raise web.HTTPServiceUnavailable from None
        return connection.session, connection.base_url.with_path("/core/logs"), connection.auth_headers
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise web.HTTPServiceUnavailable
    return async_get_clientsession(hass), URL("http://supervisor/core/logs"), {"Authorization": f"Bearer {token}"}


def loaded_runtime_data(hass: HomeAssistant) -> Iterator[Any]:
    """Yield the runtime data of each loaded Codex config entry, in entry order: the one place that picks an entry."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            yield getattr(entry, "runtime_data", None)


class DiagnosticView(HomeAssistantView):
    """Allow the paired worker to read bounded Core logs, never other apps' logs.

    A caller needs both Home Assistant administrator authentication and the paired worker's token.
    """

    url = "/api/codex_cli/diagnostic_logs"
    name = "api:codex_cli:diagnostic_logs"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        """Keep the Home Assistant instance whose loaded Codex entry holds the worker token."""
        self.hass = hass

    def check_caller(self, request: web.Request, data: dict[str, Any]) -> None:
        """Accept an administrator whose request body carries the paired worker token.

        Raises HTTPServiceUnavailable when no Codex entry is loaded, and HTTPForbidden for any other caller.
        """
        tokens = [getattr(runtime, "worker_token", None) for runtime in loaded_runtime_data(self.hass)]
        worker_token = next((token for token in tokens if isinstance(token, str) and token), None)
        if worker_token is None:
            raise web.HTTPServiceUnavailable
        supplied = data.get("worker_token", "")
        if not isinstance(supplied, str) or not request[KEY_HASS_USER].is_admin or not hmac.compare_digest(
            supplied.encode(), worker_token.encode()
        ):
            raise web.HTTPForbidden

    async def post(self, request: web.Request) -> web.Response:
        """Return the newest 32768 bytes of the last 100 Core log lines from Supervisor to the paired worker.

        The read runs on within the fixed bound of the 100 lines the request asks for, and keeps the last part of
        the log, so the newest lines survive a log whose last lines are longer than 32768 bytes. Only the "core"
        target is accepted. A Supervisor answer other than HTTP 200, or a failed request, is reported as HTTP 502.
        """
        data = await self.payload(request)
        self.check_caller(request, data)
        target = data.get("target") if isinstance(data, dict) else None
        if target != "core":
            raise web.HTTPBadRequest
        session, url, headers = _supervisor_logs(self.hass)
        content = bytearray()
        total = 0
        try:
            async with session.get(
                url, params={"lines": LOG_LINES}, headers=headers, timeout=15, allow_redirects=False,
            ) as response:
                if response.status != 200:
                    return web.json_response({"error": f"Log read returned HTTP {response.status}"}, status=502)
                async for chunk in response.content.iter_chunked(4096):
                    total += len(chunk)
                    content.extend(chunk)
                    # Keep only the newest bytes: drop the older ones once the read passes the limit.
                    if len(content) > KEEP_BYTES:
                        del content[:-KEEP_BYTES]
        except (ClientError, TimeoutError):
            return web.json_response({"error": "Could not read Core logs from Supervisor"}, status=502)
        # Final redaction is applied by the worker before persistence or model access.
        return web.json_response({"text": bytes(content).decode("utf-8", "replace"),
                                  "truncated": total > KEEP_BYTES}, headers={"Cache-Control": "no-store"})

    async def payload(self, request: web.Request) -> dict[str, Any]:
        """Read the request body as a JSON object, refusing bodies over 4096 bytes or anything that is not an object."""
        # The Supervisor proxy only forwards selected headers, so pairing travels
        # in the authenticated JSON body, never a URL/query string.
        if request.content_length is not None and request.content_length > 4096:
            raise web.HTTPBadRequest
        content = bytearray()
        async for chunk in request.content.iter_chunked(1024):
            content.extend(chunk)
            if len(content) > 4096:
                raise web.HTTPBadRequest
        try:
            data = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise web.HTTPBadRequest from exc
        if not isinstance(data, dict):
            raise web.HTTPBadRequest
        return data


