"""The owner's skills: a folder in the app's backup that Codex loads through a link, with the app's first skill in it."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

import app_paths  # noqa: E402

STARTER = WORKER / "starter_skills"
SKILL = "deep-research"


class OwnerSkills(unittest.TestCase):
    """The start step in a temporary tree shaped like the app's folders."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.use(Path(temporary.name))

    def use(self, root):
        self.root = root
        self.addon = root / "addon_config"
        self.folder = self.addon / "skills"
        self.home = root / "data" / "codex-home"
        self.link = self.home / "skills" / "owner"
        self.marker = root / "data" / "starter_skills_added"

    def start(self):
        """Do what the start of the app does; return its log lines."""
        with contextlib.redirect_stdout(io.StringIO()) as log:
            app_paths.link_owner_skills(self.home, self.folder)
            app_paths.add_starter_skills(STARTER, self.folder, self.marker)
        return log.getvalue().splitlines()

    def link_elsewhere(self):
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.root / "elsewhere")

    def test_the_link_is_made_and_corrected(self):
        cases = {"nothing": lambda: None, "run twice": self.start, "the link goes elsewhere": self.link_elsewhere}
        for number, (name, before) in enumerate(cases.items()):
            with self.subTest(name):
                self.use(self.root / str(number))
                before()
                self.assertEqual(self.start(), [])
                self.assertTrue(self.folder.is_dir())
                self.assertEqual(os.readlink(self.link), str(self.folder))
                self.assertTrue((self.link / SKILL / "SKILL.md").is_file())

    def test_what_is_already_in_codex_home_stays(self):
        kept = [self.link / "note.md", self.home / "skills" / "installed" / "SKILL.md",
                self.home / "skills" / ".system" / "SKILL.md"]
        for path in kept:
            path.parent.mkdir(parents=True)
            path.write_text("Kept\n", encoding="utf-8")
        self.assertEqual(len(self.start()), 1)
        self.assertFalse(self.link.is_symlink())
        for path in kept:
            self.assertEqual(path.read_text(encoding="utf-8"), "Kept\n")

    def test_a_folder_that_cannot_be_written_is_one_line_and_is_tried_again(self):
        self.addon.write_text("", encoding="utf-8")  # A file in its place: this fails for root too, unlike a mode.
        self.assertEqual(len(self.start()), 1)
        self.addon.unlink()
        self.assertEqual(self.start(), [])
        self.assertTrue((self.link / SKILL / "SKILL.md").is_file())

    def test_the_first_skill_is_added_one_time(self):
        text = self.folder / SKILL / "SKILL.md"
        shipped = (STARTER / SKILL / "SKILL.md").read_text(encoding="utf-8")

        def write():
            text.parent.mkdir(parents=True, exist_ok=True)
            text.write_text("The owner's text\n", encoding="utf-8")

        def delete():
            text.unlink()
            text.parent.rmdir()

        cases = (("the first start", False, lambda: None, shipped),
                 ("the second, changed", True, write, "The owner's text\n"),
                 ("the second, deleted", True, delete, None),
                 ("the first, the folder exists", False, write, "The owner's text\n"))
        base = self.root
        for number, (name, started, before, expected) in enumerate(cases):
            with self.subTest(name):
                self.use(base / str(number))
                text = self.folder / SKILL / "SKILL.md"
                if started:
                    self.start()
                before()
                self.assertEqual(self.start(), [])
                self.assertEqual(text.read_text(encoding="utf-8") if text.parent.exists() else None, expected)

    def test_each_shipped_skill_has_a_name_and_a_description(self):
        skills = list(STARTER.iterdir())
        self.assertIn(SKILL, [path.name for path in skills])
        for path in skills:
            with self.subTest(path.name):
                front = yaml.safe_load((path / "SKILL.md").read_text(encoding="utf-8").split("---\n")[1])
                self.assertEqual(front["name"], path.name)
                self.assertTrue(front["description"].strip())

    def test_the_image_has_the_skills_and_the_start_runs_the_step(self):
        self.assertIn("COPY starter_skills /usr/share/ha_codex/starter_skills\n",
                      (WORKER / "Dockerfile").read_text(encoding="utf-8"))
        run = (WORKER / "run.sh").read_text(encoding="utf-8")
        self.assertLess(run.index("python3 /app_paths.py ||"), run.index("python3 /server.py"))


if __name__ == "__main__":
    unittest.main()
