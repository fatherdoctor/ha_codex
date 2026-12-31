"""The split of the activity event log: activity_events.py never imports server,
every name a test replaces, on server, on task_records or on the activity instance, reaches the moved code
at the moment of the call, and event order, row fields, and value masking stay intact.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
import task_records  # noqa: E402
import worker_constants  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "ActivityPhaseClock", "set_activity_base", "start_activity", "note_activity_approvals",
    "start_phase", "finish_phase", "clip_activity_text", "display_command", "display_config_path",
    "is_final_answer", "activity_step_from_item", "append_activity_step", "append_activity_error",
    "auto_review_step", "record_activity_event", "public_activity_step", "summarize_turn_timings",
    "format_turn_timings", "record_turn_timings", "activity_payload_locked", "activity_file",
    "finish_activity", "load_stored_activity",
)


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing activity_events leaves the name server out of sys.modules."""
        code = ("import sys; sys.path.insert(0, %r); "
                "import activity_events; "
                "raise SystemExit(1 if 'server' in sys.modules else 0)") % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """Replaced state, folders, limits, and helpers on server reach the moved activity code."""

    def test_replaced_state_folders_limit_and_masking_reach_activity_events(self):
        """task_activity, task_root, CONFIG_ROOT, ACTIVITY_MAX_STEPS, redact, and helpers take effect."""
        value = uuid.uuid4().hex
        turn_id = uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            tasks_dir = root / "alt_tasks"
            config_dir = root / "alt_config"
            activity_state: dict = {}

            stack.enter_context(patch.object(server.state, "task_activity", activity_state))
            stack.enter_context(patch.dict(server.state.tasks, {"chat-1": {"task_id": "chat-1", "status": "running",
                                                                     "current_turn_id": turn_id}}, clear=True))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server.paths, "config_root", config_dir))
            stack.enter_context(patch.object(worker_constants, "ACTIVITY_MAX_STEPS", 2))
            stack.enter_context(patch.object(server, "redact", lambda text: text.replace(value, "[custom-mask]")))
            stack.enter_context(patch.object(task_records, "write_task_log"))
            stack.enter_context(patch.object(server, "record_diagnostic"))

            server.start_activity("chat-1", turn_id)
            self.assertIn("chat-1", activity_state)

            server.record_activity_event("chat-1", {
                "type": "item.completed",
                "item": {"id": "cmd-1", "type": "command_execution",
                         "command": f"/bin/sh -lc 'echo {value}'", "aggregated_output": value, "exit_code": 0},
            })
            server.record_activity_event("chat-1", {
                "type": "item.completed",
                "item": {"id": "fc-1", "type": "file_change", "status": "completed",
                         "changes": [{"path": str(config_dir / "automations.yaml"), "kind": "update"}]},
            })
            server.record_activity_event("chat-1", {
                "type": "item.completed",
                "item": {"id": "r-1", "type": "reasoning", "text": "Third step past cap"},
            })

            steps = activity_state["chat-1"]["steps"]
            self.assertEqual(len(steps), 3)
            self.assertEqual(steps[0]["text"], "echo [custom-mask]")
            self.assertEqual(steps[0]["output"], "[custom-mask]")
            self.assertEqual(steps[1]["files"], [{"path": "automations.yaml", "kind": "update"}])
            self.assertEqual(steps[2]["text"], server.ACTIVITY_LIMIT_NOTE)

            server.state.tasks["chat-1"]["status"] = "completed"
            server.finish_activity("chat-1")
            saved_path = server.activity_file("chat-1", turn_id)
            self.assertEqual(saved_path, tasks_dir / "chat-1" / "turns" / turn_id / server.ACTIVITY_FILE)
            self.assertTrue(saved_path.is_file())
            stored = server.load_stored_activity("chat-1", turn_id)
            self.assertIsNotNone(stored)
            self.assertEqual(len(stored["steps"]), 3)

    def test_replaced_turn_command_and_phase_helpers_reach_record_activity_event(self):
        """record_activity_event calls the replaced task_records.turn_command and the instance's start_phase."""
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "task_activity", {}))
            stack.enter_context(patch.object(server, "record_diagnostic"))
            stack.enter_context(patch.object(task_records, "turn_command", return_value="review"))
            phases: list[tuple[str, str, str]] = []
            stack.enter_context(patch.object(server.activity_events_engine, "start_phase",
                                             side_effect=lambda tid, phase, text: phases.append((tid, phase, text))))

            server.start_activity("chat-1", "turn-1")
            server.record_activity_event("chat-1", {"type": "turn.started"})
            self.assertEqual(phases, [("chat-1", "command", server.COMMAND_STEPS["review"])])


class EventOrderFieldsAndMaskingTests(unittest.TestCase):
    """Event order, row fields, and runtime value masking stay intact."""

    def test_event_order_row_fields_and_runtime_masking(self):
        """Events keep order, update started items in place, expose expected fields, and mask runtime values."""
        value = uuid.uuid4().hex
        label = "token"
        turn_id = uuid.uuid4().hex
        final_json = json.dumps({"status": "completed", "summary": "Done", "question": "", "details": ""})
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            tasks_dir = Path(temporary).resolve() / "tasks"
            stack.enter_context(patch.object(server.state, "task_activity", {}))
            stack.enter_context(patch.dict(server.state.tasks, {"chat-1": {"task_id": "chat-1", "status": "running",
                                                                     "current_turn_id": turn_id}}, clear=True))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server, "api_token", return_value=value))
            stack.enter_context(patch.object(task_records, "write_task_log"))
            stack.enter_context(patch.object(server, "record_diagnostic"))

            server.start_activity("chat-1", turn_id)
            events = [
                {"type": "item.started", "item": {
                    "id": "cmd-1", "type": "command_execution", "status": "in_progress",
                    "command": f"/bin/sh -lc 'env {label}={value}'", "aggregated_output": "", "exit_code": None,
                }},
                {"type": "item.completed", "item": {
                    "id": "cmd-1", "type": "command_execution", "status": "completed",
                    "command": f"/bin/sh -lc 'env {label}={value}'",
                    "aggregated_output": f"Authorization: Bearer {value}", "exit_code": 0,
                }},
                {"type": "auto_review", "review_id": "rev-1", "action": "command", "status": "approved"},
                {"type": "item.completed", "item": {
                    "id": "msg-1", "type": "agent_message", "phase": "commentary", "text": "Working on it.",
                }},
                {"type": "item.completed", "item": {
                    "id": "msg-final", "type": "agent_message", "phase": "final_answer", "text": final_json,
                }},
                {"type": "error", "message": f"failed with {value}"},
            ]
            for event in events:
                server.record_activity_event("chat-1", event)

            with server.state.lock:
                running = server.activity_payload_locked(server.state.task_activity["chat-1"], after=0)
                partial = server.activity_payload_locked(server.state.task_activity["chat-1"], after=running["seq"] - 1)

            self.assertEqual(list(running.keys()), ["turn_id", "seq", "running", "total", "steps", "elapsed_ms"])
            self.assertEqual(running["total"], 4)
            self.assertEqual([step["kind"] for step in running["steps"]], ["command", "notice", "message", "error"])
            self.assertEqual([step["index"] for step in running["steps"]], [0, 1, 2, 3])
            self.assertEqual(len(partial["steps"]), 1)
            self.assertEqual(partial["steps"][0]["kind"], "error")

            cmd_row = running["steps"][0]
            for field in ("id", "kind", "status", "text", "output", "output_truncated",
                          "exit_code", "seq", "index", "started_at", "duration_ms"):
                self.assertIn(field, cmd_row)
            self.assertIsInstance(cmd_row["duration_ms"], int)
            self.assertNotIn("id", running["steps"][3])
            for step in running["steps"]:
                self.assertNotIn(value, step["text"] + step.get("output", ""))
                if step["kind"] in {"command", "error"}:
                    self.assertIn("[redacted]", step["text"] + step.get("output", ""))

            server.state.tasks["chat-1"]["status"] = "failed"
            server.state.tasks["chat-1"]["summary"] = f"Error {value}"
            server.finish_activity("chat-1")
            stored = server.load_stored_activity("chat-1", turn_id)
            self.assertIsNotNone(stored)
            self.assertEqual(list(stored.keys()), ["turn_id", "seq", "running", "total", "steps", "timings"])
            self.assertEqual(stored["steps"][-1]["kind"], "outcome")
            self.assertNotIn(value, stored["steps"][-1]["text"])


if __name__ == "__main__":
    unittest.main()
