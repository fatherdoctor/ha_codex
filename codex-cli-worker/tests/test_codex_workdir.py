"""Codex's working folder, /media/.agents/codex: created at start, used by every Codex process, never a way around a mask."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_server import server

SHIPPED_WORKDIR = server.CODEX_WORKDIR  # read before any test patches it


class CodexWorkdirTests(unittest.TestCase):
    """Where Codex starts, and what that changes for the checks that read the paths it names."""

    def setUp(self) -> None:
        # resolve(): the working folder check refuses a link anywhere in the path, the temp folder's included.
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "config"
        self.config.mkdir()
        self.media = self.root / "media"
        self.media.mkdir()
        self.workdir = self.media / ".agents" / "codex"
        self.enterContext(patch.object(server, "CONFIG_ROOT", self.config))
        self.enterContext(patch.object(server, "MEDIA_ROOT", self.media))
        self.enterContext(patch.object(server, "CODEX_WORKDIR", self.workdir))

    def test_first_start_creates_the_folder(self) -> None:
        """A first install has no /media/.agents/codex; the start makes it, with its parent, and logs nothing."""
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        printed.assert_not_called()
        self.assertTrue(self.workdir.is_dir())
        self.assertEqual(server.codex_workdir(), str(self.workdir))

    def test_a_later_start_leaves_the_owners_files_alone(self) -> None:
        """An existing folder keeps every file in it: the start never moves, empties or rewrites it."""
        self.workdir.mkdir(parents=True)
        note = self.workdir / "AGENTS.md"
        note.write_text("Owner notes\n", encoding="utf-8")
        server.ensure_codex_workdir()
        self.assertEqual(note.read_text(encoding="utf-8"), "Owner notes\n")
        self.assertEqual(sorted(p.name for p in self.workdir.iterdir()), ["AGENTS.md"])

    def test_a_folder_that_cannot_be_made_falls_back_to_config(self) -> None:
        """When /media/.agents/codex cannot be made, the start goes on and Codex works from CONFIG_ROOT as before."""
        (self.media / ".agents").write_text("not a folder", encoding="utf-8")
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        self.assertIn("Cannot create", printed.call_args.args[0])
        self.assertEqual(server.codex_workdir(), str(self.config))

    def test_a_link_is_not_followed(self) -> None:
        """A link at /media/.agents/codex could point Codex anywhere; it is not used as the working folder."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.workdir.parent.mkdir(parents=True)
        self.workdir.symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(server.codex_workdir(), str(self.config))

    def test_a_link_higher_in_the_path_is_not_followed(self) -> None:
        """A link at /media/.agents is refused too, and the start creates nothing through it."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.media / ".agents").symlink_to(elsewhere, target_is_directory=True)
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        self.assertEqual(list(elsewhere.iterdir()), [], "nothing is made through the link")
        self.assertEqual(server.codex_workdir(), str(self.config))
        printed.assert_called_once()
        line = printed.call_args.args[0]
        self.assertIn(f"has a link in its path, at {self.media / '.agents'};", line)
        # Codex cannot build its sandbox past a link named .agents: the line says so, and how to end it.
        self.assertIn(f"Until the link {self.media / '.agents'} is removed, Codex cannot run commands", line)
        self.assertIn("Read only still works.", line)

    def test_a_link_at_the_last_part_is_named_and_leaves_the_sandbox_alone(self) -> None:
        """A link at /media/.agents/codex is named in the line; it does not stop the sandbox, so no warning."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.workdir.parent.mkdir(parents=True)
        self.workdir.symlink_to(elsewhere, target_is_directory=True)
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        printed.assert_called_once()
        line = printed.call_args.args[0]
        self.assertIn(f"has a link in its path, at {self.workdir};", line)
        self.assertNotIn("Until the link", line)

    def test_a_link_to_nothing_higher_in_the_path_is_named_too(self) -> None:
        """A broken link at /media/.agents still stops the sandbox, so the line warns about it as well."""
        (self.media / ".agents").symlink_to(self.root / "missing", target_is_directory=True)
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        self.assertEqual(server.codex_workdir(), str(self.config))
        self.assertIn(f"Until the link {self.media / '.agents'} is removed", printed.call_args.args[0])

    def test_a_link_higher_in_the_path_to_a_folder_with_codex_is_refused(self) -> None:
        """A link at /media/.agents to a folder that already holds codex/ is refused, not only a link at codex."""
        elsewhere = self.root / "elsewhere"
        (elsewhere / "codex").mkdir(parents=True)
        (self.media / ".agents").symlink_to(elsewhere, target_is_directory=True)
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        self.assertEqual(server.codex_workdir(), str(self.config))
        printed.assert_called_once()

    def test_without_media_the_app_works_from_config_and_logs_one_line(self) -> None:
        """Without the media folder the start makes nothing (a folder in the container would be lost at update)."""
        self.media.rmdir()
        with patch("builtins.print") as printed:
            server.ensure_codex_workdir()
        self.assertFalse(self.media.exists())
        self.assertEqual(server.codex_workdir(), str(self.config))
        printed.assert_called_once()
        self.assertIn("is missing or is not a plain folder", printed.call_args.args[0])

    def test_the_folder_is_inside_a_writable_root(self) -> None:
        """Writing in the working folder needs no approval: it is under one of the task's writable roots."""
        self.assertEqual(SHIPPED_WORKDIR, Path("/media/.agents/codex"))
        self.assertTrue(any(SHIPPED_WORKDIR.is_relative_to(root) for root in server.TASK_WRITABLE_ROOTS))

    def test_media_and_the_working_folders_parent_are_writable_roots(self) -> None:
        """The owner's ruling of 2026-11-22: /media is writable, as it is for the Claude add-on.

        Codex's sandbox keeps a folder named .agents read-only when it sits directly in a root, so the working
        folder's parent is a root of its own, built from the constant. This checks the list the turn gets; the
        sandbox's own answer for a write in /media/.agents is a check in SANDBOX_TESTING.md.
        """
        self.assertIn("/media", server.TASK_WRITABLE_ROOTS)
        self.assertIn(str(SHIPPED_WORKDIR.parent), server.TASK_WRITABLE_ROOTS)
        self.assertEqual(str(SHIPPED_WORKDIR.parent), "/media/.agents")
        self.assertFalse(any(Path("/data/github/token").is_relative_to(root) for root in server.TASK_WRITABLE_ROOTS))

    def test_the_app_maps_media_read_write(self) -> None:
        """Without the map, the working folder would be in the container and lost at each update."""
        config = server.yaml.safe_load(Path(server.__file__).with_name("config.yaml").read_text(encoding="utf-8"))
        maps = [entry for entry in config["map"] if entry.get("type") == "media"]
        self.assertEqual(maps, [{"type": "media", "read_only": False}])

    def test_the_page_rules_name_the_folder_codex_starts_in(self) -> None:
        """The rules say where Codex works and where Home Assistant's configuration is (CONFIG_ROOT).

        They name the folder itself, not the fallback, so the rules text stays the same from turn to turn.
        """
        rules = server.build_page_instructions()
        self.assertIn(f"Working folder: {self.workdir} ", rules)
        self.assertIn(f"Home Assistant configuration: {server.CONFIG_ROOT}\n", rules)
        self.assertNotIn("@@WORKDIR@@", rules)

    def test_a_secret_named_relative_to_the_working_folder_is_still_a_secret(self) -> None:
        """A diff of secrets.yaml is blanked whether Codex names it from CONFIG_ROOT or from its working folder."""
        self.workdir.mkdir(parents=True)
        config = self.config.as_posix()
        for path in (f"{config}/secrets.yaml", "secrets.yaml", "../../../config/secrets.yaml",
                     "../codex/../../../config/.storage/auth"):
            with self.subTest(path=path):
                self.assertTrue(server.secret_config_path(path))
        for path in (f"{self.workdir}/notes.md", "notes.md", f"{config}/automations.yaml"):
            with self.subTest(path=path):
                self.assertFalse(server.secret_config_path(path))


class ChosenFolderTests(unittest.TestCase):
    """The working_folder option: where Codex starts, what the owner is told, and what a turn may write."""

    def setUp(self) -> None:
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(server.working_folder_choice))

    def start(self, name: str, option: str | None, prepare=None):
        """Run the start with this option on a new set of mapped folders; return the root, the log and the notices."""
        root = self.base / name
        for folder in ("homeassistant", "share", "media", "addon_config", "elsewhere"):
            (root / folder).mkdir(parents=True)
        for constant, value in (("CONFIG_ROOT", root / "homeassistant"), ("SHARE_ROOT", root / "share"),
                                ("MEDIA_ROOT", root / "media"), ("ADDON_CONFIG_ROOT", root / "addon_config"),
                                ("CODEX_WORKDIR", root / "media" / ".agents" / "codex")):
            self.enterContext(patch.object(server, constant, value))
        if prepare:
            prepare(root)
        options = {} if option is None else {"working_folder": option.replace("ROOT", str(root))}
        with (patch.object(server, "read_options", return_value=options), patch("builtins.print") as printed,
              patch.object(server, "create_persistent_notification") as notify):
            server.ensure_codex_workdir()
        return root, printed, notify

    def turn(self) -> tuple[str, list[str]]:
        """Return the folder and the writable roots that the next turn of a saved chat gets."""
        with patch.object(server.memory_home, "root", return_value=[]):
            session = server.create_approval_session(
                "task", type("Process", (), {"stdin": None})(), "Prompt", self.base / "none" / "final", "thread", {},
                {**server.DEFAULT_OPTIONS, "codex_sandbox": "workspace-write"})
        return session.thread_params["cwd"], session.turn_params["sandboxPolicy"]["writableRoots"]

    def test_each_option_gives_its_folder(self) -> None:
        """A good folder is made and used; a bad one gives the default, one log line and one notice."""
        def link(root: Path) -> None:
            (root / "share" / "link").symlink_to(root / "elsewhere", target_is_directory=True)

        default = "media/.agents/codex"
        cases = (
            # name, option, what is there before, the folder in use, whether the owner is told
            ("missing", None, None, default, False),
            ("empty", "", None, default, False),
            ("there", "ROOT/share/project", lambda root: (root / "share" / "project").mkdir(), "share/project", False),
            ("not there", "ROOT/share/a/project", None, "share/a/project", False),
            ("below .agents", "ROOT/share/a/.agents/b", None, "share/a/.agents/b", False),
            ("the default itself", f"ROOT/{default}", None, default, False),
            ("configuration", "ROOT/homeassistant", None, "homeassistant", False),
            ("app folder", "ROOT/addon_config/x", None, "addon_config/x", False),
            ("another root", "/etc", None, default, True),
            ("a root's name with more behind it", "ROOT/shared/x", None, default, True),
            ("not a full path", "share/x", None, default, True),
            ("two dots", "ROOT/share/../etc", None, default, True),
            ("a link", "ROOT/share/link/project", link, default, True),
            ("a link at the end", "ROOT/share/link", link, default, True),
            ("a file", "ROOT/share/file/x", lambda root: (root / "share" / "file").write_text("x"), default, True),
            ("no mapped folder", "ROOT/share/x", lambda root: (root / "share").rmdir(), default, True),
        )
        for name, option, prepare, expected, told in cases:
            with self.subTest(name):
                root, printed, notify = self.start(name, option, prepare)
                folder = str(root / expected)
                cwd, roots = self.turn()
                self.assertEqual((server.codex_workdir(), cwd), (folder, folder))
                self.assertTrue(Path(folder).is_dir())
                self.assertEqual((printed.call_count, notify.call_count), (int(told), int(told)))
                self.assertEqual(roots, [*server.TASK_WRITABLE_ROOTS, *([] if expected == default else [folder])])
                self.assertEqual(list((root / "elsewhere").iterdir()), [], "nothing is made behind a link")
                self.assertTrue(server.CODEX_WORKDIR.is_dir(), "the default folder keeps the pictures")
                for text in (server.build_page_instructions(), server.remote_control_instructions({})):
                    self.assertIn(folder, text)
                    self.assertNotIn("@@WORKDIR@@", text)

    def test_a_folder_deleted_while_the_app_runs(self) -> None:
        """The next turn starts in the default, with no missing root, and the live process starts again for it."""
        root, _printed, _notify = self.start("deleted", "ROOT/share/project")
        with patch.object(server, "codex_env", return_value={}), \
                patch.object(server, "build_app_server_args", return_value=[]):
            before = server.live_fingerprint_rows()
            (root / "share" / "project").rmdir()
            self.assertNotEqual(server.live_fingerprint_rows(), before)
        self.assertEqual(self.turn(), (str(server.CODEX_WORKDIR), list(server.TASK_WRITABLE_ROOTS)))


class RemoteControlWorkdirTests(unittest.TestCase):
    """The relay's Codex starts in the working folder and may write what the chat page's Codex may write."""

    def test_the_app_gives_the_relay_the_working_folder(self) -> None:
        """The one line in server.py that makes remote control start in the working folder, not the CONFIG_ROOT default."""
        self.assertIs(server.remote_control_supervisor.workdir_factory, server.codex_workdir)

    def test_the_relay_gets_the_pages_writable_folders(self) -> None:
        """A relay thread names no writable folders, so the process's config must; else /homeassistant asks each time."""
        with patch.object(server, "read_options", return_value={}):
            args = server.relay_tool_args()
        values = [args[i + 1] for i, flag in enumerate(args[:-1]) if flag == "--config"]
        roots = [v.split("=", 1)[1] for v in values if v.startswith("sandbox_workspace_write.writable_roots=")]
        self.assertEqual(len(roots), 1)
        self.assertEqual(json.loads(roots[0]), list(server.TASK_WRITABLE_ROOTS))
        self.assertLessEqual({"/homeassistant", "/share"}, set(json.loads(roots[0])))


if __name__ == "__main__":
    unittest.main()
