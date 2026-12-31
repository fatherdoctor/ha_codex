"""The add-on does not judge a turn after it ends: no file parse, no configuration check, no dashboard save, no
changed-file verdicts, no screenshots, no review notes.

Codex checks and saves its own work with its tools, as the app's instructions say. Other writers (an automation, another app, a person in the
file editor) can change files under /homeassistant while a turn runs; the answer must not blame those changes on the turn.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from app_server_fixture import StubAppServer
from chat_scripts import chat_source
import test_backups
from test_server import server

WORKER = Path(server.__file__).parent
KEY_NAME = "SUPERVISOR_TOKEN"
DASHBOARD = {"data": {"config": {"views": [{"path": "home"}]}}}


class NoChecksAfterTheTurnTests(unittest.TestCase):
    """A whole exchange in which Codex, or only someone else, changes configuration files."""

    setUp = test_backups.RunTests.setUp
    steps = test_backups.RunTests.steps

    @contextlib.contextmanager
    def home_assistant_calls(self):
        """Give the worker a key and record every call it sends, by REST or WebSocket; no call gets an answer.

        A dashboard save, a readback and a configuration check all go out this way, and so would a lookup of Home
        Assistant's address before the turn. The result event has a stand-in in setUp.
        """
        calls = []

        def refuse(*args, **kwargs):
            calls.append((args, kwargs))
            raise requests.ConnectionError("no Home Assistant in this test")

        with patch.dict(os.environ, {KEY_NAME: "x" * 40}), \
             patch.object(requests.Session, "request", side_effect=refuse), \
             patch.object(server.ha_client.websocket, "create_connection", side_effect=refuse, create=True):
            yield calls

    def test_a_dashboard_file_that_codex_changed_is_not_checked_or_saved(self):
        """The answer of a message that changed a dashboard file causes no call to Home Assistant, so no save."""
        path = self.config / ".storage" / "lovelace"
        process = StubAppServer(
            "019fc242-910a-7c92-a17d-54c014e19fc4",
            {"status": "completed", "summary": "Added the view", "question": "", "details": "Notes"},
            items=[{"id": "item_0", "type": "fileChange", "status": "completed",
                    "changes": [{"path": str(path), "kind": {"type": "add"}}]}],
            on_turn=lambda: path.write_text(json.dumps(DASHBOARD), encoding="utf-8"),
        )
        with patch.object(server.subprocess, "Popen", return_value=process), self.home_assistant_calls() as calls:
            server.run_task(self.task_id, "Add a view to my dashboard")
        task = server.state.tasks[self.task_id]
        self.assertEqual(calls, [])
        self.assertEqual((task["status"], task["summary"], task["details"]), ("completed", "Added the view", "Notes"))
        self.assertEqual(task["lovelace_results"], [])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), DASHBOARD)

    def codex_that_edits_nothing(self, *, outside_writes):
        """A fake Codex that only answers, while another writer changes files under /homeassistant during the turn."""
        def write_outside():
            for rel, content in outside_writes.items():
                path = self.config / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

        process = StubAppServer(
            "019fc242-910a-7c92-a17d-54c014e19fc4",
            {"status": "completed", "summary": "Here is the answer", "question": "", "details": "Notes"},
            on_turn=write_outside,
        )
        return patch.object(server.subprocess, "Popen", return_value=process)

    def test_a_config_file_changed_outside_the_turn_gives_no_warning(self):
        """Files another writer changed get no 'previous version' line, no review note, no screenshot and no save."""
        outside = {
            "automations.yaml": "- alias: written by something else\n",
            "scripts_manual.yaml": "b: 2\n",
            ".storage/lovelace.kitchen": json.dumps(DASHBOARD),
        }
        with self.codex_that_edits_nothing(outside_writes=outside), self.home_assistant_calls() as calls:
            server.run_task(self.task_id, "What does the kitchen dashboard show?")
        task = server.state.tasks[self.task_id]
        self.assertEqual(calls, [])
        self.assertEqual(task["lovelace_results"], [])
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["summary"], "Here is the answer")
        self.assertEqual(task["details"], "Notes")
        self.assertNotIn("backups", task)
        self.assertNotIn("backups", self.events[-1])
        self.assertEqual(task.get("verification") or [], [])
        self.assertEqual(self.events[-1]["verification"], [])
        self.assertEqual(self.events[-1]["verification_attachments"], [])

    def test_a_broken_file_from_another_writer_does_not_fail_the_turn(self):
        """A turn in which Codex edits nothing ends as completed, also when another writer leaves broken YAML."""
        outside = {"automations.yaml": "- alias: [broken\n", "configuration.yaml": "homeassistant: {\n"}
        with self.codex_that_edits_nothing(outside_writes=outside), self.home_assistant_calls() as calls:
            server.run_task(self.task_id, "How many automations do I have?")
        task = server.state.tasks[self.task_id]
        self.assertEqual(calls, [])
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["error"], "")
        self.assertEqual(task["details"], "Notes")
        self.assertEqual((task["validation_errors"], task["recovery_files"]), ([], []))
        self.assertEqual(task["config_check"], server.EMPTY_CONFIG_CHECK)
        self.assertEqual(self.events[-1]["validation_errors"], [])

    def test_codex_checks_yaml_with_the_cli(self):
        """The options for the app's own check and save are gone; the instructions give both jobs to Codex."""
        for option in ("config_check", "auto_save_lovelace"):
            self.assertNotIn(option, server.state.default_options)
            self.assertNotIn(f"  {option}:", (WORKER / "config.yaml").read_text(encoding="utf-8"))
        instructions = server.build_page_instructions()
        self.assertIn("The worker checks nothing after you finish", instructions)
        self.assertIn("`ha core check`", instructions)
        self.assertIn("run `ha core check` before a reload or a restart", instructions)
        self.assertIn("A new `!include` always needs the full check", instructions)
        self.assertIn("except for the edits to `automations.yaml`, `scripts.yaml` and `scenes.yaml`", instructions)
        self.assertNotIn("auto_save_lovelace", instructions)

    def test_a_new_install_gets_cli_check_guidance_in_its_editable_starter_file(self):
        """A new AGENTS.md points to the CLI check and the Home Assistant MCP server."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            agents = root / "addon_config" / "AGENTS.md"
            with patch.multiple(server.paths, agents_path=agents, codex_config_path=root / "codex-home" / "config.toml",
                                legacy_agents_path=root / "homeassistant" / "AGENTS.md"), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(server.write_starter_agents_file())
            written = " ".join(agents.read_text(encoding="utf-8").split())
        self.assertIn("`ha core check`", written)
        self.assertIn("`home_assistant_mcp`", written)
        self.assertIn("except where the built-in text says another way for that file", written)
        self.assertIn("The app checks and saves nothing on its own.", written)

    def test_credential_copies_are_still_removed_from_the_backup_folder(self):
        """Dropping the verdicts keeps the one tidy-up that matters: no credential copy stays in the folder."""
        def copy_secret():
            backup = self.run_dir / server.BACKUP_DIR / "secrets.yaml"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text("token: invented-value\n", encoding="utf-8")

        process = StubAppServer(
            "019fc242-910a-7c92-a17d-54c014e19fc4",
            {"status": "completed", "summary": "Done", "question": "", "details": ""},
            on_turn=copy_secret,
        )
        with patch.object(server.subprocess, "Popen", return_value=process):
            server.run_task(self.task_id, "Tidy the secrets file")
        self.assertFalse((self.run_dir / server.BACKUP_DIR / "secrets.yaml").exists())

    def test_the_removed_layer_stays_removed(self):
        """No code path is left that words a verdict on a turn."""
        self.assertFalse(hasattr(server, "review_backups"))
        for module in sorted(WORKER.glob("*.py")):
            self.assertNotIn("Verification needs review", module.read_text(encoding="utf-8"), module.name)
        chat = chat_source()
        self.assertNotIn("No previous version saved", chat)
        self.assertNotIn("renderBackups", chat)


if __name__ == "__main__":
    unittest.main()
