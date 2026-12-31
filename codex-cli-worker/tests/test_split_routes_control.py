"""The split of the Remote Control, Full access, schedule timezone, and terminal control routes:
routes_control.py never imports server, every route keeps its URL rule, endpoint, HTTP methods, and
decorator order on server.app, and every replaced server.NAME reaches the views at call time.
"""
from __future__ import annotations

import subprocess
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "relay_writable_roots",
    "relay_writable_roots_args",
    "remote_host_env",
    "house_zone",
    "make_remote_host",
    "remote_control_refusal",
    "resume_remote_control",
    "stop_remote_control_for_sign_out",
    "remote_control_summary",
    "get_remote_control",
    "save_remote_control_name",
    "write_local_option",
    "rename_remote_control",
    "change_remote_control",
    "start_host_after_take_back",
    "send_held_message",
    "take_back_chat",
    "full_access_payload",
    "return_full_access_chats_to_default",
    "get_full_access",
    "change_full_access",
    "turn_full_access_off_after_failure",
    "restart_remote_control",
    "await_host_restart",
    "host_listens",
    "host_works",
    "restart_host_when_idle",
    "schedule_timezone",
    "terminal_launch",
)

ROUTE_SPECS = {
    ("/remote-control", "GET"): "get_remote_control",
    ("/remote-control/<action>", "POST"): "change_remote_control",
    ("/tasks/<task_id>/take-back", "POST"): "take_back_chat",
    ("/full-access", "GET"): "get_full_access",
    ("/full-access", "POST"): "change_full_access",
}

INGRESS_ONLY_ENDPOINTS = {"change_remote_control", "take_back_chat", "change_full_access"}


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self) -> None:
        """In a fresh process, importing routes_control leaves server out of sys.modules."""
        code = (
            "import sys, types; sys.path.insert(0, %r); "
            "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
            "import routes_control; "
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
    """The Flask url_map, view_functions, and decorator stack preserve the exact control routes."""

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
                self.assertTrue(hasattr(view, "__wrapped__"), f"{endpoint} lost its outer wrapper")
                if endpoint in INGRESS_ONLY_ENDPOINTS:
                    self.assertTrue(
                        hasattr(view.__wrapped__, "__wrapped__"),
                        f"{endpoint} lost its inner require_ingress wrapper",
                    )

    def test_decorator_order_enforces_auth_before_ingress(self) -> None:
        """Unauthenticated requests return 401 before require_ingress; Bearer non-ingress returns 403 on write routes."""
        value = uuid.uuid4().hex
        client = server.app.test_client()
        auth_headers = {"Authorization": f"Bearer {value}"}
        task_id = "20261229T000000Z-55667788"

        with (
            patch.object(server, "is_ingress_request", return_value=False),
            patch.object(server, "api_token", return_value=value),
            patch.object(server, "read_options", return_value={**server.state.default_options}),
        ):
            # Token-allowed GET routes
            for path in ("/remote-control", "/full-access"):
                with self.subTest(method="GET", path=path):
                    self.assertEqual(client.get(path).status_code, 401)
                    self.assertEqual(client.get(path, headers=auth_headers).status_code, 200)

            # require_auth outer -> require_ingress inner POST routes
            for path in ("/remote-control/start", f"/tasks/{task_id}/take-back", "/full-access"):
                with self.subTest(method="POST", path=path):
                    self.assertEqual(client.post(path, json={}).status_code, 401)
                    resp = client.post(path, json={}, headers=auth_headers)
                    self.assertEqual(resp.status_code, 403)
                    self.assertIn("Home Assistant", resp.get_json()["error"])


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names reach the moved control routes and helpers at call time."""

    def test_replaced_server_names_take_effect_through_views(self) -> None:
        value = uuid.uuid4().hex
        client = server.app.test_client()
        task_id = "20261229T000000Z-99aabbcc"
        admin = {"user_id": "admin-1", "name": "Rivet"}

        # 1. GET /remote-control strips pairing fields when not admin, keeps them when Ingress admin
        pair_id = uuid.uuid4().hex
        fake_supervisor = types.SimpleNamespace(
            snapshot=lambda: dict(
                enabled=True,
                state="connected",
                pairing_code=pair_id,
                pairing_qr="svg",
                pairing_url="https://example.invalid",
            ),
            enabled=lambda: False,
        )
        with (
            patch.object(server, "remote_control_supervisor", fake_supervisor),
            patch.object(server, "read_options", return_value={**server.state.default_options}),
            patch.object(server, "is_ingress_request", return_value=True),
            patch.object(server, "ingress_admin", return_value=(None, "no")),
        ):
            data = client.get("/remote-control").get_json()["remote_control"]
            self.assertFalse(data["can_change"])
            self.assertNotIn("pairing_code", data)

        with (
            patch.object(server, "remote_control_supervisor", fake_supervisor),
            patch.object(server, "read_options", return_value={**server.state.default_options}),
            patch.object(server, "is_ingress_request", return_value=True),
            patch.object(server, "ingress_admin", return_value=(admin, "")),
        ):
            data = client.get("/remote-control").get_json()["remote_control"]
            self.assertTrue(data["can_change"])
            self.assertEqual(data["pairing_code"], pair_id)

        # 2. POST /remote-control/name calls replaced save_remote_control_name
        saved_names: list[str] = []
        with (
            patch.object(server, "is_ingress_request", return_value=True),
            patch.object(server, "ingress_admin", return_value=(admin, "")),
            patch.object(server, "remote_control_supervisor", fake_supervisor),
            patch.object(server, "save_remote_control_name", side_effect=lambda name: saved_names.append(name) or True),
        ):
            resp = client.post("/remote-control/name", json={"name": f"house-{value[:8]}"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(saved_names, [f"house-{value[:8]}"])

        # 3. POST /full-access calls replaced full_access, return_full_access_chats_to_default, restart_remote_control
        calls: list[str] = []
        fake_full_access = types.SimpleNamespace(
            WARNING="warn",
            WARNING_ID="warn-id",
            read_setting=lambda: {"enabled": False, "changed_at": "", "changed_by": ""},
            set_enabled=lambda enabled, who: calls.append(f"set:{enabled}:{who}"),
            write_requirements=lambda: calls.append("write_req"),
        )
        with (
            patch.object(server, "is_ingress_request", return_value=True),
            patch.object(server, "ingress_admin", return_value=(admin, "")),
            patch.object(server, "full_access", fake_full_access),
            patch.object(server, "return_full_access_chats_to_default", side_effect=lambda: calls.append("reset_chats")),
            patch.object(server, "restart_remote_control", side_effect=lambda **kw: calls.append("restart_rc")),
        ):
            resp = client.post("/full-access", json={"enabled": False})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(calls, ["set:False:admin-1", "write_req", "reset_chats", "restart_rc"])

        # 4. POST /tasks/<id>/take-back calls replaced remote_control_supervisor, open_turn, start_background_task
        held_turn = {"turn_id": "a" * 32, "message": f"held-{value}", "created_at": "2026-12-29T00:00:00"}
        task_record = {
            "task_id": task_id,
            "prompt": "first",
            "session_id": "s-1",
            "status": "failed",
            "phone_holds_chat": True,
            "turns": [held_turn],
            "reply_history": [{"at": "2026-12-29T00:00:00", "reply": f"held-{value}"}],
        }
        started: list[tuple[str, str | None]] = []
        rc_stop = types.SimpleNamespace(stop_keeping_choice=lambda: {"state": "off"})
        with (
            patch.object(server, "is_ingress_request", return_value=True),
            patch.object(server, "ingress_admin", return_value=(admin, "")),
            patch.dict(server.state.tasks, {task_id: task_record}, clear=True),
            patch.object(server.state, "active_task_runners", set()),
            patch.object(server.state, "taken_back", set()),
            patch.object(server, "full_locked", return_value=False),
            patch.object(server, "remote_control_supervisor", rc_stop),
            patch.object(server, "hold_for_remote_stop"),
            patch.object(server, "open_turn"),
            patch.object(server, "start_background_task", side_effect=lambda tid, prompt, **kw: started.append((tid, kw.get("reply")))),
        ):
            resp = client.post(f"/tasks/{task_id}/take-back")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(started, [(task_id, f"held-{value}")])

        # 5. Helper terminal_launch reads replaced codex_env, codex_workdir, CODEX_BINARY
        with (
            patch.object(server, "codex_env", return_value={"TEST_ENV": value}),
            patch.object(server, "codex_workdir", return_value=f"/tmp/{value}"),
            patch.object(server, "CODEX_BINARY", f"codex-{value[:6]}"),
            patch.object(server, "relay_writable_roots_args", return_value=["--config", "ok"]),
            patch.object(server, "read_options", return_value={**server.state.default_options, "home_assistant_mcp": False}),
        ):
            env, workdir, cmd = server.terminal_launch()
            self.assertEqual(env, {"TEST_ENV": value})
            self.assertEqual(workdir, f"/tmp/{value}")
            self.assertEqual(cmd[0], f"codex-{value[:6]}")

        # 6. Helper host_works reads replaced live_codex on state and host_listens
        with (
            patch.object(server.state, "live_codex", object()),
            patch.object(server, "host_listens", return_value=False),
        ):
            self.assertFalse(server.host_works())


if __name__ == "__main__":
    unittest.main()
