"""The split of the message queue and chat retention loop: message_queue.py never imports server or
the run modules, every moved name stays reachable on server, and every replaced server.NAME reaches
the queue functions at the moment of the call.
"""
from __future__ import annotations

import ast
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
    "delete_expired_chats",
    "chat_retention_loop",
    "save_message_queue",
    "load_message_queue",
    "held_by_question",
    "next_ready_locked",
    "message_ready_locked",
    "take_back_messages",
    "queue_payload_locked",
    "find_queued_attachment",
    "discard_queued_files",
    "enqueue_message",
    "sync_message_queue",
    "start_queued_message",
    "start_next_queued",
)

FORBIDDEN_IMPORTS = {"server", "message_session", "message_session_parts", "message_stop", "message_run"}


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no server or sibling message module."""

    def test_importing_the_module_does_not_load_server_or_siblings(self) -> None:
        """In a fresh process, importing message_queue leaves server and message_* modules out of sys.modules."""
        code = (
            "import sys, types; sys.path.insert(0, %r); "
            "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
            "import message_queue; "
            "bad = [m for m in %r if m in sys.modules]; "
            "raise SystemExit(1 if bad else 0)"
        ) % (str(WORKER), sorted(FORBIDDEN_IMPORTS))
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_no_static_or_lazy_import_of_server_or_siblings(self) -> None:
        tree = ast.parse((WORKER / "message_queue.py").read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module.split(".")[0])
        self.assertEqual(sorted(names & FORBIDDEN_IMPORTS), [])


class MovedNameTests(unittest.TestCase):
    """Every moved queue and retention name stays reachable on server."""

    def test_all_moved_names_are_reachable_on_server(self) -> None:
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is missing")


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names take effect inside message_queue.py at call time."""

    def test_replaced_queue_max_and_callbacks_reach_enqueue_message(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-q0000001"
        full_queue = [{"queue_id": "1" * 32, "task_id": task_id, "turn_id": "2" * 32, "message": "first"}]

        # Replaced QUEUE_MAX_MESSAGES refuses when queue reaches the replaced cap.
        with (
            server.app.app_context(),
            patch.object(worker_constants, "QUEUE_MAX_MESSAGES", 1),
            patch.object(server.state, "message_queue", full_queue),
        ):
            resp, code = server.enqueue_message(task_id, "Title", value, {"model": "default"}, [], new_chat=False)
            self.assertEqual(code, 409)
            self.assertIn("(1 messages)", resp.get_json()["error"])

        # Below cap: replaced message_queue, store_uploads, save_message_queue, start_next_queued all take effect.
        empty_queue: list[dict] = []
        calls: list[str] = []
        with (
            server.app.app_context(),
            patch.object(worker_constants, "QUEUE_MAX_MESSAGES", 5),
            patch.object(server.state, "message_queue", empty_queue),
            patch.object(server, "store_uploads", side_effect=lambda *_a: calls.append("store_uploads") or []),
            patch.object(server, "save_message_queue", side_effect=lambda: calls.append("save_message_queue")),
            patch.object(server, "start_next_queued", side_effect=lambda: calls.append("start_next_queued")),
        ):
            resp, code = server.enqueue_message(task_id, "Title", value, {"model": "default"}, [], new_chat=True)
            self.assertEqual(code, 202)
            self.assertEqual(len(empty_queue), 1)
            self.assertEqual(empty_queue[0]["message"], value)
            self.assertEqual(calls, ["store_uploads", "save_message_queue", "start_next_queued"])

    def test_replaced_start_background_task_and_tasks_reach_start_next_queued(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-q0000002"
        turn_id = "a" * 32
        entry = {
            "queue_id": "b" * 32,
            "task_id": task_id,
            "new_chat": True,
            "title": "Title",
            "message": f"msg-{value}",
            "chat_settings": {"model": "default"},
            "permission_mode": "default",
            "turn_id": turn_id,
            "prompt_attachments": [],
        }
        queue_list = [entry]
        started: list[tuple[str, str]] = []
        opened: list[str] = []
        with (
            patch.dict(server.state.tasks, clear=True),
            patch.object(server.state, "active_task_runners", set()),
            patch.object(server.state, "message_queue", queue_list),
            patch.object(server, "full_locked", return_value=False),
            patch.object(server, "read_options", return_value={**server.state.default_options}),
            patch.object(server, "open_task", side_effect=lambda tid, *_a: opened.append(tid)),
            patch.object(server, "sync_message_queue"),
            patch.object(server, "start_background_task", side_effect=lambda tid, msg: started.append((tid, msg))),
        ):
            server.start_next_queued()
            self.assertEqual(queue_list, [])
            self.assertEqual(opened, [task_id])
            self.assertEqual(started, [(task_id, f"msg-{value}")])

    def test_replaced_file_paths_and_retention_hooks_take_effect(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-q0000003"
        turn_id = "c" * 32
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue_file = root / "queue.json"
            entry = {
                "queue_id": "d" * 32,
                "task_id": task_id,
                "turn_id": turn_id,
                "new_chat": True,
                "message": f"saved-{value}",
            }
            with (
                patch.object(server.paths, "message_queue_file", queue_file),
                patch.object(server.state, "message_queue", [entry]),
            ):
                server.save_message_queue()
            reloaded: list[dict] = []
            with (
                patch.object(server.paths, "message_queue_file", queue_file),
                patch.object(server.state, "message_queue", reloaded),
                patch.dict(server.state.tasks, clear=True),
            ):
                server.load_message_queue()
                self.assertEqual([item["message"] for item in reloaded], [f"saved-{value}"])

            # delete_expired_chats uses replaced scheduled_chat_activity, DATA_ROOT, and delete_chat
            deleted_calls: list[str] = []
            with (
                patch.object(server.paths, "data_root", root),
                patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "updated_at": "2020-01-01T00:00:00+00:00"}}, clear=True),
                patch.object(server.state, "message_queue", []),
                patch.object(server, "scheduled_chat_activity", return_value={}),
                patch.object(server, "chat_retention_days", return_value=7),
                patch.object(server, "delete_chat", side_effect=lambda tid, _due: deleted_calls.append(tid) or ("deleted", "")),
                patch.object(server, "store", types.SimpleNamespace(write_task=lambda *_a: None)),
                patch.object(server, "save_task_index"),
            ):
                server.delete_expired_chats(now=2_000_000_000.0)
                self.assertTrue((root / server.RETENTION_TIMES_NAME).is_file())


if __name__ == "__main__":
    unittest.main()
