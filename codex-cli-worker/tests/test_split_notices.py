"""The split of the run notices: notices.py never imports server, a notice for an invented task keeps its text
and fields, and every replaced server name takes effect at the moment of the call.
"""
from __future__ import annotations

import subprocess
import sys
import threading
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
import notices  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "MOBILE_APP_NOTIFY_PREFIX",
    "NEEDS_YES_MAX",
    "GITHUB_WAITS",
    "WAIT_NOTIFY_PREFIX",
    "PERMISSION_REASON_MAX",
    "notify",
    "current_turn",
    "exchange_source",
    "unattended_mode",
    "background_task",
    "unattended_run",
    "needs_yes_steps",
    "schedule_name",
    "notify_stopped_early",
    "notify_task_outcome",
    "wait_notification_id",
    "task_waits_on_owner",
    "dismiss_wait_notice",
    "dismiss_wait_notice_async",
    "notify_question",
    "notify_permission",
    "notify_permission_async",
)


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing notices leaves server out of sys.modules."""
        code = (
            "import sys; sys.path.insert(0, %r); "
            "import notices; "
            "raise SystemExit(1 if 'server' in sys.modules else 0)"
        ) % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the worker read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class NoticeBehaviorAndPatchTests(unittest.TestCase):
    """An invented task keeps its notice text and fields, and replaced server names reach notices."""

    def test_notice_for_invented_task_keeps_text_and_fields(self):
        value = uuid.uuid4().hex
        task_id = f"task-{value}"
        turn_id = f"turn-{value}"
        invented_task = {
            "task_id": task_id,
            "status": "waiting_for_input",
            "current_turn_id": turn_id,
            "turns": [{"turn_id": turn_id}],
            "title": f"Title {value}",
        }
        calls: list[tuple[str, dict]] = []

        def fake_ha_service(service: str, data: dict) -> tuple[bool, str]:
            calls.append((service, data))
            return True, ""

        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "tasks", {task_id: invented_task}))
            stack.enter_context(patch.object(server, "read_options", lambda: {"notify_service": "notify.mobile_app_phone"}))
            stack.enter_context(patch.object(server, "call_ha_service", fake_ha_service))
            stack.enter_context(patch.object(server, "redact", lambda text: text))
            server.notify_task_outcome(
                task_id,
                "needs_input",
                "",
                turn_id=turn_id,
                question=f"Proceed {value}?",
                choices=["Yes", "No"],
            )

        self.assertEqual(len(calls), 1)
        service, payload = calls[0]
        self.assertEqual(service, "notify.mobile_app_phone")
        self.assertEqual(payload["title"], "Codex needs input")
        self.assertEqual(payload["message"], f"Proceed {value}? Task: {task_id}")
        self.assertEqual(payload["data"]["tag"], f"codex_cli_wait_{task_id}")
        self.assertEqual(
            payload["data"]["actions"],
            [
                {"action": f"{server.CHOICE_ACTION_PREFIX}0_{turn_id}_{task_id}", "title": "Yes"},
                {"action": f"{server.CHOICE_ACTION_PREFIX}1_{turn_id}_{task_id}", "title": "No"},
            ],
        )

    def test_replaced_server_names_take_effect(self):
        value = uuid.uuid4().hex
        task_id = f"task-{value}"
        sent: list[tuple[str, str, dict]] = []
        dismissed: list[str] = []

        def capture_notify(title: str, message: str, **kwargs) -> None:
            sent.append((title, message, kwargs))

        waiting_task = {
            "task_id": task_id,
            "status": "running",
            "current_turn_id": "t1",
            "turns": [{"turn_id": "t1", "task_source": "schedule", "needs_yes": True}],
            "approvals": [{"turn_id": "t1", "status": "needs_yes", "tool": "other"}],
            "title": "Fallback",
        }
        completed_task = {"task_id": task_id, "status": "completed", "turns": [], "approvals": []}

        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "tasks", {task_id: waiting_task}))
            stack.enter_context(patch.object(server, "notify", capture_notify))
            stack.enter_context(patch.object(server.notices_engine, "schedule_name", lambda _tid, _turn: f"Sched-{value}"))
            server.notify_stopped_early(task_id)

        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "Codex needs permission")
        self.assertIn(f"Sched-{value} stopped early: a step needs your yes.", sent[0][1])
        self.assertEqual(sent[0][2]["notification_id"], f"codex_cli_wait_{task_id}")
        self.assertEqual(sent[0][2]["push_tag"], f"codex_cli_wait_{task_id}")

        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "tasks", {task_id: completed_task}))
            stack.enter_context(patch.object(server, "read_options", lambda: {"notify_service": ""}))
            stack.enter_context(patch.object(server, "dismiss_persistent_notification", lambda nid: dismissed.append(nid)))
            server.dismiss_wait_notice(task_id)

        self.assertEqual(dismissed, [f"codex_cli_wait_{task_id}"])

        for source in ("schedule", "older channel"):
            with self.subTest(source=source):
                self.assertEqual(notices.unattended_mode({"task_source": source}), "default")
                self.assertTrue(notices.unattended_run({"task_source": source}))
        for task in ({}, {"task_source": None}, {"task_source": ""}):
            with self.subTest(task=task):
                self.assertIsNone(notices.unattended_mode(task))
                self.assertFalse(notices.unattended_run(task))

        perm_calls: list[tuple[str, dict]] = []
        event = threading.Event()
        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "notify_permission", lambda tid, app, ev: perm_calls.append((tid, app))))
            server.notify_permission_async(task_id, {"kind": "command", "reason": value}, event)
            # Wait briefly for the daemon thread spawned by notify_permission_async.
            deadline = threading.Event()
            for _ in range(50):
                if perm_calls:
                    break
                deadline.wait(0.02)
        self.assertEqual(perm_calls, [(task_id, {"kind": "command", "reason": value})])


if __name__ == "__main__":
    unittest.main()
