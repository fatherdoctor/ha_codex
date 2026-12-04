"""scripts/changelog_d.py: one changelog file per change, checked on each pull request and joined at release."""

from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("changelog_d", ROOT / "scripts" / "changelog_d.py")
cld = importlib.util.module_from_spec(SPEC)
sys.modules["changelog_d"] = cld  # the dataclass in the module looks itself up here
SPEC.loader.exec_module(cld)

CHANGELOG = """# Changelog

## 0.6.0 (unreleased)

- **Copy a code block.** Each code block has a **Copy** button.

## 0.5.1

- An older note.
"""


def run(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class RepoCase(unittest.TestCase):
    """A small repository: main with the app, the integration and the changelog, and a branch the test changes."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        run(self.repo, "init", "-q", "-b", "main")
        run(self.repo, "config", "user.email", "test@example.com")
        run(self.repo, "config", "user.name", "Test")
        run(self.repo, "config", "commit.gpgsign", "false")
        self.write("codex-cli-worker/server.py", "print('old')\n")
        self.write("custom_components/codex_cli/sensor.py", "VALUE = 1\n")
        self.write(cld.CHANGELOG, CHANGELOG)
        self.write("changelog.d/README.md", "# Notes\n")
        self.commit("start")
        run(self.repo, "checkout", "-q", "-b", "feature")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, path: str, text: str) -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> None:
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "-q", "--allow-empty", "-m", message)


class CheckTests(RepoCase):
    def check(self, title: str = "Add a feature", labels: tuple[str, ...] = ()) -> str:
        return cld.check("main", "feature", title, list(labels), self.repo)

    def test_code_with_a_changelog_file_passes(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.write("changelog.d/new-button.md", "- **A new button.**\n")
        self.commit("feature")
        self.assertEqual(self.check(), "ok: adds changelog.d/new-button.md")

    def test_code_without_a_changelog_file_is_refused(self) -> None:
        for path in ("codex-cli-worker/server.py", "custom_components/codex_cli/sensor.py",
                     "codex-cli-worker/web/assets/chat.js", "codex-cli-worker/config.yaml"):
            with self.subTest(path=path):
                self.write(path, "changed = True\n")
                self.commit("feature")
                with self.assertRaisesRegex(cld.ChangelogRuleError, "adds no file under changelog.d/"):
                    self.check()

    def test_a_change_without_code_passes(self) -> None:
        self.write("codex-cli-worker/tests/test_new.py", "pass\n")
        self.write("codex-cli-worker/DOCS.md", "# Docs\n")
        self.write("docs/app-reference.md", "text\n")
        self.write("scripts/README.md", "# Scripts\n")
        self.commit("tests and docs")
        self.assertEqual(self.check(), "ok: no app, integration or release script code changed")

    def test_a_release_script_needs_a_changelog_file_or_the_label(self) -> None:
        self.write("scripts/fork_release.py", "changed = True\n")
        self.commit("script")
        with self.assertRaisesRegex(cld.ChangelogRuleError, "changes scripts/fork_release.py"):
            self.check()
        self.assertEqual(self.check(labels=("no changelog",)), "ok: labeled 'no changelog'")
        self.write("changelog.d/release-notes.md", "- **Release notes.**\n")
        self.commit("note")
        self.assertEqual(self.check(), "ok: adds changelog.d/release-notes.md")

    def test_the_readme_and_other_file_types_are_not_changelog_files(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.write("changelog.d/README.md", "# Notes, edited\n")
        self.write("changelog.d/note.txt", "- not Markdown\n")
        self.write("changelog.d/sub/note.md", "- in a subfolder\n")
        self.commit("feature")
        with self.assertRaises(cld.ChangelogRuleError):
            self.check()

    def test_editing_a_changelog_file_already_on_main_does_not_count(self) -> None:
        run(self.repo, "checkout", "-q", "main")
        self.write("changelog.d/old.md", "- An old note.\n")
        self.commit("old note")
        run(self.repo, "checkout", "-q", "-B", "feature", "main")
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.write("changelog.d/old.md", "- An old note, reworded.\n")
        self.commit("feature")
        with self.assertRaises(cld.ChangelogRuleError):
            self.check()

    def test_an_empty_changelog_file_is_refused(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.write("changelog.d/empty.md", "  \n\n")
        self.commit("feature")
        with self.assertRaisesRegex(cld.ChangelogRuleError, "changelog.d/empty.md is empty"):
            self.check()

    def test_the_no_changelog_label_passes(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.commit("refactor")
        self.assertEqual(self.check(labels=("refactor", " No Changelog")), "ok: labeled 'no changelog'")
        with self.assertRaises(cld.ChangelogRuleError):
            self.check(labels=("no-changelog", "changelog"))

    def test_the_release_pull_request_passes(self) -> None:
        self.write("codex-cli-worker/config.yaml", 'version: "0.6.0"\n')
        self.commit("release")
        self.assertIn("release pull request", self.check(title="Release 0.6.0"))
        with self.assertRaises(cld.ChangelogRuleError):
            self.check(title="Prepare Release 0.6.0")

    def edit_code_and_changelog(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.write(cld.CHANGELOG, CHANGELOG.replace("**Copy** button.", "**Copy** button.\n- Another."))
        self.commit("feature")

    def test_a_direct_changelog_edit_is_refused_on_a_branch_that_starts_after_the_notes_folder(self) -> None:
        self.edit_code_and_changelog()
        with self.assertRaisesRegex(cld.ChangelogRuleError, "An edit to codex-cli-worker/CHANGELOG.md does not count"):
            self.check()

    def start_before_the_notes_folder(self) -> None:
        """main gets changelog.d/ only after the feature branch starts, as for pull requests opened earlier."""
        run(self.repo, "checkout", "-q", "main")
        run(self.repo, "rm", "-q", "changelog.d/README.md")
        self.commit("before the notes folder")
        run(self.repo, "checkout", "-q", "-B", "feature", "main")
        run(self.repo, "checkout", "-q", "main")
        self.write("changelog.d/README.md", "# Notes\n")
        self.commit("the notes folder")
        run(self.repo, "checkout", "-q", "feature")

    def test_a_direct_changelog_edit_is_refused_on_a_branch_from_before_the_notes_folder(self) -> None:
        """A branch started before changelog.d/ and opened later gets the answer it gets after a rebase."""
        self.start_before_the_notes_folder()
        self.edit_code_and_changelog()
        with self.assertRaisesRegex(cld.ChangelogRuleError, "An edit to codex-cli-worker/CHANGELOG.md does not count"):
            self.check()
        self.assertEqual(self.check(labels=("no changelog",)), "ok: labeled 'no changelog'")
        run(self.repo, "rebase", "-q", "main")
        with self.assertRaisesRegex(cld.ChangelogRuleError, "An edit to codex-cli-worker/CHANGELOG.md does not count"):
            self.check()
        self.assertEqual(self.check(labels=("no changelog",)), "ok: labeled 'no changelog'")

    def test_the_pull_request_that_adds_the_notes_folder_needs_a_file_or_the_label(self) -> None:
        self.start_before_the_notes_folder()
        self.write("changelog.d/README.md", "# Notes\n")
        self.write("scripts/changelog_d.py", "pass\n")
        self.write("ci/changelog_d.yml", "name: Changelog file\n")
        self.commit("changelog notes")
        with self.assertRaisesRegex(cld.ChangelogRuleError, "changes scripts/changelog_d.py"):
            self.check()
        self.assertEqual(self.check(labels=("no changelog",)), "ok: labeled 'no changelog'")

    def test_main_returns_1_on_a_refusal_and_2_without_a_merge_base(self) -> None:
        self.write("codex-cli-worker/server.py", "print('new')\n")
        self.commit("feature")
        err = io.StringIO()
        with redirect_stderr(err):
            code = cld.main(["check", "--base", "main", "--head", "feature", "--title", "x"], self.repo)
        self.assertEqual(code, 1)
        self.assertIn("refused:", err.getvalue())
        with redirect_stderr(io.StringIO()):
            code = cld.main(["check", "--base", "nothing", "--head", "feature", "--title", "x"], self.repo)
        self.assertEqual(code, 2)


class JoinTests(RepoCase):
    def test_notes_join_in_name_order_at_the_end_of_the_unreleased_entry(self) -> None:
        self.write("changelog.d/b-second.md", "- Second.\n")
        self.write("changelog.d/a-first.md", "\n- First.\n  More of the first.\n\n")
        out = cld.join("0.6.0", self.repo)
        self.assertEqual(out, "joined 2 files into codex-cli-worker/CHANGELOG.md under 0.6.0 (unreleased)")
        self.assertEqual((self.repo / cld.CHANGELOG).read_text(encoding="utf-8"), """# Changelog

## 0.6.0 (unreleased)

- **Copy a code block.** Each code block has a **Copy** button.

- First.
  More of the first.

- Second.

## 0.5.1

- An older note.
""")
        self.assertEqual(sorted(p.name for p in (self.repo / "changelog.d").iterdir()), ["README.md"])

    def test_a_missing_heading_is_made_under_the_title(self) -> None:
        self.write("changelog.d/note.md", "- New.\n")
        cld.join("0.6.1", self.repo)
        text = (self.repo / cld.CHANGELOG).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Changelog\n\n## 0.6.1 (unreleased)\n\n- New.\n\n## 0.6.0 (unreleased)\n"))

    def test_the_last_entry_of_the_file_gets_the_notes_too(self) -> None:
        self.write(cld.CHANGELOG, "# Changelog\n\n## 0.6.0 (unreleased)\n")
        self.write("changelog.d/note.md", "- New.")
        cld.join("0.6.0", self.repo)
        self.assertEqual((self.repo / cld.CHANGELOG).read_text(encoding="utf-8"),
                         "# Changelog\n\n## 0.6.0 (unreleased)\n\n- New.\n")

    def test_dry_run_changes_nothing(self) -> None:
        self.write("changelog.d/note.md", "- New.\n")
        out = cld.join("0.6.0", self.repo, dry_run=True)
        self.assertIn("- New.", out)
        self.assertEqual((self.repo / cld.CHANGELOG).read_text(encoding="utf-8"), CHANGELOG)
        self.assertTrue((self.repo / "changelog.d/note.md").exists())

    def test_nothing_to_join(self) -> None:
        self.assertIn("nothing to join", cld.join("0.6.0", self.repo))
        self.assertEqual((self.repo / cld.CHANGELOG).read_text(encoding="utf-8"), CHANGELOG)

    def test_an_empty_file_stops_the_join_before_any_change(self) -> None:
        self.write("changelog.d/a.md", "- Fine.\n")
        self.write("changelog.d/b.md", "\n")
        with self.assertRaisesRegex(cld.ChangelogRuleError, "b.md"):
            cld.join("0.6.0", self.repo)
        self.assertEqual((self.repo / cld.CHANGELOG).read_text(encoding="utf-8"), CHANGELOG)
        self.assertTrue((self.repo / "changelog.d/a.md").exists())

    def test_a_changelog_without_its_title_is_an_error(self) -> None:
        self.write(cld.CHANGELOG, "Notes\n")
        self.write("changelog.d/note.md", "- New.\n")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(cld.main(["join", "0.6.0"], self.repo), 2)
        self.assertTrue((self.repo / "changelog.d/note.md").exists())


if __name__ == "__main__":
    unittest.main()
