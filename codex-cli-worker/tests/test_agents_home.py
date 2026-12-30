"""AGENTS.md lives in the app's own addon_config folder, and Codex loads it from there."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from app_folders import isolated_app_folders
from test_server import server

ROOT = Path(__file__).resolve().parents[1]


class AgentsHome(unittest.TestCase):
    """link_agents_file() and the editor in a temporary tree shaped like the app's folders."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = self.root / "config"
        self.addon = self.root / "addon_config"
        self.data = self.root / "data"
        self.home = self.data / "codex-home"
        for path in (self.config, self.addon, self.home):
            path.mkdir(parents=True)
        self.legacy = self.config / "AGENTS.md"
        self.agents = self.addon / "AGENTS.md"
        self.link = self.home / "AGENTS.md"
        self.backup = self.data / "agents_before_move.md"
        patches = patch.multiple(
            server.paths, agents_path=self.agents, legacy_agents_path=self.legacy, codex_home=self.home,
            codex_agents_link=self.link, agents_move_backup=self.backup,
            codex_config_path=self.home / "config.toml")
        patches.start()
        self.addCleanup(patches.stop)

    def run_quiet(self, function):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            result = function()
        self.log = log.getvalue()
        return result

    # The path Codex loads and the editor uses

    def test_codex_loads_the_file_through_a_link_in_its_home(self):
        self.agents.write_text("Owner rules\n", encoding="utf-8")
        self.assertTrue(self.run_quiet(server.link_agents_file))
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), str(self.agents))
        self.assertEqual(self.link.read_text(encoding="utf-8"), "Owner rules\n")

    def test_the_link_is_made_even_before_the_file_exists(self):
        self.assertTrue(self.run_quiet(server.link_agents_file))
        self.agents.write_text("Written later\n", encoding="utf-8")
        self.assertEqual(self.link.read_text(encoding="utf-8"), "Written later\n")

    def test_a_correct_link_is_left_as_it_is(self):
        self.run_quiet(server.link_agents_file)
        self.assertFalse(self.run_quiet(server.link_agents_file))

    def test_a_link_to_somewhere_else_is_repointed(self):
        self.link.symlink_to(self.root / "old-place.md")
        self.assertTrue(self.run_quiet(server.link_agents_file))
        self.assertEqual(os.readlink(self.link), str(self.agents))

    def test_a_regular_file_in_the_codex_home_is_never_replaced(self):
        self.link.write_text("Not ours\n", encoding="utf-8")
        self.assertFalse(self.run_quiet(server.link_agents_file))
        self.assertEqual(self.link.read_text(encoding="utf-8"), "Not ours\n")
        self.assertIn("left alone", self.log)

    def test_the_editor_reads_and_writes_the_app_folder(self):
        server.write_agents_file("Edited in the editor")
        self.assertEqual(self.agents.read_text(encoding="utf-8"), "Edited in the editor\n")
        self.assertEqual(server.read_agents_file(), "Edited in the editor\n")
        self.assertFalse(os.path.lexists(self.legacy))
        self.assertEqual(self.link.read_text(encoding="utf-8") if self.link.exists() else "Edited in the editor\n",
                         "Edited in the editor\n")

    # Only a regular file is read, and a save puts a regular file there

    def without_waiting(self, function):
        """Return function()'s result or the exception it raised; fail when it does not end."""
        result = []

        def call():
            try:
                result.append(function())
            except Exception as error:  # noqa: BLE001 - the test checks the type.
                result.append(error)

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        thread.join(3)
        self.assertTrue(result, "the call did not end")
        return result[0]

    def fingerprint_rules(self):
        with patch.multiple(server, codex_env=lambda: {}, build_app_server_args=lambda: [],
                            build_page_instructions=lambda: "", codex_workdir=lambda: str(self.root)):
            return server.live_fingerprint_rows()["rules"]

    def test_only_a_regular_file_is_read_and_a_save_replaces_the_rest(self):
        other = self.data / "other.md"
        cases = (
            ("link", lambda: self.agents.symlink_to(other)),
            ("named pipe", lambda: os.mkfifo(self.agents)),
        )
        self.link.symlink_to(self.agents)
        for name, make in cases:
            with self.subTest(name):
                other.write_text("Another file\n", encoding="utf-8")
                self.agents.unlink(missing_ok=True)
                make()
                self.assertIsInstance(self.without_waiting(server.read_agents_file), OSError)
                self.assertIsNone(self.without_waiting(server.owner_instructions_revision))
                rules = self.without_waiting(self.fingerprint_rules)
                self.assertIsInstance(rules, list)
                self.assertEqual([text for text in rules if text and "Another file" in text], [])

                saved = self.without_waiting(lambda: server.write_agents_file("Saved rules"))
                self.assertNotIsInstance(saved, Exception)
                self.assertEqual(other.read_text(encoding="utf-8"), "Another file\n")
                self.assertFalse(self.agents.is_symlink())
                self.assertTrue(self.agents.is_file())
                self.assertEqual(server.read_agents_file(), "Saved rules\n")
                self.assertEqual(list(self.addon.iterdir()), [self.agents], "no unfinished file stays")

    def test_an_edit_changes_the_fingerprint_and_the_revision(self):
        self.link.symlink_to(self.agents)
        seen = []
        for text in ("First rules", "Other rules"):
            server.write_agents_file(text)
            seen.append((self.fingerprint_rules(), server.owner_instructions_revision()))
        self.assertNotEqual(seen[0][0], seen[1][0])
        self.assertNotEqual(seen[0][1], seen[1][1])

    def test_a_save_keeps_the_permissions_of_the_file(self):
        self.agents.write_text("Owner rules\n", encoding="utf-8")
        self.agents.chmod(0o640)
        server.write_agents_file("Edited rules")
        self.assertEqual(self.agents.stat().st_mode & 0o777, 0o640)


class AgentsFileWritableWithoutCard(unittest.TestCase):
    """The owner's ruling of 2026-11-22: Codex writes the app's AGENTS.md in its own folder.

    In workspace-write, Codex's sandbox lets a write through without a permission card only inside the turn's
    writable roots, so the check is that the app's folder is one of them, on the page and over remote control.
    """

    TASK_ID = "20261122T120000Z-0a1b2c3d"

    def turn_roots(self, sandbox):
        """The sandboxPolicy the worker sends with a message, in a temporary task root."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        final = Path(folder.name) / "tasks" / self.TASK_ID / "turns" / "t1" / "final.json"
        final.parent.mkdir(parents=True)
        proc = type("Process", (), {"stdin": io.StringIO(), "poll": lambda _: None})()
        options = {**server.state.default_options, "codex_sandbox": sandbox}
        with patch.object(server, "task_root", return_value=Path(folder.name) / "tasks"), \
                patch.object(server, "task_mode_settings", return_value={
                    "sandbox": sandbox, "approval_policy": "on-request", "approvals_reviewer": "user"}):
            session = server.create_approval_session(self.TASK_ID, proc, "Edit my rules", final, None, {}, options)
        return session.turn_params["sandboxPolicy"]

    def covered(self, path, roots):
        return any(path.is_relative_to(root) for root in roots)

    def test_a_chat_on_the_page_writes_the_file_without_a_card(self):
        roots = self.turn_roots("workspace-write")["writableRoots"]
        self.assertTrue(self.covered(server.paths.agents_path, roots))
        self.assertIn(str(server.paths.addon_config_root), roots)

    def test_read_only_still_asks(self):
        self.assertNotIn("writableRoots", self.turn_roots("read-only"))

    def test_a_remote_control_chat_writes_the_file_without_a_card(self):
        args = server.relay_writable_roots_args()
        roots = json.loads(args[1].split("=", 1)[1])
        self.assertTrue(self.covered(server.paths.agents_path, roots))

    def test_the_root_is_the_app_folder_only_not_the_app_data(self):
        """The app's private files stay out: /addon_config is a separate mount from /data and /run."""
        roots = self.turn_roots("workspace-write")["writableRoots"]
        for private in (server.paths.worker_token_path, server.paths.options_path, Path("/run/s6/container_environment")):
            self.assertFalse(self.covered(private, roots), private)


class AgentsHomeDefaults(unittest.TestCase):
    """The real constants and the app's mounts, so the paths do not collide."""

    def test_the_paths_are_the_app_folder_and_codex_home(self):
        self.assertEqual(server.paths.agents_path, Path("/addon_config/AGENTS.md"))
        self.assertEqual(server.paths.legacy_agents_path, Path("/homeassistant/AGENTS.md"))
        self.assertEqual(server.paths.codex_agents_link, server.paths.codex_home / "AGENTS.md")

    def test_config_yaml_maps_addon_config_apart_from_the_home_assistant_config(self):
        mounts = {m["type"]: m for m in yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))["map"]}
        self.assertEqual(mounts["addon_config"]["path"], "/addon_config")
        self.assertFalse(mounts["addon_config"]["read_only"])
        self.assertEqual(mounts["homeassistant_config"]["path"], "/homeassistant")

    def test_main_moves_then_offers_the_starter_then_links_after_the_codex_config(self):
        calls = []

        class StopHere(Exception):
            """Ends main() once the order is known."""

        def record(name, stop=False):
            def call(*_args, **_kwargs):
                calls.append(name)
                if stop:
                    raise StopHere
            return call

        # The steps this test does not replace (the chat move, the old sign-in images) run in a temporary copy
        # of /data, /homeassistant and /addon_config.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with (
            isolated_app_folders(server, Path(folder.name)),
            patch.object(server, "read_options", return_value={}),
            patch.object(server, "make_worker_undumpable", return_value=True),
            patch.object(server, "migrate_agents_file", side_effect=record("migrate")),
            patch.object(server, "write_starter_agents_file", side_effect=record("starter")),
            patch.object(server, "ensure_runtime_files", side_effect=record("ensure")),
            patch.object(server, "link_agents_file", side_effect=record("link")),
            patch.object(server, "write_full_access_requirements_at_start", side_effect=record("done", stop=True)),
            self.assertRaises(StopHere),
        ):
            server.main()
        self.assertEqual(calls, ["migrate", "starter", "ensure", "link", "done"])


if __name__ == "__main__":
    unittest.main()
