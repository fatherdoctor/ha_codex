"""Chats that an earlier version saved with checks: how they read now, and that a new message starts without them.

The check tool is gone. Its saved results and screenshots stay in old chats. All data is invented.
"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import time
import unittest
from unittest.mock import patch

import test_backups
from app_server_fixture import StubAppServer
from test_attachments import png_bytes
from test_server import server

THREAD = "019fc242-910a-7c92-a17d-54c014e19fc4"
EXACT = "https://kitchen.example.test/feed?item=private-value"
CHECK = {"operation": "entity", "status": "passed", "message": "Fine",
         "permission_candidates": [{"id": "one", "kind": "request", "label": "Kitchen feed", "url": EXACT}]}
LABELS_ONLY = {**CHECK, "permission_candidates": [{"id": "one", "kind": "request", "label": "Kitchen feed"}]}
PAGE = {"headers": {"X-Ingress-Path": "/api/hassio_ingress/test"},
        "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}


class OldChecksTests(unittest.TestCase):
    """One chat whose first message has a check and a screenshot in its record."""

    def setUp(self):
        test_backups.RunTests.setUp(self)
        value = secrets.token_hex(16)
        self.stack.enter_context(patch.object(server, "api_token", return_value=value))
        self.stack.enter_context(patch.object(server, "codex_login_status",
                                              return_value={"status_ok": True, "message": "ok"}))
        self.stack.enter_context(patch.object(server, "remote_control_summary", return_value={}))
        self.api = {"headers": {"Authorization": f"Bearer {value}"}}
        self.client = server.app.test_client()

    def save_old_chat(self, **changes):
        """Put the finished chat of an earlier version in the store."""
        result = {"status": "completed", "summary": "Done", "verification": [copy.deepcopy(CHECK)],
                  "verification_attachments": []}
        result.update(changes)
        server.state.tasks[self.task_id] = {
            "task_id": self.task_id, "session_id": THREAD, "current_turn_id": self.turn_id, **copy.deepcopy(result),
            "turns": [{"turn_id": self.turn_id, "message": "Check the kitchen", **copy.deepcopy(result)}],
        }

    def test_an_old_check_reads_whole_on_the_page_and_as_labels_with_the_api_credential(self):
        self.save_old_chat()
        for name, caller, expected in (("page", PAGE, CHECK), ("API credential", self.api, LABELS_ONLY)):
            with self.subTest(name):
                answer = self.client.get(f"/tasks/{self.task_id}", **caller)
                latest = self.client.get("/status", **caller)
                self.assertEqual((answer.status_code, latest.status_code), (200, 200))
                task = answer.json["task"]
                for record in (task, task["turns"][0], latest.json["latest_task"]):
                    self.assertEqual(record["verification"], [expected])
                self.assertEqual(EXACT in json.dumps([answer.json, latest.json]), caller is PAGE)

    def test_an_old_screenshot_is_served_until_it_expires(self):
        picture = png_bytes()
        for name, left, status in (("live", 3600, 200), ("expired", -1, 410)):
            with self.subTest(name):
                self.save_old_chat(verification_attachments=[{
                    "attachment_id": "a" * 32, "kind": "image", "origin": "verification", "path": "old/shot.png",
                    "name": "shot.png", "mime_type": "image/png", "size": len(picture),
                    "sha256": hashlib.sha256(picture).hexdigest(), "expires_at": time.time() + left}])
                path = server.get_task_dir(self.task_id) / "old" / "shot.png"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(picture)
                answer = self.client.get(f"/tasks/{self.task_id}/attachments/{'a' * 32}", **PAGE)
                self.assertEqual(answer.status_code, status)
                self.assertEqual(answer.data == picture, status == 200)
                answer.close()

    def test_a_new_message_in_each_mode_starts_without_the_old_checks_and_without_the_tool(self):
        for mode in server.protected_policy.MODES:
            with self.subTest(mode=mode):
                self.save_old_chat(verification_attachments=[{"attachment_id": "a" * 32, "origin": "verification"}])
                task = server.state.tasks[self.task_id]
                # The task-level fields still hold the checks of the first message when the second one starts.
                task.update(status="queued", permission_mode=mode, current_turn_id="b" * 32)
                task["turns"].append({"turn_id": "b" * 32, "message": "And now?", "status": "queued"})
                process = StubAppServer(THREAD, {"status": "completed", "summary": "All good", "question": "",
                                                 "details": ""})
                with patch.object(server.full_access, "is_on", return_value=True), \
                        patch.object(server.subprocess, "Popen", return_value=process) as popen:
                    server.run_task(self.task_id, "Check the kitchen", THREAD, "And now?")
                task = server.state.tasks[self.task_id]
                self.assertEqual((task["status"], task["summary"]), ("completed", "All good"), task.get("details"))
                self.assertEqual(process.params("thread/resume")["sandbox"],
                                 server.protected_policy.MODES[mode]["sandbox"])
                for record in (task, task["turns"][1], self.events[-1]):
                    self.assertEqual((record["verification"], record["verification_attachments"]), ([], []))
                self.assertEqual(task["turns"][0]["verification"], [CHECK])
                self.assertFalse([part for part in popen.call_args.args[0] if "mcp_servers.home_assistant." in part])


if __name__ == "__main__":
    unittest.main()
