"""Check discovery, pairing and the Core log read over Supervisor's Unix socket, without a token.

It runs Home Assistant's real Supervisor client and connection (2026.12 or later) against a small Supervisor on a Unix
socket. Only the worker's own status answer is a stand-in.

Usage: PYTHONPATH=<repository> python codex-cli-worker/tests/ha/supervisor_socket_check.py

The approach follows codex-cli-worker/tests/ha/supervisor_socket_check.py of
https://github.com/moryoav/home-assistant-codex, commit 2baae5b68b95, MIT License.
"""
import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from homeassistant.components.hassio.services import async_setup_services
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.codex_cli import core_logs, discovery

SLUG = "local_codex_cli_worker"
# Every field of aiohasupervisor's InstalledAddonComplete: the client refuses an answer that lacks one.
WORKER_APP = {
    "name": "Codex", "slug": SLUG, "hostname": "worker-host", "description": "Fixture", "long_description": None,
    "advanced": False, "available": True, "build": True, "detached": False, "homeassistant": None, "icon": False,
    "logo": False, "repository": "local", "stage": "stable", "update_available": False, "url": None,
    "version": "1.0.0", "version_latest": "1.0.0", "state": "started", "arch": ["amd64"], "documentation": False,
    "apparmor": "default", "auth_api": False, "docker_api": False, "full_access": False, "homeassistant_api": True,
    "host_network": False, "host_pid": False, "ingress": True, "rating": 4, "signed": False, "hassio_api": True,
    "hassio_role": "manager", "dns": [], "protected": True, "boot": "auto", "boot_config": "auto", "options": {},
    "schema": None, "machine": [], "network": None, "network_description": None, "host_ipc": False,
    "host_uts": False, "host_dbus": False, "privileged": [], "changelog": False, "stdin": True, "gpio": False,
    "usb": False, "uart": False, "kernel_modules": False, "devicetree": False, "udev": False, "video": False,
    "audio": False, "startup": "application", "services": [], "discovery": [], "translations": {}, "webui": None,
    "ingress_entry": None, "ingress_url": None, "ingress_port": None, "ingress_panel": None, "audio_input": None,
    "audio_output": None, "auto_update": False, "ip_address": "192.0.2.1", "watchdog": False, "devices": [],
    "system_managed": False, "system_managed_config_entry": None, "log_format": "plain",
}
OTHER_APP = {**WORKER_APP, "name": "Other app", "slug": "core_other", "hostname": "core-other"}
# A Core log longer than the 32768 bytes the view keeps, whose first and last lines differ, so the check can tell
# the start of the log from the end. 11 + 39990 + 10 = 40011 bytes.
LOG = "first line\n" + "x" * 39990 + "last line\n"


class FakeSupervisor:
    """The four Supervisor routes that the integration uses, with a record of each request."""

    def __init__(self):
        """Start with no requests."""
        self.requests = []
        self.with_authorization = []
        self.pairings = []

    async def handle(self, request):
        """Record the request and answer it."""
        route = f"{request.method} {request.path}"
        self.requests.append(route)
        if "Authorization" in request.headers:
            self.with_authorization.append(route)
        data = {}
        if route == "GET /addons":
            data = {"addons": [OTHER_APP, WORKER_APP]}
        elif route == f"GET /addons/{SLUG}/info":
            data = WORKER_APP
        elif route == f"POST /addons/{SLUG}/stdin":
            self.pairings.append(json.loads(await request.read()))
        elif route == "GET /core/logs" and request.query.get("lines") == "100":
            return web.Response(text=LOG)
        else:
            return web.json_response({"result": "error", "message": "Unknown route"}, status=404)
        return web.json_response({"result": "ok", "data": data})


async def read_logs(hass, worker_token):
    """Post to the Core log view as an administrator; return the status, the headers and the JSON answer."""
    entry = SimpleNamespace(state=ConfigEntryState.LOADED, runtime_data=SimpleNamespace(worker_token=worker_token))
    view = core_logs.DiagnosticView(hass)

    async def post(request):
        """Stand in for Home Assistant's sign-in, then call the view."""
        request[KEY_HASS_USER] = SimpleNamespace(is_admin=True)
        return await view.post(request)

    app = web.Application()
    app.router.add_post("/", post)
    with patch.object(hass.config_entries, "async_entries", return_value=[entry]):
        async with TestClient(TestServer(app)) as client:
            response = await client.post("/", json={"worker_token": worker_token, "target": "core"})
            return response.status, response.headers, await response.json()


async def check(folder):
    """Run discovery, pairing and one log read against the small Supervisor."""
    supervisor = FakeSupervisor()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", supervisor.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.UnixSite(runner, os.environ["SUPERVISOR_SOCKET"]).start()
        hass = HomeAssistant(folder)
        try:
            hass.config_entries = ConfigEntries(hass, {})
            async_setup_services(hass)
            with patch.object(discovery.CodexCliApiClient, "status", return_value={}):
                worker = await discovery.async_discover_worker(hass, Mock())
            status, headers, logs = await read_logs(hass, worker.api_token)
        finally:
            await hass.async_stop(force=True)
    finally:
        await runner.cleanup()

    assert worker.base_url == "http://worker-host:9123", worker.base_url
    assert supervisor.pairings == [{"command": "set_api_token", "token": worker.api_token}], "wrong pairing"
    assert status == 200, (status, logs)
    assert headers["Cache-Control"] == "no-store"
    assert logs == {"text": LOG[-core_logs.KEEP_BYTES:], "truncated": True}, \
        "the logs keep the newest 32768 bytes and report the cut, not the first lines"
    assert supervisor.requests == ["GET /addons", f"GET /addons/{SLUG}/info", f"POST /addons/{SLUG}/stdin",
                                   "GET /core/logs"], supervisor.requests
    assert not supervisor.with_authorization, supervisor.with_authorization


def main():
    """Point Home Assistant at a socket in a temporary folder, with no Supervisor token, and run the check."""
    with tempfile.TemporaryDirectory(prefix="supervisor-") as folder, patch.dict(os.environ):
        os.environ.pop("SUPERVISOR_TOKEN", None)
        # Nothing listens here: a request that does not use the socket fails.
        os.environ["SUPERVISOR"] = "127.0.0.1:0"
        os.environ["SUPERVISOR_SOCKET"] = str(Path(folder) / "supervisor.sock")
        asyncio.run(check(folder))
    print("Supervisor socket check: ok")


if __name__ == "__main__":
    main()
