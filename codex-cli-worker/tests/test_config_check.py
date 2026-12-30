"""The saved check fields of a chat: a launch failure, a cancellation and a new turn empty them."""
from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server
from chat_stores import own_runners


class TerminalOutcomeResetTests(unittest.TestCase):
    """Launch failures, cancellations, and new turns never carry the previous turn's check."""

    STALE = {
        "config_check": {"result": "invalid", "errors": "old", "warnings": ""},
        "recovery_files": [{"path": "automations.yaml", "copy": "/old/copy"}],
    }

    def setUp(self):
        """Give the worker one task whose previous turn failed the check."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", root / "codex"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "write_task_log"))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.events = []
        self.stack.enter_context(patch.object(
            server, "fire_ha_event", side_effect=lambda _event, data: (self.events.append(data) or True, "")))
        self.stack.enter_context(patch.object(server, "start_background_task"))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.paths.codex_home / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True)
        (session_dir / f"rollout-2026-09-20T01-00-00-{self.session_id}.jsonl").write_text("{}\n")
        response = self.client.post("/tasks", json={"prompt": "Edit the automation"}, headers=self.headers)
        self.task_id = response.json["task_id"]
        server.update_task(self.task_id, status="failed", session_id=self.session_id, summary="Bad edit",
                           completed_at=server.utc_now(), **self.STALE)
        server.state.active_task_runners.discard(self.task_id)

    def assert_reset(self, record):
        """The record carries an empty check and no recovery files."""
        self.assertEqual(record["config_check"], server.EMPTY_CONFIG_CHECK)
        self.assertEqual(record["recovery_files"], [])

    def test_new_turn_starts_without_the_previous_check(self):
        """A new turn starts with an empty check and no recovery files; the earlier turn keeps its own."""
        response = self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        task = server.state.tasks[self.task_id]
        self.assert_reset(task)
        self.assert_reset(task["turns"][-1])
        self.assertEqual(task["turns"][0]["config_check"]["result"], "invalid")

    def test_failed_launch_resets_and_reports_the_fields(self):
        """A failed launch clears the check and recovery files on the task, its turn, and the result event."""
        self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        server.state.tasks[self.task_id].update(self.STALE)
        server.fail_task_launch(self.task_id, RuntimeError("no binary"))
        self.assert_reset(server.state.tasks[self.task_id])
        self.assert_reset(server.state.tasks[self.task_id]["turns"][-1])
        self.assert_reset(self.events[-1])

    def test_cancellation_resets_and_reports_the_fields(self):
        """A cancellation clears the check and recovery files on the task, its turn, and the result event."""
        self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        server.state.tasks[self.task_id].update(self.STALE)
        ok, _proc, error = server.request_task_cancellation(self.task_id)
        self.assertTrue(ok, error)
        self.assert_reset(server.state.tasks[self.task_id])
        self.assert_reset(server.state.tasks[self.task_id]["turns"][-1])
        self.assertTrue(server.publish_cancelled_task_outcome(self.task_id))
        self.assert_reset(self.events[-1])


if __name__ == "__main__":
    unittest.main()
