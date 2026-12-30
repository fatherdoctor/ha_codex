"""The start moves only this app's own older /config/AGENTS.md, and the chat page says what it left or moved.

Another tool can keep its own AGENTS.md in /config, often tracked in git. The app moves a file there only when it
holds the sentence that every starter text of an older version of this app wrote. Any other file stays.
"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app_folders import isolated_app_folders
from test_server import server

# The opening of the starter text that versions before 0.4 wrote to /config/AGENTS.md, line breaks included.
OLD_STARTER = (
    "# Instructions for Codex in this home\n\n"
    "This file is `/config/AGENTS.md`. Codex reads it when a chat starts. The app wrote this starter text once, on its\n"
    "first start, because the home had no instructions yet. The file is yours: change it, add the rules of your home, or\n"
    "delete it. The editor is in the chat page under Settings > Workspace instructions.\n"
)
# An invented AGENTS.md of another agent tool, without the app's sentence.
OTHER_TOOL = "# Repository guidelines\n\nRun the configuration check before every commit.\n"
TOKEN = "invented-worker-token-for-tests-0123456789"


class AgentsMigrate(unittest.TestCase):
    """migrate_agents_file(), the starter beside it, and the notice, in a temporary copy of the app's folders."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(isolated_app_folders(server, Path(folder.name)).close)
        self.legacy = server.paths.legacy_agents_path
        self.agents = server.paths.agents_path
        self.backup = server.paths.agents_move_backup
        self.backup.parent.mkdir(parents=True, exist_ok=True)

    def run_quiet(self, function):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            result = function()
        self.log = log.getvalue()
        return result

    def notice_from_the_page(self):
        with patch.object(server, "api_token", return_value=TOKEN):
            response = server.app.test_client().get("/agents", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(response.status_code, 200)
        return response.get_json()["notice"]

    # Another tool's file

    def test_another_tools_file_stays_in_config(self):
        self.legacy.write_text(OTHER_TOOL, encoding="utf-8")
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), OTHER_TOOL)
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.backup.exists())
        self.assertIn("did not write it", self.log)

    def test_the_owners_own_rules_without_the_starter_sentence_stay(self):
        self.legacy.write_text("Owner rules\n", encoding="utf-8")
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), "Owner rules\n")

    def test_the_page_says_another_tools_file_stays(self):
        self.legacy.write_text(OTHER_TOOL, encoding="utf-8")
        self.run_quiet(server.migrate_agents_file)
        notice = self.notice_from_the_page()
        self.assertIn(str(self.legacy), notice)
        self.assertIn("did not write", notice)
        self.assertIn("Workspace instructions", notice)

    def test_another_tools_file_does_not_stop_the_starter(self):
        self.legacy.write_text(OTHER_TOOL, encoding="utf-8")
        self.run_quiet(server.migrate_agents_file)
        self.assertTrue(self.run_quiet(server.write_starter_agents_file))
        self.assertTrue(self.agents.is_file())
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), OTHER_TOOL)

    def test_a_link_in_config_is_not_moved(self):
        target = self.legacy.parent / "elsewhere.md"
        target.write_text(OLD_STARTER, encoding="utf-8")
        self.legacy.symlink_to(target)
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertTrue(self.legacy.is_symlink())
        self.assertFalse(self.agents.exists())

    def test_a_file_too_large_for_the_editor_stays(self):
        self.legacy.write_bytes(OLD_STARTER.encode() + b"x" * server.AGENTS_MAX_BYTES)
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertTrue(self.legacy.is_file())

    # The app's own older file

    def test_an_old_app_file_is_moved_after_a_backup(self):
        text = OLD_STARTER + "\nOwner rules added later.\n"
        self.legacy.write_text(text, encoding="utf-8")
        self.assertTrue(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.agents.read_text(encoding="utf-8"), text)
        self.assertEqual(self.backup.read_text(encoding="utf-8"), text)
        self.assertFalse(os.path.lexists(self.legacy), "a copy would leave two instruction files")
        self.assertIn(str(self.agents), self.log)

    def test_the_page_names_the_backup_after_a_move(self):
        self.legacy.write_text(OLD_STARTER, encoding="utf-8")
        self.run_quiet(server.migrate_agents_file)
        notice = self.notice_from_the_page()
        self.assertIn(str(self.backup), notice)
        self.assertNotIn("did not write", notice)

    def test_the_move_runs_once_a_second_start_finds_nothing(self):
        self.legacy.write_text(OLD_STARTER, encoding="utf-8")
        self.assertTrue(self.run_quiet(server.migrate_agents_file))
        self.assertFalse(self.run_quiet(server.migrate_agents_file))

    def test_a_failed_move_keeps_the_old_file_and_does_not_stop_the_start(self):
        self.legacy.write_text(OLD_STARTER, encoding="utf-8")
        with patch.object(server.shutil, "copy2", side_effect=OSError(28, "No space left on device")):
            self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), OLD_STARTER)
        self.assertFalse(self.agents.exists())
        self.assertIn("Could not move", self.log)

    def test_no_starter_is_written_while_an_old_app_file_waits_in_config(self):
        self.legacy.write_text(OLD_STARTER, encoding="utf-8")
        self.assertFalse(self.run_quiet(server.write_starter_agents_file))
        self.assertFalse(self.agents.exists())

    # Both places

    def test_a_file_in_both_places_is_left_alone_and_logged(self):
        self.legacy.write_text(OLD_STARTER, encoding="utf-8")
        self.agents.write_text("New\n", encoding="utf-8")
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), OLD_STARTER)
        self.assertEqual(self.agents.read_text(encoding="utf-8"), "New\n")
        self.assertIn("Both", self.log)
        self.assertIn("Merge the two", self.notice_from_the_page())

    def test_another_tools_file_beside_the_apps_file_stays(self):
        self.legacy.write_text(OTHER_TOOL, encoding="utf-8")
        self.agents.write_text("New\n", encoding="utf-8")
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), OTHER_TOOL)
        self.assertEqual(self.agents.read_text(encoding="utf-8"), "New\n")

    # Nothing there

    def test_nothing_to_move_changes_nothing_and_the_page_shows_no_notice(self):
        self.assertFalse(self.run_quiet(server.migrate_agents_file))
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.notice_from_the_page(), "")

    def test_the_starter_goes_to_the_app_folder_not_config(self):
        self.assertTrue(self.run_quiet(server.write_starter_agents_file))
        self.assertTrue(self.agents.is_file())
        self.assertFalse(os.path.lexists(self.legacy))


if __name__ == "__main__":
    unittest.main()
