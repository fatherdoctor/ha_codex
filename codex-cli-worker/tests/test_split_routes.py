"""The split of the chat, task, file, share, helper-stop, and queue routes: routes_chats.py and
routes_chats_parts.py never import server, every route keeps its URL rule, endpoint, HTTP methods, and
decorator order on server.app, and every replaced server.NAME reaches the views at the moment of the call.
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

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "list_tasks",
    "chat_options",
    "save_new_chat_settings",
    "save_chat_settings",
    "archive_task",
    "pin_task",
    "read_task",
    "rename_task",
    "delete_chat",
    "delete_task",
    "create_task",
    "get_task",
    "context_fill_text",
    "plan_usage_text",
    "model_rows",
    "status_card_rows",
    "get_status_card",
    "get_chat_file",
    "get_log",
    "stored_activity_payload",
    "get_activity",
    "share_task",
    "get_attachment",
    "cancel_task",
    "child_turn_now",
    "stop_one_helper",
    "stop_helper",
    "decide_approval",
    "reply_task",
    "continue_task",
    "continue_task_request",
    "list_queue",
    "edit_queued_message",
    "delete_queued_message",
)

ROUTE_SPECS = {
    ("/tasks", "GET"): "list_tasks",
    ("/chat-options", "GET"): "chat_options",
    ("/chat-options/new-chat", "POST"): "save_new_chat_settings",
    ("/tasks/<task_id>/settings", "POST"): "save_chat_settings",
    ("/tasks/<task_id>/archive", "POST"): "archive_task",
    ("/tasks/<task_id>/pin", "POST"): "pin_task",
    ("/tasks/<task_id>/read", "POST"): "read_task",
    ("/tasks/<task_id>/title", "POST"): "rename_task",
    ("/tasks/<task_id>", "DELETE"): "delete_task",
    ("/tasks", "POST"): "create_task",
    ("/tasks/<task_id>", "GET"): "get_task",
    ("/tasks/<task_id>/status-card", "GET"): "get_status_card",
    ("/tasks/<task_id>/files/<path:relative>", "GET"): "get_chat_file",
    ("/tasks/<task_id>/log", "GET"): "get_log",
    ("/tasks/<task_id>/activity", "GET"): "get_activity",
    ("/tasks/<task_id>/share", "GET"): "share_task",
    ("/tasks/<task_id>/attachments/<attachment_id>", "GET"): "get_attachment",
    ("/tasks/<task_id>/cancel", "POST"): "cancel_task",
    ("/tasks/<task_id>/helpers/<child_id>/stop", "POST"): "stop_helper",
    ("/tasks/<task_id>/approvals/<approval_id>", "POST"): "decide_approval",
    ("/tasks/<task_id>/reply", "POST"): "reply_task",
    ("/tasks/<task_id>/continue", "POST"): "continue_task",
    ("/queue", "GET"): "list_queue",
    ("/queue/<queue_id>", "POST"): "edit_queued_message",
    ("/queue/<queue_id>", "DELETE"): "delete_queued_message",
}


class ImportTests(unittest.TestCase):
    """The modules stand on their own: importing them loads no part of the worker server."""

    def test_importing_the_modules_does_not_load_server(self) -> None:
        """In a fresh process, importing routes_chats and routes_chats_parts leaves server out of sys.modules."""
        for module_name in ("routes_chats", "routes_chats_parts"):
            with self.subTest(module=module_name):
                code = (
                    "import sys, types; sys.path.insert(0, %r); "
                    "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
                    f"import {module_name}; "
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
    """The Flask url_map, view_functions, and decorator wrappers preserve the exact chat routes."""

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
                self.assertTrue(hasattr(view, "__wrapped__"), f"{endpoint} lost its auth wrapper")

    def test_every_route_requires_auth_and_allows_authenticated_requests(self) -> None:
        value = uuid.uuid4().hex
        client = server.app.test_client()
        auth_headers = {"Authorization": f"Bearer {value}"}
        task_id = "20261229T000000Z-a1b2c3d4"
        queue_id = "1" * 32
        attachment_id = "2" * 32
        requests_by_route = (
            ("GET", "/tasks", {}),
            ("GET", "/chat-options", {}),
            ("POST", "/chat-options/new-chat", {"json": {}}),
            ("POST", f"/tasks/{task_id}/settings", {"json": {}}),
            ("POST", f"/tasks/{task_id}/archive", {"json": {}}),
            ("POST", f"/tasks/{task_id}/pin", {"json": {}}),
            ("POST", f"/tasks/{task_id}/read", {}),
            ("POST", f"/tasks/{task_id}/title", {"json": None}),
            ("DELETE", f"/tasks/{task_id}", {}),
            ("POST", "/tasks", {"json": {}}),
            ("GET", f"/tasks/{task_id}", {}),
            ("GET", f"/tasks/{task_id}/status-card", {}),
            ("GET", f"/tasks/{task_id}/files/out.txt", {}),
            ("GET", f"/tasks/{task_id}/log", {}),
            ("GET", f"/tasks/{task_id}/activity", {}),
            ("GET", f"/tasks/{task_id}/share", {}),
            ("GET", f"/tasks/{task_id}/attachments/{attachment_id}", {}),
            ("POST", f"/tasks/{task_id}/cancel", {}),
            ("POST", f"/tasks/{task_id}/helpers/child-1/stop", {"json": {}}),
            ("POST", f"/tasks/{task_id}/approvals/appr-1", {"json": {}}),
            ("POST", f"/tasks/{task_id}/reply", {"json": {}}),
            ("POST", f"/tasks/{task_id}/continue", {"json": {}}),
            ("GET", "/queue", {}),
            ("POST", f"/queue/{queue_id}", {"json": {}}),
            ("DELETE", f"/queue/{queue_id}", {}),
        )
        with (
            patch.object(server, "is_ingress_request", return_value=False),
            patch.object(server, "api_token", return_value=value),
            patch.dict(server.state.tasks, clear=True),
            patch.object(server.state, "message_queue", []),
        ):
            for method, path, kwargs in requests_by_route:
                with self.subTest(method=method, path=path, auth=False):
                    resp = client.open(path, method=method, **kwargs)
                    self.assertEqual(resp.status_code, 401)
                with self.subTest(method=method, path=path, auth=True):
                    resp = client.open(path, method=method, headers=auth_headers, **kwargs)
                    self.assertNotIn(resp.status_code, (401, 403))


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names reach the moved chat routes and helpers at call time."""

    def test_replaced_server_names_take_effect_through_views(self) -> None:
        value = uuid.uuid4().hex
        client = server.app.test_client()
        headers = {"Authorization": f"Bearer {value}"}
        task_id = "20261229T000000Z-11223344"

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task_dir = root / task_id
            task_dir.mkdir(parents=True)
            (task_dir / "codex.log").write_text(f"log-{value}\n", encoding="utf-8")

            with (
                patch.object(server, "is_ingress_request", return_value=False),
                patch.object(server, "api_token", return_value=value),
            ):
                # 1. chat_options reads replaced read_options and model_pin
                with (
                    patch.object(server, "read_options", return_value={**server.state.default_options}),
                    patch.object(server, "model_pin", return_value=f"pin-{value}"),
                ):
                    resp = client.get("/chat-options", headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.get_json()["model_pin"], f"pin-{value}")

                # 2. get_log reads replaced tasks and get_task_dir
                with (
                    patch.dict(server.state.tasks, {task_id: {"task_id": task_id}}, clear=True),
                    patch.object(server, "get_task_dir", return_value=task_dir),
                ):
                    resp = client.get(f"/tasks/{task_id}/log", headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertIn(f"log-{value}", resp.get_data(as_text=True))

                # 3. delete_task calls replaced remove_session_files and save_task_index via delete_chat
                removed_sessions: list[str] = []
                fake_host = types.SimpleNamespace(pause=lambda tid: None, request_restart=lambda reason: None)
                with (
                    patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "status": "completed", "session_id": value}}, clear=True),
                    patch.object(server.state, "active_task_runners", set()),
                    patch.object(server, "get_task_dir", return_value=root / "deleted-dir"),
                    patch.object(server, "save_task_index"),
                    patch.object(server.state, "live_codex", fake_host),
                    patch.object(server, "remove_session_files", side_effect=removed_sessions.append),
                ):
                    resp = client.delete(f"/tasks/{task_id}", headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(removed_sessions, [value])

                # 4. create_task calls replaced open_task and start_background_task
                started: list[tuple[str, str]] = []
                with (
                    patch.dict(server.state.tasks, clear=True),
                    patch.object(server.state, "active_task_runners", set()),
                    patch.object(server.state, "message_queue", []),
                    patch.object(server, "full_locked", return_value=False),
                    patch.object(server, "message_ready_locked", return_value=False),
                    patch.object(server, "read_options", return_value={**server.state.default_options}),
                    patch.object(server, "store_uploads", return_value=[]),
                    patch.object(server, "open_task"),
                    patch.object(server, "start_background_task", side_effect=lambda tid, prompt: started.append((tid, prompt))),
                ):
                    resp = client.post("/tasks", json={"prompt": f"hello {value}"}, headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(len(started), 1)
                    self.assertEqual(started[0][1], f"hello {value}")

                # 5. delete_queued_message mutates replaced message_queue and calls replaced save_message_queue
                qid = "a" * 32
                queued = [{"queue_id": qid, "task_id": task_id, "turn_id": "b" * 32, "message": value}]
                saved_calls: list[bool] = []
                with (
                    patch.object(server.state, "message_queue", queued),
                    patch.object(server, "save_message_queue", side_effect=lambda: saved_calls.append(True)),
                    patch.object(server, "discard_queued_files"),
                ):
                    resp = client.delete(f"/queue/{qid}", headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(queued, [])
                    self.assertEqual(saved_calls, [True])

                # 6. list_tasks passes replaced is_ingress_request to task_payload
                seen_private: list[bool] = []
                with (
                    patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "created_at": "2026-12-29T00:00:00"}}, clear=True),
                    patch.object(server, "is_ingress_request", return_value=True),
                    patch.object(server, "retention_context", return_value={}),
                    patch.object(server, "task_payload", side_effect=lambda t, **kw: seen_private.append(bool(kw.get("private"))) or {"task_id": t["task_id"]}),
                    patch.object(server.state, "message_queue", []),
                ):
                    resp = client.get("/tasks", headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(seen_private, [True])

                # 7. stop_helper delegates to replaced stop_one_helper in routes_chats_parts
                with (
                    patch.dict(server.state.tasks, {task_id: {"task_id": task_id}}, clear=True),
                    patch.object(server, "stop_one_helper", return_value=(200, {"ok": True, "marker": value})),
                ):
                    resp = client.post(f"/tasks/{task_id}/helpers/child-1/stop", json={"revision": 1}, headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.get_json()["marker"], value)

                # 8. status_card_rows in routes_chats_parts reads replaced codex_workdir and plan_usage_text
                with (
                    patch.object(server, "read_options", return_value={**server.state.default_options}),
                    patch.object(server, "codex_workdir", return_value=f"/media/{value[:8]}"),
                    patch.object(server, "plan_usage_text", return_value=f"plan-{value[:8]}"),
                ):
                    rows = dict(server.status_card_rows({"task_id": task_id, "chat_settings": server.DEFAULT_CHAT_SETTINGS}))
                    self.assertEqual(rows["Working folder"], f"/media/{value[:8]}")
                    self.assertEqual(rows["Your plan"], f"plan-{value[:8]}")


if __name__ == "__main__":
    unittest.main()
