"""scripts/fork_release.py: a tag only after its checks, and a rollback that is the old code under a new number."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("fork_release", ROOT / "scripts" / "fork_release.py")
fr = importlib.util.module_from_spec(SPEC)
sys.modules["fork_release"] = fr
SPEC.loader.exec_module(fr)

CONFIG = 'name: Codex CLI Worker\nversion: "{v}"\nslug: codex_cli_worker\n'
MANIFEST = '{{\n  "domain": "codex_cli",\n  "name": "Codex",\n  "version": "{v}"\n}}\n'


def run(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class ForkReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.asked: list[str] = []
        run(self.repo, "init", "-q", "-b", "main")
        run(self.repo, "config", "user.email", "test@example.com")
        run(self.repo, "config", "user.name", "Test")
        run(self.repo, "config", "commit.gpgsign", "false")
        run(self.repo, "config", "tag.gpgsign", "false")
        self.write_version("0.1.81.1", code="print('good')\n", notes="- First fork build.")
        self.good = self.commit("0.1.81.1")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # helpers

    def write(self, path: str, text: str) -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def write_version(self, version: str, code: str | None = None, notes: str = "- Changes.") -> None:
        self.write(fr.WORKER_CONFIG, CONFIG.format(v=version))
        self.write(fr.MANIFEST, MANIFEST.format(v=version))
        if code is not None:
            self.write("codex-cli-worker/server.py", code)
        self.write(fr.CHANGELOG, f"# Changelog\n\n## {version}\n\n{notes}\n\n{fr.EARLIER_LINE}\n")

    def commit(self, message: str) -> str:
        """Commit everything. A commit on main is also pushed, so origin/main follows it as on a real clone."""
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "-q", "-m", message)
        if run(self.repo, "branch", "--show-current") == "main":
            run(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        return run(self.repo, "rev-parse", "HEAD")

    def record(self, version: str, commit: str, **changes: object) -> str:
        """A good release record, as it is before the tag. A change to None drops a field."""
        needed = fr.BETA_CHECKS if fr.is_beta(version) else fr.STABLE_CHECKS
        data = {"version": version, "commit": commit, "kind": "canary", "result": "pass",
                "checks": dict.fromkeys(needed, "pass"), **changes}
        self.write(f"{fr.CANARY_DIR}/v{version}.json",
                   json.dumps({key: value for key, value in data.items() if value is not None}))
        return self.commit(f"release record {version}")

    def lab_record(self, version: str, commit: str, **changes: object) -> str:
        """A record of the old lab test."""
        self.write(f"{fr.RECORD_DIR}/v{version}.json", json.dumps(
            {"version": version, "commit": commit, "result": "pass", "lab": "HAOS lab VM", **changes}))
        return self.commit(f"lab pass {version}")

    def plan(self, version: str) -> tuple[str, str]:
        """Plan a tag with a stand-in for GitHub; self.asked holds the commits it was asked about."""
        return fr.plan_tag(version, self.repo, check_ci=self.asked.append)

    def assert_refused(self, message: str, version: str = "0.1.81.1") -> None:
        with self.assertRaisesRegex(fr.ReleaseError, message):
            self.plan(version)

    def release(self, version: str) -> str:
        """Tag a version; then the maintainer updates to a stable one and records the checks."""
        commit, _ = self.plan(version)
        run(self.repo, "tag", "-a", f"v{version}", commit, "-m", f"v{version}")
        if fr.read_record(version, self.repo).kind == "canary" and not fr.is_beta(version):
            self.record(version, commit, after_update=self.after_update())
        return commit

    # tagging

    def test_no_tag_without_a_release_record(self) -> None:
        self.assert_refused("no release record")

    def test_tag_goes_on_the_recorded_commit_not_on_the_record(self) -> None:
        self.record("0.1.81.1", self.good)
        commit, why = self.plan("0.1.81.1")
        self.assertEqual(commit, self.good)
        self.assertIn("release record release/canary-passes/v0.1.81.1.json", why)
        self.assertEqual(self.asked, [self.good], "GitHub is asked about the commit that gets the tag")

    def test_a_red_or_missing_check_on_github_stops_the_tag(self) -> None:
        self.record("0.1.81.1", self.good)
        names = [need + "Core 1)" if need.endswith("(") else need for need in fr.REQUIRED_CHECKS]

        def run_of(name: str, conclusion: str | None = "success", hour: int = 1) -> dict[str, object]:
            return {"name": name, "conclusion": conclusion, "started_at": f"2026-12-01T{hour:02}:00:00Z",
                    "status": "completed" if conclusion else "in_progress"}

        green = [run_of(name) for name in names]
        for what, runs, message in (
            ("all green", green, None),
            ("the daily run skips a job", [run_of(names[0], "skipped", 5), *green], None),
            ("the upstream watch failed", [*green, run_of("watch", "failure")], None),
            ("a second try is green", [run_of(names[1], "failure", 0), *green], None),
            ("a second try is red", [*green, run_of(names[1], "failure", 2)], "release-package \\(failure\\)"),
            ("still running", [*green[1:], run_of(names[0], None)], "worker-tests \\(in_progress\\)"),
            ("a job that nobody listed is red", [*green, run_of("new job", "timed_out")], "new job \\(timed_out\\)"),
            ("one is missing", green[:-1], "no result for .* from: Container \\(aarch64\\)"),
            ("only skipped", [run_of(names[0], "skipped"), *green[1:]], "from: worker-tests"),
            ("none", [], "no result for"),
        ):
            def check(commit: str, runs: list[dict[str, object]] = runs) -> None:
                self.assertEqual(commit, self.good)
                fr.require_green_checks(commit, fetch=lambda _commit: runs)

            with self.subTest(what):
                if message is None:
                    fr.plan_tag("0.1.81.1", self.repo, check_ci=check)
                else:
                    with self.assertRaisesRegex(fr.ReleaseError, message):
                        fr.plan_tag("0.1.81.1", self.repo, check_ci=check)

    def test_github_that_does_not_answer_stops_the_tag(self) -> None:
        with (unittest.mock.patch.object(fr.urllib.request, "urlopen", side_effect=OSError("no route")),
              self.assertRaisesRegex(fr.ReleaseError, "could not read the checks")):
            fr.require_green_checks(self.good)

    def test_a_stable_tag_needs_green_ci_and_the_update_test(self) -> None:
        passed = {"ci": "pass", "update test": "pass"}
        for checks, message in (
            (None, "lists no checks"), ({}, "lists no checks"), (["pass"], "lists no checks"),
            ({"ci": "pass"}, "does not have the check: update test"),
            ({"update test": "pass"}, "does not have the check: ci"),
            ({**passed, "update test": "fail"}, "not 'pass': update test"),
            ({**passed, "GitHub": "not run"}, "not 'pass': GitHub"),
        ):
            with self.subTest(checks=checks):
                self.record("0.1.81.1", self.good, checks=checks)
                self.assert_refused(message)

    def test_checks_after_the_update_cannot_be_recorded_before_the_tag(self) -> None:
        self.record("0.1.81.1", self.good, after_update=self.after_update())
        self.assert_refused("nobody can have updated")

    @staticmethod
    def after_update(**changes: object) -> dict[str, object]:
        """The maintainer's checks after the update. A change replaces the result of a check."""
        return {"on": "2026-12-01", "checks": {**dict.fromkeys(fr.AFTER_UPDATE_CHECKS, "pass"), **changes}}

    def test_a_rollback_target_needs_the_checks_after_its_update(self) -> None:
        self.record("0.1.81.1", self.good)
        with self.assertRaisesRegex(fr.ReleaseError, "has no after_update"):
            fr.read_restorable_record("0.1.81.1", self.repo)
        good = self.after_update()
        short = {"on": good["on"], "checks": {"GitHub": "pass"}}
        for after, message in (
            ({**good, "on": "soon"}, "as a date"), ({**good, "checks": {}}, "lists no checks"),
            (short, "does not have the check: sign in"), (self.after_update(GitHub="fail"), "not 'pass': GitHub"),
        ):
            with self.subTest(after=after):
                self.record("0.1.81.1", self.good, after_update=after)
                with self.assertRaisesRegex(fr.ReleaseError, message):
                    fr.read_restorable_record("0.1.81.1", self.repo)
        self.record("0.1.81.1", self.good, after_update=good)
        self.assertEqual(fr.read_restorable_record("0.1.81.1", self.repo).commit, self.good)

    def test_a_release_record_must_say_its_kind(self) -> None:
        for kind in (None, "lab-pass", "rollback"):
            with self.subTest(kind=kind):
                self.record("0.1.81.1", self.good, kind=kind)
                self.assert_refused("expected canary")

    def test_a_new_version_with_only_a_lab_record_is_refused(self) -> None:
        self.lab_record("0.1.81.1", self.good)
        self.assert_refused("only a lab record; a new release needs a release record")

    def test_two_records_for_one_version_are_refused(self) -> None:
        self.lab_record("0.1.81.1", self.good)
        self.record("0.1.81.1", self.good)
        self.assert_refused("two records for 0.1.81.1")

    def test_failed_record_is_not_tagged(self) -> None:
        self.record("0.1.81.1", self.good, result="fail")
        with self.assertRaisesRegex(fr.ReleaseError, "not 'pass'"):
            self.plan("0.1.81.1")

    def test_record_must_name_a_full_commit(self) -> None:
        self.record("0.1.81.1", self.good[:12])
        with self.assertRaisesRegex(fr.ReleaseError, "40-character"):
            self.plan("0.1.81.1")

    def test_tested_commit_must_be_merged(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "side")
        self.write("codex-cli-worker/server.py", "print('side')\n")
        side = self.commit("side")
        run(self.repo, "checkout", "-q", "main")
        self.record("0.1.81.1", side)
        with self.assertRaisesRegex(fr.ReleaseError, "not on HEAD"):
            self.plan("0.1.81.1")

    def test_versions_must_agree_at_the_tested_commit(self) -> None:
        self.write(fr.MANIFEST, MANIFEST.format(v="0.1.81.0"))
        bad = self.commit("mismatch")
        self.record("0.1.81.1", bad)
        with self.assertRaisesRegex(fr.ReleaseError, "integration says 0.1.81.0"):
            self.plan("0.1.81.1")

    def test_an_unreleased_changelog_heading_is_not_tagged(self) -> None:
        self.write_version("0.1.81.2", code="print('next')\n")
        changelog = self.repo / fr.CHANGELOG
        changelog.write_text(changelog.read_text(encoding="utf-8").replace("## 0.1.81.2\n", "## 0.1.81.2 (unreleased)\n"),
                             encoding="utf-8")
        marked = self.commit("0.1.81.2 still unreleased")
        self.record("0.1.81.2", marked)
        with self.assertRaisesRegex(fr.ReleaseError, r"still marks 0\.1\.81\.2 as \(unreleased\)"):
            self.plan("0.1.81.2")

    def test_a_changelog_with_other_or_no_notes_is_not_tagged(self) -> None:
        for body, message in (
            ("- Changes.\n\n## 0.1.81\n\n- Older.\n", "more than one version"),
            ("", "but no notes"),
        ):
            with self.subTest(message):
                self.write(fr.CHANGELOG, f"# Changelog\n\n## 0.1.81.1\n\n{body}\n{fr.EARLIER_LINE}\n")
                self.record("0.1.81.1", self.commit(message))
                self.assert_refused(message)

    def test_a_version_is_never_tagged_twice_or_backwards(self) -> None:
        self.record("0.1.81.1", self.good)
        self.release("0.1.81.1")
        with self.assertRaisesRegex(fr.ReleaseError, "already exists"):
            self.plan("0.1.81.1")
        self.write_version("0.1.81.0")
        older = self.commit("older")
        self.record("0.1.81.0", older)
        with self.assertRaisesRegex(fr.ReleaseError, "not newer"):
            self.plan("0.1.81.0")

    # beta channel

    def make_release(self, version: str, notes: str = "- Changes.") -> str:
        self.write_version(version, code=f"print({version!r})\n", notes=notes)
        commit = self.commit(version)
        self.record(version, commit)
        self.release(version)
        return commit

    def test_version_order_puts_a_beta_before_its_release(self) -> None:
        ordered = ["0.1.81.2", "0.2.0-beta.1", "0.2.0-beta.2", "0.2.0-beta.10", "0.2.0", "0.2.0.1", "0.2.1-beta.1"]
        self.assertEqual(sorted(reversed(ordered), key=fr.version_key), ordered)

    def test_beta_is_tagged_after_green_ci_alone(self) -> None:
        self.write_version("0.2.0-beta.1", code="print('beta')\n")
        beta = self.commit("0.2.0-beta.1")
        self.assert_refused("no release record", "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta, checks={"ci": "fail"})
        self.assert_refused("not 'pass': ci", "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta, checks={"sign in": "pass"})
        self.assert_refused("does not have the check: ci", "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta)
        commit, _ = self.plan("0.2.0-beta.1")
        self.assertEqual(commit, beta)

    def test_beta_on_four_numbers_is_refused(self) -> None:
        with self.assertRaisesRegex(fr.ReleaseError, "expected a version like"):
            self.plan("0.1.81.2-beta.1")

    def test_beta_must_be_newer_than_every_tag(self) -> None:
        self.make_release("0.2.0")
        self.write_version("0.2.0-beta.3")
        late = self.commit("late beta")
        self.record("0.2.0-beta.3", late)
        with self.assertRaisesRegex(fr.ReleaseError, "0.2.0-beta.3 is not newer than 0.2.0"):
            self.plan("0.2.0-beta.3")

    def test_beta_must_be_newer_than_the_last_beta(self) -> None:
        self.make_release("0.2.0-beta.2")
        self.write_version("0.2.0-beta.1")
        older = self.commit("older beta")
        self.record("0.2.0-beta.1", older)
        with self.assertRaisesRegex(fr.ReleaseError, "not newer than 0.2.0-beta.2"):
            self.plan("0.2.0-beta.1")

    def test_stable_fix_is_not_held_back_by_a_newer_beta(self) -> None:
        self.record("0.1.81.1", self.good)
        self.release("0.1.81.1")
        self.make_release("0.2.0-beta.1")
        self.write_version("0.1.81.2", code="print('fix')\n")
        fix = self.commit("0.1.81.2")
        self.record("0.1.81.2", fix)
        commit, _ = self.plan("0.1.81.2")
        self.assertEqual(commit, fix)

    def test_stable_after_its_betas(self) -> None:
        self.make_release("0.2.0-beta.1")
        self.make_release("0.2.0-beta.2")
        self.write_version("0.2.0", code="print('stable')\n")
        stable = self.commit("0.2.0")
        self.record("0.2.0", stable)
        commit, _ = self.plan("0.2.0")
        self.assertEqual(commit, stable)

    def test_stable_version_must_be_on_main(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "beta")
        self.write_version("0.1.81.2", code="print('only on beta')\n")
        on_beta = self.commit("0.1.81.2 on beta")
        self.record("0.1.81.2", on_beta)
        with self.assertRaisesRegex(fr.ReleaseError, "not on origin/main: a stable release comes from main"):
            self.plan("0.1.81.2")

    def test_beta_may_come_from_the_beta_branch(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "beta")
        self.write_version("0.2.0-beta.1", code="print('beta')\n")
        beta = self.commit("0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta)
        commit, _ = self.plan("0.2.0-beta.1")
        self.assertEqual(commit, beta)

    def test_rollback_with_a_beta_version_is_refused(self) -> None:
        self.make_bad_release()
        self.write_version("0.2.0-beta.1")
        rolled = self.commit("a rollback given a beta version")
        self.write(f"{fr.RECORD_DIR}/v0.2.0-beta.1.json", json.dumps(
            {"version": "0.2.0-beta.1", "kind": "rollback", "rollback_of": "0.1.81.1", "result": "pass",
             "commit": rolled}))
        self.commit("rollback record")
        with self.assertRaisesRegex(fr.ReleaseError, "a rollback is a stable release"):
            self.plan("0.2.0-beta.1")

    def test_rollback_skips_beta_tags(self) -> None:
        self.make_bad_release()
        self.make_release("0.2.0-beta.1")
        run(self.repo, "checkout", "-q", "-b", "rollback", "v0.1.81.2")
        self.assertEqual(fr.rollback("0.1.81.1", None, False, self.repo), "0.1.81.3")

    # rollback

    def make_bad_release(self, notes: str = "- Broke something.") -> None:
        self.record("0.1.81.1", self.good)
        self.release("0.1.81.1")
        self.write_version("0.1.81.2", code="print('bad')\n", notes=notes)
        self.write("codex-cli-worker/new_module.py", "x = 1\n")
        bad = self.commit("0.1.81.2")
        self.record("0.1.81.2", bad)
        self.release("0.1.81.2")

    def test_next_version_adds_one_fork_build(self) -> None:
        self.assertEqual(fr.next_version("0.1.81.1"), "0.1.81.2")
        self.assertEqual(fr.next_version("0.1.82"), "0.1.82.1")
        self.assertEqual(fr.next_version("0.1.81.9"), "0.1.81.10")

    def test_rollback_is_the_good_code_under_the_next_number(self) -> None:
        self.make_bad_release()
        new = fr.rollback("0.1.81.1", None, False, self.repo)
        self.assertEqual(new, "0.1.81.3")
        self.assertEqual((self.repo / "codex-cli-worker/server.py").read_text(), "print('good')\n")
        self.assertFalse((self.repo / "codex-cli-worker/new_module.py").exists(), "files added since are removed")
        changelog = (self.repo / fr.CHANGELOG).read_text()
        self.assertEqual([version for version, _ in fr.changelog_sections(changelog)], ["0.1.81.3"])
        self.assertIn("exactly 0.1.81.1 again", changelog)
        self.assertEqual(changelog.splitlines()[-1], fr.EARLIER_LINE)
        self.commit("rollback to 0.1.81.1 as 0.1.81.3")
        commit, why = self.plan("0.1.81.3")
        self.assertEqual(commit, run(self.repo, "rev-parse", "HEAD"))
        self.assertIn("same app and integration code as v0.1.81.1", why)

    def test_rollback_tag_refused_if_the_code_was_touched(self) -> None:
        self.make_bad_release()
        fr.rollback("0.1.81.1", None, False, self.repo)
        self.write("codex-cli-worker/server.py", "print('good, mostly')\n")
        self.commit("rollback plus an edit")
        with self.assertRaisesRegex(fr.ReleaseError, "differs from v0.1.81.1 in codex-cli-worker/server.py"):
            self.plan("0.1.81.3")

    def test_rollback_only_to_a_build_that_passed(self) -> None:
        self.make_bad_release()
        with self.assertRaisesRegex(fr.ReleaseError, "v0.1.80 is not tagged"):
            fr.rollback("0.1.80", None, False, self.repo)

    def make_old_release(self, **changes: object) -> None:
        """0.1.81.1 as released by the old process: tagged, with a lab record only; then a newer version."""
        self.lab_record("0.1.81.1", self.good, **changes)
        run(self.repo, "tag", "-a", "v0.1.81.1", self.good, "-m", "v0.1.81.1")
        self.make_release("0.1.81.2")

    def test_rollback_to_a_tagged_version_with_a_lab_record(self) -> None:
        self.make_old_release(kind="lab-pass")
        self.assertEqual(fr.rollback("0.1.81.1", None, False, self.repo), "0.1.81.3")
        self.commit("rollback to 0.1.81.1 as 0.1.81.3")
        commit, why = self.plan("0.1.81.3")
        self.assertEqual(commit, run(self.repo, "rev-parse", "HEAD"))
        self.assertIn("release/lab-passes/v0.1.81.1.json", why)

    def test_rollback_to_a_version_that_failed_its_lab_test_is_refused(self) -> None:
        self.make_old_release(result="fail")
        with self.assertRaisesRegex(fr.ReleaseError, "0.1.81.1 has no passed record"):
            fr.rollback("0.1.81.1", None, False, self.repo)

    def test_rollback_to_a_version_with_two_records_is_refused(self) -> None:
        self.make_old_release()
        self.record("0.1.81.1", self.good)
        with self.assertRaisesRegex(fr.ReleaseError, "two records for 0.1.81.1"):
            fr.rollback("0.1.81.1", None, False, self.repo)

    def test_rollback_record_that_restores_a_beta_is_refused(self) -> None:
        """A beta passed CI only, so it is never the good version of a stable rollback."""
        self.make_release("0.2.0-beta.1")
        self.write_version("0.2.0")
        self.write(f"{fr.RECORD_DIR}/v0.2.0.json", json.dumps(
            {"version": "0.2.0", "kind": "rollback", "rollback_of": "0.2.0-beta.1", "result": "pass"}))
        self.commit("rollback to a beta")
        self.assert_refused("expected a version like", "0.2.0")

    def test_rollback_stops_at_a_stored_data_change(self) -> None:
        self.make_bad_release(notes="- Stored data: conversations move to a new format.")
        with self.assertRaisesRegex(fr.ReleaseError, "0.1.81.2 changed stored data"):
            fr.rollback("0.1.81.1", None, False, self.repo)
        self.assertEqual(fr.rollback("0.1.81.1", None, True, self.repo), "0.1.81.3")

    def test_rollback_finds_a_stored_data_change_that_only_older_tags_name(self) -> None:
        mark = "- Stored data: conversations move to a new format."
        self.make_bad_release(notes=mark)
        self.make_release("0.2.0-beta.1", notes=mark)
        self.make_release("0.2.0")
        self.assertNotIn(fr.STORED_DATA_MARK, (self.repo / fr.CHANGELOG).read_text(encoding="utf-8"))
        with self.assertRaisesRegex(fr.ReleaseError, r"releases 0\.1\.81\.2, 0\.2\.0-beta\.1 changed stored data"):
            fr.rollback("0.1.81.1", None, False, self.repo)
        self.assertEqual(fr.rollback("0.1.81.1", None, True, self.repo), "0.2.0.1")

    def test_rollback_sees_a_stored_data_change_that_is_not_tagged_yet(self) -> None:
        self.make_bad_release()
        self.write_version("0.1.81.3", notes="- Stored data: conversations move to a new format.")
        self.commit("0.1.81.3, merged and not tagged")
        with self.assertRaisesRegex(fr.ReleaseError, "0.1.81.3 changed stored data"):
            fr.rollback("0.1.81.1", None, False, self.repo)

    def test_rollback_stops_when_the_notes_of_a_newer_version_cannot_be_read(self) -> None:
        self.make_bad_release()
        self.make_release("0.1.81.3")
        for what, change, message in (
            # The changelog at the new tag names 0.1.81.3 only.
            ("a tag without its notes", ("tag", "v0.1.81.4"), "no notes for 0.1.81.4"),
            ("a recorded version without its tag", ("tag", "-d", "v0.1.81.2", "v0.1.81.4"),
             "v0.1.81.2 has a record but is not tagged here"),
        ):
            run(self.repo, *change)
            for accept in (False, True):
                with self.subTest(what, accept=accept), self.assertRaisesRegex(fr.ReleaseError, message):
                    fr.rollback("0.1.81.1", None, accept, self.repo)

    def test_rollback_needs_a_clean_tree(self) -> None:
        self.make_bad_release()
        self.write("codex-cli-worker/server.py", "print('dirty')\n")
        with self.assertRaisesRegex(fr.ReleaseError, "working tree has changes"):
            fr.rollback("0.1.81.1", None, False, self.repo)


class VersionRuleTests(unittest.TestCase):
    """Both release scripts hold the version rule; they must accept and refuse the same versions."""

    GOOD = ("0.1.81", "0.1.81.2", "0.2.0", "0.2.0.1", "0.2.0-beta.1", "0.2.0-beta.10")
    BAD = ("0.2", "0.1.81.2-beta.1", "0.2.0-beta", "0.2.0-rc.1", "0.2.0-beta.1.1", "v0.2.0", "0.2.0 ")

    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("build_hacs_release", ROOT / "scripts" / "build_hacs_release.py")
        self.bhr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.bhr)

    def fork_release_accepts(self, version: str) -> bool:
        try:
            fr.check_version_text(version, allow_beta=True)
        except fr.ReleaseError:
            return False
        return True

    def build_accepts(self, version: str) -> bool:
        return self.bhr.TAG_PATTERN.fullmatch(f"v{version}") is not None

    def test_both_scripts_accept_the_same_versions(self) -> None:
        for version in self.GOOD:
            with self.subTest(version=version):
                self.assertTrue(self.fork_release_accepts(version))
                self.assertTrue(self.build_accepts(version))

    def test_both_scripts_refuse_the_same_versions(self) -> None:
        for version in self.BAD:
            with self.subTest(version=version):
                self.assertFalse(self.fork_release_accepts(version))
                self.assertFalse(self.build_accepts(version))

    def test_both_scripts_know_the_link_line_of_the_changelog(self) -> None:
        last = (ROOT / fr.CHANGELOG).read_text(encoding="utf-8").splitlines()[-1]
        self.assertEqual((fr.EARLIER_LINE, self.bhr.EARLIER_LINE), (last, last))


class RepositoryLayoutTests(unittest.TestCase):
    """What the Supervisor needs to offer this repository's app as an update."""

    def test_add_on_repository_and_app_versions(self) -> None:
        repository = (ROOT / "repository.yaml").read_text(encoding="utf-8")
        self.assertIn("url: https://github.com/fatherdoctor/ha_codex", repository)
        config = (ROOT / fr.WORKER_CONFIG).read_text(encoding="utf-8")
        version = fr.CONFIG_VERSION.search(config).group("version")
        self.assertRegex(version, fr.VERSION_PATTERN)
        self.assertIn("image: ghcr.io/fatherdoctor/codex-cli-worker", config, "the Supervisor pulls a built image")
        manifest = json.loads((ROOT / fr.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], version)

    def test_current_version_has_changelog_notes(self) -> None:
        config = (ROOT / fr.WORKER_CONFIG).read_text(encoding="utf-8")
        version = fr.CONFIG_VERSION.search(config).group("version")
        sections = dict(fr.changelog_sections((ROOT / fr.CHANGELOG).read_text(encoding="utf-8")))
        self.assertIn(version, sections)


if __name__ == "__main__":
    unittest.main()
