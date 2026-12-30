"""Codex's memory folder is made at start, takes the notes from the old places with no loss, and is a writable root."""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import memory_home  # noqa: E402
from test_server import server  # noqa: E402

INDEX = "MEMORY.md"
KEPT = memory_home.MOVED_NAME


class MemoryHomeTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def layout(self, name, config=None, media=None):
        """Make a configuration folder and a working folder with the given notes; return both and the memory folder."""
        folders = []
        for part, notes in (("config", config), ("media", media)):
            folder = self.base / name / part
            folder.mkdir(parents=True)
            for note, text in (notes or {}).items():
                path = folder / "memory" / note
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            folders.append(folder)
        return *folders, memory_home.home(folders[0])

    def start(self, config, media):
        """Run both steps of a start; return the moves and the log."""
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            moves = memory_home.move_old(config, media) if memory_home.prepare(config) else []
        return moves, log.getvalue()

    def notes(self, folder):
        return {path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
                for path in folder.rglob("*") if path.is_file() and path.name != ".gitignore"}

    def test_what_a_start_leaves(self):
        index, other = {INDEX: "one", "rooms/hall.md": "hall"}, {INDEX: "two", "pets.md": "cat"}
        both = {INDEX: "one", "rooms/hall.md": "hall", "MEMORY.from-media.md": "two", "pets.md": "cat"}
        for name, config_notes, media_notes, expected, config_link in (
            ("nothing", None, None, {}, False),
            ("config only", index, None, index, True),
            ("media only", None, other, other, False),
            ("both", index, other, both, True),
            ("the same note in both", index, {INDEX: "one"}, index, True),
            ("media without an index", None, {"pets.md": "cat"}, {"pets.md": "cat"}, False),
        ):
            with self.subTest(name):
                config, media, home = self.layout(name, config_notes, media_notes)
                moves, _log = self.start(config, media)
                self.assertEqual(self.notes(home), expected)
                self.assertEqual(home.stat().st_mode & 0o777, 0o700)
                self.assertEqual((config / "memory").is_symlink(), config_link)
                self.assertTrue((media / "memory").is_symlink())
                for folder, notes in ((config, config_notes), (media, media_notes)):
                    if (folder / "memory").is_symlink():
                        self.assertEqual((folder / "memory").resolve(), home)
                    if notes:
                        self.assertEqual(self.notes(folder / KEPT), notes)
                self.assertEqual(len(moves), bool(config_notes) + bool(media_notes))
                # A later start finds nothing to do.
                self.assertEqual(self.start(config, media), ([], ""))
                self.assertEqual(self.notes(home), expected)

    def test_a_folder_of_the_owner_with_the_same_name_is_left_alone(self):
        config, media, home = self.layout("own", {"photo.txt": "mine"})
        self.assertEqual(self.start(config, media)[0], [])
        self.assertEqual(self.notes(config / "memory"), {"photo.txt": "mine"})
        self.assertEqual(self.notes(home), {})

    def test_a_link_among_the_notes_is_not_copied(self):
        config, media, home = self.layout("link", {INDEX: "one"})
        (config / "secrets.yaml").write_text("invented", encoding="utf-8")
        (config / "memory" / "x.md").symlink_to(config / "secrets.yaml")
        self.assertIn("is not copied", self.start(config, media)[1])
        self.assertEqual(self.notes(home), {INDEX: "one"})

    def test_git_stages_no_note(self):
        """An ignore line of the owner names neither the kept folder nor, when it is anchored, the new one."""
        config, media, home = self.layout("git", {INDEX: "one"})
        (config / ".gitignore").write_text("/memory/\n", encoding="utf-8")
        self.start(config, media)
        (home / "later.md").write_text("two", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(config)], check=True)
        subprocess.run(["git", "add", "-A"], cwd=config, check=True)
        staged = subprocess.run(["git", "ls-files"], cwd=config, check=True, capture_output=True, text=True).stdout
        self.assertEqual(sorted(staged.splitlines()), [".gitignore", "memory"])  # "memory" is only the link
        # An ignore file that the owner keeps among the notes stays as it is, in both places.
        config, media, home = self.layout("own ignore file", {INDEX: "one", ".gitignore": "drafts/\n"})
        self.start(config, media)
        for folder in (config / KEPT, home):
            self.assertEqual((folder / ".gitignore").read_text(encoding="utf-8"), "drafts/\n")

    def test_a_start_that_stopped_is_completed_by_the_next_one(self):
        old = {"a.md": "a", INDEX: "one", "z.md": "z"}
        real_copy, real_link = memory_home.write_copy, Path.symlink_to

        def stop_after_the_first(source, copy):
            if source.name == "a.md":
                raise KeyboardInterrupt
            real_copy(source, copy)

        def stop_before_the_link(path, *args, **kwargs):
            if path.name == "memory":
                raise KeyboardInterrupt
            real_link(path, *args, **kwargs)

        for name, target, attribute, stop in (("in the copies", memory_home, "write_copy", stop_after_the_first),
                                              ("before the link", Path, "symlink_to", stop_before_the_link)):
            with self.subTest(name):
                config, media, home = self.layout(name, old)
                with patch.object(target, attribute, stop), self.assertRaises(KeyboardInterrupt):
                    self.start(config, media)
                self.start(config, media)
                self.assertEqual(self.notes(home), old)
                self.assertEqual(self.notes(config / KEPT), old)
                self.assertEqual((config / "memory").resolve(), home)

    def test_a_wrong_copy_or_a_full_disk_leaves_the_old_folder(self):
        def wrong(source, copy):
            copy.write_text("wrong", encoding="utf-8")

        def full(source, copy):
            raise OSError("No space left on device")

        for name, write in (("wrong", wrong), ("full", full)):
            with self.subTest(name):
                config, media, _home = self.layout(name, {INDEX: "one"})
                with patch.object(memory_home, "write_copy", write):
                    moves, log = self.start(config, media)
                self.assertEqual(moves, [])
                self.assertIn("the next start tries again", log)
                self.assertFalse((config / "memory").is_symlink())
                self.assertEqual(self.notes(config / "memory"), {INDEX: "one"})

    def test_a_link_or_a_file_in_place_of_the_folder_gives_no_root(self):
        for name, part in (("the parent", ".codex"), ("the folder", ".codex/memory")):
            with self.subTest(name):
                config, media, _home = self.layout(name, {INDEX: "one"})
                elsewhere = self.base / name / "elsewhere"
                elsewhere.mkdir()
                (config / part).parent.mkdir(exist_ok=True)
                (config / part).symlink_to(elsewhere)
                self.assertIn("is not used", self.start(config, media)[1])
                self.assertEqual(list(elsewhere.iterdir()), [])
                self.assertEqual(memory_home.root(config), [])
                self.assertEqual(self.notes(config / "memory"), {INDEX: "one"})

    def test_the_root_follows_the_folder_and_is_the_last_one(self):
        config, media, home = self.layout("root")
        self.start(config, media)

        def relay_roots():
            return json.loads(server.relay_writable_roots_args()[1].split("=", 1)[1])

        with patch.object(server.paths, "config_root", config):
            self.assertEqual(relay_roots(), [*server.TASK_WRITABLE_ROOTS, str(home)])
            # A folder that is gone comes back, for a turn and at a look at remote control's process.
            for look in (relay_roots, server.remote_control_supervisor.keep_folders):
                shutil.rmtree(home.parent)
                look()
                self.assertTrue(home.is_dir())
            shutil.rmtree(home)
            home.symlink_to(media)
            self.assertEqual(relay_roots(), list(server.TASK_WRITABLE_ROOTS))

    def test_the_chosen_folder_comes_back_while_the_app_runs(self):
        """A look at remote control's process makes both folders again; nothing is made behind a link."""
        for name, gone, link, back in (
            ("the folder is gone", "a/project", False, True),
            ("the folder above it is gone too", "a", False, True),
            ("a link is in its path", "a", True, False),
        ):
            with self.subTest(name):
                config, share, home = self.layout(name)
                elsewhere = self.base / name / "elsewhere"
                elsewhere.mkdir()
                chosen = share / "a" / "project"
                with (patch.object(server.paths, "config_root", config), patch.object(server.paths, "share_root", share),
                      patch.dict(server.state.working_folder_choice, {"folder": chosen})):
                    server.make_chosen_folder(str(chosen))
                    shutil.rmtree(share / gone)
                    if link:
                        (share / gone).symlink_to(elsewhere, target_is_directory=True)
                    with contextlib.nullcontext() if back else self.assertRaises(ValueError):
                        server.remote_control_supervisor.keep_folders()
                    self.assertEqual(server.codex_workdir() == str(chosen), back)
                self.assertEqual(chosen.is_dir(), back)
                self.assertTrue(home.is_dir())
                self.assertEqual(list(elsewhere.iterdir()), [])

    def test_the_start_moves_the_notes_and_tells_the_owner(self):
        config, media, home = self.layout("start", {INDEX: "one"}, {INDEX: "two"})
        with (patch.object(server.paths, "config_root", config), patch.object(server.paths, "codex_workdir", media),
              patch.object(server, "create_persistent_notification") as notify,
              contextlib.redirect_stdout(io.StringIO())):
            server.ensure_codex_memory()
            server.ensure_codex_memory()
        notify.assert_called_once()
        message = notify.call_args.args[1]
        for part in (str(home), str(config / KEPT), str(media / KEPT), "MEMORY.from-media.md"):
            self.assertIn(part, message)

    def test_a_failure_does_not_stop_the_start(self):
        with (patch.object(memory_home, "prepare", side_effect=PermissionError("no")),
              contextlib.redirect_stdout(io.StringIO()) as log):
            server.ensure_codex_memory()
        self.assertIn("could not be prepared", log.getvalue())


if __name__ == "__main__":
    unittest.main()
