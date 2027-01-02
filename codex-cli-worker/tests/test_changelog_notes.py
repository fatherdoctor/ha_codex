"""scripts/changelog_notes.py: the notes in changelog.d/ are checked, and joined into one changelog entry."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("changelog_notes", ROOT / "scripts" / "changelog_notes.py")
notes = importlib.util.module_from_spec(SPEC)
sys.modules["changelog_notes"] = notes
SPEC.loader.exec_module(notes)

NEW_ENTRY = "# Changelog\n\n## 0.6.0 (unreleased)\n\n- **Present.**\n  An item that is there already.\n"
OLD_ENTRY = "\n## 0.5.1 - 2026-01-02\n\n- **Older.** Odd  spacing \n\n\n- Last."
NOTE_9 = "**Nine has `a.b` in a\nwrapped sentence.** The **plain** text.\n\nA second paragraph.\n"
NOTE_101 = "**One hundred and one: caf\u00e9.** More.\n"
JOINED = (
    NEW_ENTRY
    + "\n- **Nine has `a.b` in a wrapped sentence.**\n"
    + "\n- **One hundred and one: caf\u00e9.**\n"
    + f"\n{notes.EARLIER_LINE}\n"
)


class ChangelogNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "changelog.d"
        self.changelog = self.root / "codex-cli-worker" / "CHANGELOG.md"
        self.folder.mkdir()
        self.changelog.parent.mkdir()
        self.changelog.write_bytes((NEW_ENTRY + OLD_ENTRY).encode())
        self.write("README.md", "# The rule\n")

    def write(self, name: str, text: str | bytes) -> None:
        (self.folder / name).write_bytes(text if isinstance(text, bytes) else text.encode())

    def write_two_notes(self) -> None:
        self.write("101.md", NOTE_101)
        self.write("9.md", NOTE_9)

    def run_script(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = notes.main(["--root", str(self.root), *args])
            except SystemExit as stop:
                code = stop.code
        return code, output.getvalue()

    def files(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_join_writes_the_bold_sentences_and_can_be_repeated(self) -> None:
        # The second round is a run after a stop: the changelog was written and no note was deleted.
        for state in ("first run", "run again after a stop"):
            with self.subTest(state):
                self.write_two_notes()
                self.assertEqual(self.run_script("join", "0.6.0")[0], 0)
                self.assertEqual(self.changelog.read_bytes().decode(), JOINED)
                self.assertEqual(set(self.files()), {"changelog.d/README.md", "codex-cli-worker/CHANGELOG.md"})

    def test_a_sentence_that_begins_a_longer_item_is_still_written(self) -> None:
        self.write("9.md", "**Present.** Another text.\n")
        self.assertEqual(self.run_script("join", "0.6.0")[0], 0)
        self.assertEqual(self.changelog.read_bytes().decode(),
                         NEW_ENTRY + f"\n- **Present.**\n\n{notes.EARLIER_LINE}\n")

    def test_the_next_version_replaces_the_old_one(self) -> None:
        link = f"\n{notes.EARLIER_LINE}\n"
        for what, old in (
            ("the version before", "\n## 0.5.1 - 2026-01-02\n\n- Older.\n" + link),
            ("its betas", "\n## 0.6.0-beta.2\n\n- Beta two.\n\n## 0.6.0-beta.1\n\n- Beta one.\n" + link),
            ("nothing, the file is right already", link),
        ):
            for note in (None, NOTE_101):
                with self.subTest(what, note=note):
                    self.changelog.write_bytes((NEW_ENTRY + old).encode())
                    if note:
                        self.write("101.md", note)
                    self.assertEqual(self.run_script("join", "0.6.0")[0], 0)
                    added = "\n- **One hundred and one: caf\u00e9.**\n" if note else ""
                    self.assertEqual(self.changelog.read_bytes().decode(), NEW_ENTRY + added + link)

    def test_join_that_changes_nothing(self) -> None:
        newer_above = ("# Changelog\n\n## 0.7.0\n\n- Newer.\n" + NEW_ENTRY.removeprefix("# Changelog\n")).encode()
        cases = (
            # what, version, notes present, one bad note, changelog, exit code
            ("no such version", "0.7.0", True, False, None, 1),
            ("a released version", "0.5.1", True, False, None, 1),
            ("one bad note", "0.6.0", True, True, None, 1),
            ("no notes", "0.6.0", False, False, JOINED.encode(), 0),
            ("another entry stands above", "0.6.0", True, False, newer_above, 1),
            ("a changelog that is not UTF-8", "0.6.0", True, False, b"\xff", 2),
        )
        for what, version, present, bad, changelog, expected in cases:
            with self.subTest(what):
                for path in self.folder.glob("[0-9]*.md"):
                    path.unlink()
                if present:
                    self.write_two_notes()
                if bad:
                    self.write("50.md", "")
                if changelog is not None:
                    self.changelog.write_bytes(changelog)
                before = self.files()
                code, output = self.run_script("join", version)
                self.assertEqual(code, expected)
                self.assertEqual(self.files(), before)
                if not present:
                    self.assertIn("nothing to join", output)

    def test_check_names_each_bad_note(self) -> None:
        self.write_two_notes()
        bold = "**Bold.** "
        self.write("9-more.md", bold + "x" * (1200 - len(bold)) + "\n")
        self.assertEqual(self.run_script("check")[0], 0)

        target = self.root / "outside.md"
        target.write_text("**Good text.**\n", encoding="utf-8")
        (self.folder / "1.md").symlink_to(target)
        bad = {
            "notes.md": "**Good text.**\n",
            "3.md": " \n",
            "4.md": "**Bold.**\n# Heading\n",
            "5.md": b"\xff\xfe",
            "6.md": bold + "x" * (1201 - len(bold)),
            "10.md": "Plain text.\n",
            "11.md": "Plain text. **Then bold.**\n",
            "12.md": "**A name** starts a plain sentence. **Then bold.**\n",
            "13.md": "**Never closed.\n",
            "14.md": "**Closed in\n\nanother paragraph.**\n",
        }
        for name, text in bad.items():
            self.write(name, text)
        code, output = self.run_script("check")
        self.assertEqual(code, 1)
        lines = output.splitlines()
        self.assertEqual(len(lines), len(bad) + 1, output)
        for name in ("1.md", *bad):
            with self.subTest(name):
                self.assertEqual(sum(f"'{name}'" in line for line in lines), 1, output)

    def test_released_and_the_list_mark(self) -> None:
        done, open_ = "## 0.6.0 - 2026-01-03", "## 0.6.0 (unreleased)"
        cases = (
            # command, heading, note (None: no note left), exit code
            (("released", "0.6.0"), done, NOTE_9, 1),
            (("released", "0.6.0"), "## 0.6.0", NOTE_9, 1),
            (("released", "0.6.0"), open_, NOTE_9, 0),
            (("released", "0.6.0"), done, None, 0),
            (("check",), open_, "- text\n", 1),
            (("check",), open_, "* text\n", 1),
            (("check",), open_, "+ text\n", 1),
            (("check",), open_, "1. text\n", 1),
            (("check",), open_, "**Bold.** text\n- text\n", 0),
        )
        for command, heading, note, expected in cases:
            with self.subTest(command=command, heading=heading, note=note):
                self.changelog.write_bytes(f"# Changelog\n\n{heading}\n\n- Item.\n".encode())
                (self.folder / "9.md").unlink(missing_ok=True)
                if note is not None:
                    self.write("9.md", note)
                before = self.files()
                code, output = self.run_script(*command)
                self.assertEqual(code, expected, output)
                self.assertEqual(self.files(), before)
                if expected:
                    self.assertEqual(len(output.splitlines()), 1, output)
                    self.assertIn("'9.md'", output)

    def test_usage_error(self) -> None:
        for args in ((), ("join",), ("other",)):
            with self.subTest(args):
                self.assertEqual(self.run_script(*args)[0], 2)


class RepositoryNotesTests(unittest.TestCase):
    def test_repository_notes_pass_check(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = notes.main(["--root", str(ROOT), "check"])
        self.assertEqual(code, 0, output.getvalue() + errors.getvalue())


class RepositoryChangelogTests(unittest.TestCase):
    def test_the_changelog_is_one_short_version_and_the_link(self) -> None:
        """Home Assistant shows this file whole in its update window."""
        lines = (ROOT / notes.CHANGELOG).read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(line.startswith("## ") for line in lines), 1, "only the version that is being released")
        self.assertLessEqual(len(lines), 60)
        self.assertEqual(lines[-1], notes.EARLIER_LINE)


class RepositoryUpdateBlockTests(unittest.TestCase):
    """The block "Updating from 0.7 to 0.8" names each change a user sees when coming from 0.7."""

    # One table: each change a user can see, and the bold sentence a bullet of the block must hold for it.
    CASES = (
        # the change, the bold sentence the block must hold
        ("the answer shows while Codex writes it", "**New: the answer shows while Codex writes it.**"),
        ("Helpers with a Stop of their own", "**New: Helpers with a Stop of their own.**"),
        ("Edit under a sent message", "**New: Edit under a message you sent.**"),
        ("a draft stays when the browser closes", "**New: a draft stays when you close the browser.**"),
        ("dropped files and phone messages in the page",
         "**New: drop files on the message box, and see your phone's messages.**"),
        ("an app backup leaves out files attached to chats",
         "**A restore does not bring back GitHub, SSH or the files attached to chats.**"),
    )

    def test_the_update_block_names_each_change(self) -> None:
        text = (ROOT / notes.CHANGELOG).read_text(encoding="utf-8")
        heading = "### Updating from 0.7 to 0.8"
        self.assertIn(heading, text)
        block = text.split(heading, 1)[1].split("\n## ", 1)[0]
        bullets = [line for line in block.splitlines() if line.startswith("- ")]
        for change, sentence in self.CASES:
            with self.subTest(change):
                # The bold sentence stands on a bullet of its own, and the script's own reader lifts it from the
                # bullet the way join lifts it from a note, so a bullet that loses it or breaks the rule is red.
                line = next((line for line in bullets if sentence in line), None)
                self.assertIsNotNone(line, f"the block has no bullet with {sentence!r}")
                self.assertEqual(notes.bold_sentence([line.removeprefix("- ")]), sentence)


if __name__ == "__main__":
    unittest.main()
