"""Partial success when a saved chat's choice cannot carry over to New chat."""

import json
import unittest
from unittest.mock import patch

import test_conversations as conversations
from test_server import server
import task_store


class ChatDefaultsTests(unittest.TestCase):
    setUp = conversations.ConversationTests.setUp
    post = conversations.ConversationTests.post
    create = conversations.ConversationTests.create
    finish = conversations.ConversationTests.finish

    def test_saved_choice_survives_a_failed_defaults_write(self):
        (self.root / "data").mkdir()
        defaults_path = server.paths.data_root / server.LAST_CHAT_SETTINGS_NAME
        write = task_store.atomic_json_write

        def write_except_defaults(path, data):
            if path == defaults_path:
                raise OSError("Defaults file is unavailable")
            return write(path, data)

        cases = (
            ("permission_mode", "read-only", "new_chat_permission_mode"),
            ("chat_settings", {"model": "gpt-6-luna", "reasoning_effort": "max", "fast": None}, "new_chat_settings"),
        )
        for field, choice, default in cases:
            with self.subTest(field=field):
                task_id = self.create()
                self.finish(task_id)
                before = self.client.get("/chat-options", headers=self.headers).json[default]
                with patch.object(task_store, "atomic_json_write", side_effect=write_except_defaults):
                    response = self.post(f"/tasks/{task_id}/settings", {field: choice})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json["ok"])
                self.assertEqual(response.json[field], choice)
                saved = json.loads((self.root / "tasks" / task_id / "task.json").read_text())
                self.assertEqual(saved[field], choice)
                self.assertEqual(self.client.get("/chat-options", headers=self.headers).json[default], before)
                self.assertTrue(response.json.get("warning"))
                self.assertEqual(self.post("/chat-options/new-chat", {field: choice}).status_code, 200)
                self.assertEqual(self.client.get("/chat-options", headers=self.headers).json[default], choice)
