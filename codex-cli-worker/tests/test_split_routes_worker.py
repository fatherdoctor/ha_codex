"""The split of the worker status, options, agents, auth, and health routes: routes_worker.py
never imports server, every route keeps its URL rule, endpoint, HTTP methods, and decorator order
on server.app, and every replaced server.NAME reaches the views at call time.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
import worker_constants  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "version_tuple",
    "installed_integration_version",
    "integration_status",
    "render_index",
    "index",
    "health",
    "status",
    "apply_interaction_limit",
    "get_diagnostic_settings",
    "export_interaction_logs",
    "get_agents",
    "get_starter_agents",
    "save_agents",
    "start_auth",
    "get_auth_status",
    "cancel_auth",
    "auth_qr",
    "logout_auth",
    "addon_slug",
    "addon_configuration",
    "get_update_status",
)

ROUTE_SPECS = {
    ("/", "GET"): "index",
    ("/health", "GET"): "health",
    ("/status", "GET"): "status",
    ("/diagnostics/settings", "GET"): "get_diagnostic_settings",
    ("/diagnostics/export", "GET"): "export_interaction_logs",
    ("/agents", "GET"): "get_agents",
    ("/agents/starter", "GET"): "get_starter_agents",
    ("/agents", "POST"): "save_agents",
    ("/auth/start", "POST"): "start_auth",
    ("/auth/status", "GET"): "get_auth_status",
    ("/auth/cancel", "POST"): "cancel_auth",
    ("/auth/qr.svg", "GET"): "auth_qr",
    ("/auth/logout", "POST"): "logout_auth",
    ("/addon-configuration", "GET"): "addon_configuration",
    ("/update-status", "GET"): "get_update_status",
}


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self) -> None:
        """In a fresh process, importing routes_worker leaves server out of sys.modules."""
        code = (
            "import sys, types; sys.path.insert(0, %r); "
            "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
            "import routes_worker; "
            "raise SystemExit(1 if 'server' in sys.modules else 0)"
        ) % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved view and helper stays reachable on server."""

    def test_all_moved_names_are_reachable_on_server(self) -> None:
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is missing")


class RouteMapTests(unittest.TestCase):
    """The Flask url_map, view_functions, and decorators preserve the exact worker routes."""

    def test_url_map_and_view_functions_match_expected_routes(self) -> None:
        endpoints = set(ROUTE_SPECS.values())
        actual = {
            (rule.rule, method): rule.endpoint
            for rule in server.app.url_map.iter_rules()
            if rule.endpoint in endpoints
            for method in rule.methods - {"HEAD", "OPTIONS"}
        }
        self.assertEqual(actual, ROUTE_SPECS)
        for endpoint in sorted(endpoints):
            with self.subTest(endpoint=endpoint):
                view = server.app.view_functions.get(endpoint)
                self.assertTrue(callable(view), f"missing view function for {endpoint}")
                if endpoint == "index":
                    self.assertFalse(hasattr(view, "__wrapped__"), "index should stay unauthenticated")
                else:
                    self.assertTrue(hasattr(view, "__wrapped__"), f"{endpoint} lost its auth wrapper")

    def test_index_is_open_and_other_routes_require_auth(self) -> None:
        value = uuid.uuid4().hex
        client = server.app.test_client()
        auth_headers = {"Authorization": f"Bearer {value}"}

        with (
            patch.object(server, "INGRESS_PROXY_IP", "127.0.0.1"),
            patch.object(server, "render_index", return_value="<html>ok</html>"),
        ):
            self.assertEqual(client.get("/").status_code, 403)
            self.assertEqual(client.get("/", headers={"X-Ingress-Path": "/ingress"}).status_code, 200)

        protected = (
            ("GET", "/health", {}),
            ("GET", "/status", {}),
            ("GET", "/diagnostics/settings", {}),
            ("GET", "/diagnostics/export", {}),
            ("GET", "/agents", {}),
            ("GET", "/agents/starter", {}),
            ("POST", "/agents", {"json": {}}),
            ("POST", "/auth/start", {"json": {}}),
            ("GET", "/auth/status", {}),
            ("POST", "/auth/cancel", {}),
            ("GET", "/auth/qr.svg", {}),
            ("POST", "/auth/logout", {}),
            ("GET", "/addon-configuration", {}),
            ("GET", "/update-status", {}),
        )
        with (
            patch.object(server, "is_ingress_request", return_value=False),
            patch.object(server, "api_token", return_value=value),
            patch.object(server, "codex_version_status", return_value={"version": "1.0", "error": ""}),
            patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}),
            patch.object(server, "codex_login_status", return_value={"status_ok": True}),
            patch.object(server, "auth_status_payload", return_value={"status": "authenticated"}),
            patch.object(server, "refresh_usage_status_async"),
            patch.object(server, "addon_slug", return_value="local_codex"),
            patch.object(server.update_status, "read", return_value=types.SimpleNamespace(update_version=None, as_json=lambda: {"update_version": None})),
        ):
            for method, path, kwargs in protected:
                with self.subTest(method=method, path=path, auth=False):
                    self.assertEqual(client.open(path, method=method, **kwargs).status_code, 401)
                with self.subTest(method=method, path=path, auth=True):
                    resp = client.open(path, method=method, headers=auth_headers, **kwargs)
                    self.assertNotIn(resp.status_code, (401, 403))


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names reach the moved worker routes at call time."""

    def test_replaced_server_names_take_effect_through_views(self) -> None:
        value = uuid.uuid4().hex
        client = server.app.test_client()
        headers = {"Authorization": f"Bearer {value}"}

        # 1. GET / uses replaced render_index (through enforce_ingress_boundary)
        with (
            patch.object(server, "INGRESS_PROXY_IP", "127.0.0.1"),
            patch.object(server, "render_index", return_value=f"<html>{value}</html>"),
        ):
            resp = client.get("/", headers={"X-Ingress-Path": "/ingress"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_data(as_text=True), f"<html>{value}</html>")

        with (
            patch.object(server, "is_ingress_request", return_value=False),
            patch.object(server, "api_token", return_value=value),
        ):
            # 2. GET /health uses replaced codex_version_status, sandbox_readiness, codex_binary_path, task_root
            with (
                patch.object(server, "codex_version_status", return_value={"version": f"v-{value[:6]}", "error": ""}),
                patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True, "message": value}),
                patch.object(server, "codex_binary_path", return_value=f"/bin/{value[:6]}"),
                patch.object(server, "codex_login_status", return_value={"status_ok": True}),
                patch.object(server, "auth_status_payload", return_value={"status": "ok"}),
                patch.object(server, "task_root", return_value=Path(f"/tmp/{value[:8]}")),
            ):
                body = client.get("/health", headers=headers).get_json()
                self.assertEqual(body["codex_version"], f"v-{value[:6]}")
                self.assertEqual(body["codex_binary"], f"/bin/{value[:6]}")
                self.assertEqual(body["task_root"], f"/tmp/{value[:8]}")

            # 3. GET /status uses replaced integration_status, remote_control_summary, usage_status_payload, model_pin
            with (
                patch.object(server, "refresh_usage_status_async"),
                patch.object(server, "codex_login_status", return_value={"status_ok": True}),
                patch.object(server, "integration_status", return_value={"state": value}),
                patch.object(server, "remote_control_summary", return_value={"enabled": False, "state": value}),
                patch.object(server, "usage_status_payload", return_value={"status": value}),
                patch.object(server, "model_pin", return_value=value),
                patch.object(server, "read_options", return_value={**server.state.default_options}),
            ):
                body = client.get("/status", headers=headers).get_json()
                self.assertEqual(body["integration"]["state"], value)
                self.assertEqual(body["remote_control"]["state"], value)
                self.assertEqual(body["model_pin"], value)

            # 4. GET /agents and POST /agents use replaced read_agents_file, builtin_instructions, write_agents_file
            with (
                patch.object(server, "read_agents_file", return_value=f"rules-{value}"),
                patch.object(server, "builtin_instructions", return_value=f"builtin-{value}"),
                patch.object(server, "legacy_agents_notice", return_value=""),
            ):
                body = client.get("/agents", headers=headers).get_json()
                self.assertEqual(body["content"], f"rules-{value}")
                self.assertEqual(body["builtin"], f"builtin-{value}")

            written: list[str] = []
            with patch.object(server, "write_agents_file", side_effect=lambda text: written.append(text) or len(text)):
                resp = client.post("/agents", json={"content": value}, headers=headers)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(written, [value])

            # 5. POST /auth/start uses replaced active_task_id and start_codex_login_flow
            with (
                patch.object(server, "active_task_id", return_value=None),
                patch.object(server, "start_codex_login_flow", return_value={"status": value}),
            ):
                body = client.post("/auth/start", json={"force": True}, headers=headers).get_json()
                self.assertEqual(body["auth"]["status"], value)

            # 6. GET /addon-configuration and integration_status use replaced addon_slug and INTEGRATION_MANIFEST_PATH
            with patch.object(server, "addon_slug", return_value=f"prefix_{value[:8]}"):
                body = client.get("/addon-configuration", headers=headers).get_json()
                self.assertEqual(body["url"], f"/config/app/prefix_{value[:8]}/config")

        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / "manifest.json"
            manifest.write_text('{"version": "0.0.1"}', encoding="utf-8")
            with (
                patch.object(server.paths, "integration_manifest_path", manifest),
                patch.object(worker_constants, "MIN_INTEGRATION_VERSION", "9.9.9"),
            ):
                self.assertEqual(server.integration_status()["state"], "outdated")


if __name__ == "__main__":
    unittest.main()
