"""scripts/fork_release.py: a tag only after a trial, and a rollback that is the old code under a new number."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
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
        old = (self.repo / fr.CHANGELOG).read_text(encoding="utf-8") if (self.repo / fr.CHANGELOG).exists() else ""
        body = old.split("\n", 2)[2] if old.startswith("# Changelog") else ""
        self.write(fr.CHANGELOG, f"# Changelog\n\n## {version}\n\n{notes}\n\n{body}")

    def commit(self, message: str) -> str:
        """Commit everything. A commit on main is also pushed, so origin/main follows it as on a real clone."""
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "-q", "-m", message)
        if run(self.repo, "branch", "--show-current") == "main":
            run(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        return run(self.repo, "rev-parse", "HEAD")

    def record(self, version: str, commit: str, **changes: object) -> str:
        """A good trial record: green CI for a beta, two days for a stable version. A change to None drops a field."""
        data = {"version": version, "commit": commit, "kind": "canary", "result": "pass"}
        if fr.is_beta(version):
            data["checks"] = {"ci": "pass"}
        else:
            data.update(beta_version="0.2.0-beta.1", started_on="2026-12-01", ended_on="2026-12-03",
                        checks={"sign in": "pass", "a schedule runs": "pass"})
        data.update(changes)
        self.write(f"{fr.CANARY_DIR}/v{version}.json",
                   json.dumps({key: value for key, value in data.items() if value is not None}))
        return self.commit(f"trial record {version}")

    def lab_record(self, version: str, commit: str, **changes: object) -> str:
        """A record of the old lab test."""
        self.write(f"{fr.RECORD_DIR}/v{version}.json", json.dumps(
            {"version": version, "commit": commit, "result": "pass", "lab": "HAOS lab VM", **changes}))
        return self.commit(f"lab pass {version}")

    def assert_refused(self, message: str, version: str = "0.1.81.1") -> None:
        with self.assertRaisesRegex(fr.ReleaseError, message):
            fr.plan_tag(version, self.repo)

    def release(self, version: str) -> str:
        commit, _ = fr.plan_tag(version, self.repo)
        run(self.repo, "tag", "-a", f"v{version}", commit, "-m", f"v{version}")
        return commit

    # tagging

    def test_no_tag_without_a_trial_record(self) -> None:
        self.assert_refused("no trial record")

    def test_tag_goes_on_the_recorded_commit_not_on_the_record(self) -> None:
        self.record("0.1.81.1", self.good)
        commit, why = fr.plan_tag("0.1.81.1", self.repo)
        self.assertEqual(commit, self.good)
        self.assertIn("trial record release/canary-passes/v0.1.81.1.json", why)

    def test_a_trial_shorter_than_two_days_is_refused(self) -> None:
        for ended_on in ("2026-12-02", "2026-12-01", "2026-11-20"):
            with self.subTest(ended_on=ended_on):
                self.record("0.1.81.1", self.good, ended_on=ended_on)
                self.assert_refused("at least 2")

    def test_a_trial_needs_both_dates(self) -> None:
        for changes in ({"started_on": None}, {"ended_on": None}, {"ended_on": "soon"}, {"started_on": 20261201}):
            with self.subTest(changes=changes):
                self.record("0.1.81.1", self.good, **changes)
                self.assert_refused("as a date")

    def test_every_check_of_a_trial_must_pass(self) -> None:
        self.record("0.1.81.1", self.good, checks={"sign in": "pass", "GitHub": "fail"})
        self.assert_refused("not 'pass': GitHub")

    def test_a_trial_must_list_its_checks(self) -> None:
        for checks in (None, {}, "pass", ["pass"]):
            with self.subTest(checks=checks):
                self.record("0.1.81.1", self.good, checks=checks)
                self.assert_refused("lists no checks")

    def test_a_trial_names_the_beta_that_ran(self) -> None:
        for beta_version in (None, "0.2.0"):
            with self.subTest(beta_version=beta_version):
                self.record("0.1.81.1", self.good, beta_version=beta_version)
                self.assert_refused("needs the beta_version")

    def test_a_trial_record_must_say_its_kind(self) -> None:
        for kind in (None, "lab-pass", "rollback"):
            with self.subTest(kind=kind):
                self.record("0.1.81.1", self.good, kind=kind)
                self.assert_refused("expected canary")

    def test_a_new_version_with_only_a_lab_record_is_refused(self) -> None:
        self.lab_record("0.1.81.1", self.good)
        self.assert_refused("only a lab record; a new release needs a trial record")

    def test_two_records_for_one_version_are_refused(self) -> None:
        self.lab_record("0.1.81.1", self.good)
        self.record("0.1.81.1", self.good)
        self.assert_refused("two records for 0.1.81.1")

    def test_failed_trial_is_not_tagged(self) -> None:
        self.record("0.1.81.1", self.good, result="fail")
        with self.assertRaisesRegex(fr.ReleaseError, "not 'pass'"):
            fr.plan_tag("0.1.81.1", self.repo)

    def test_record_must_name_a_full_commit(self) -> None:
        self.record("0.1.81.1", self.good[:12])
        with self.assertRaisesRegex(fr.ReleaseError, "40-character"):
            fr.plan_tag("0.1.81.1", self.repo)

    def test_tested_commit_must_be_merged(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "side")
        self.write("codex-cli-worker/server.py", "print('side')\n")
        side = self.commit("side")
        run(self.repo, "checkout", "-q", "main")
        self.record("0.1.81.1", side)
        with self.assertRaisesRegex(fr.ReleaseError, "not on HEAD"):
            fr.plan_tag("0.1.81.1", self.repo)

    def test_versions_must_agree_at_the_tested_commit(self) -> None:
        self.write(fr.MANIFEST, MANIFEST.format(v="0.1.81.0"))
        bad = self.commit("mismatch")
        self.record("0.1.81.1", bad)
        with self.assertRaisesRegex(fr.ReleaseError, "integration says 0.1.81.0"):
            fr.plan_tag("0.1.81.1", self.repo)

    def test_an_unreleased_changelog_heading_is_not_tagged(self) -> None:
        self.write_version("0.1.81.2", code="print('next')\n")
        changelog = self.repo / fr.CHANGELOG
        changelog.write_text(changelog.read_text(encoding="utf-8").replace("## 0.1.81.2\n", "## 0.1.81.2 (unreleased)\n"),
                             encoding="utf-8")
        marked = self.commit("0.1.81.2 still unreleased")
        self.record("0.1.81.2", marked)
        with self.assertRaisesRegex(fr.ReleaseError, r"still marks 0\.1\.81\.2 as \(unreleased\)"):
            fr.plan_tag("0.1.81.2", self.repo)

    def test_a_version_is_never_tagged_twice_or_backwards(self) -> None:
        self.record("0.1.81.1", self.good)
        self.release("0.1.81.1")
        with self.assertRaisesRegex(fr.ReleaseError, "already exists"):
            fr.plan_tag("0.1.81.1", self.repo)
        self.write_version("0.1.81.0")
        older = self.commit("older")
        self.record("0.1.81.0", older)
        with self.assertRaisesRegex(fr.ReleaseError, "not newer"):
            fr.plan_tag("0.1.81.0", self.repo)

    # beta channel

    def make_release(self, version: str) -> str:
        self.write_version(version, code=f"print({version!r})\n")
        commit = self.commit(version)
        self.record(version, commit)
        self.release(version)
        return commit

    def test_version_order_puts_a_beta_before_its_release(self) -> None:
        ordered = ["0.1.81.2", "0.2.0-beta.1", "0.2.0-beta.2", "0.2.0-beta.10", "0.2.0", "0.2.0.1", "0.2.1-beta.1"]
        self.assertEqual(sorted(reversed(ordered), key=fr.version_key), ordered)

    def test_beta_is_tagged_after_green_ci_with_no_two_days(self) -> None:
        self.write_version("0.2.0-beta.1", code="print('beta')\n")
        beta = self.commit("0.2.0-beta.1")
        self.assert_refused("no trial record", "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta, checks={"ci": "fail"})
        self.assert_refused("not 'pass': ci", "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta, checks={"sign in": "pass"})
        self.assert_refused('needs the check "ci"', "0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta)
        commit, _ = fr.plan_tag("0.2.0-beta.1", self.repo)
        self.assertEqual(commit, beta)

    def test_beta_on_four_numbers_is_refused(self) -> None:
        with self.assertRaisesRegex(fr.ReleaseError, "expected a version like"):
            fr.plan_tag("0.1.81.2-beta.1", self.repo)

    def test_beta_must_be_newer_than_every_tag(self) -> None:
        self.make_release("0.2.0")
        self.write_version("0.2.0-beta.3")
        late = self.commit("late beta")
        self.record("0.2.0-beta.3", late)
        with self.assertRaisesRegex(fr.ReleaseError, "0.2.0-beta.3 is not newer than 0.2.0"):
            fr.plan_tag("0.2.0-beta.3", self.repo)

    def test_beta_must_be_newer_than_the_last_beta(self) -> None:
        self.make_release("0.2.0-beta.2")
        self.write_version("0.2.0-beta.1")
        older = self.commit("older beta")
        self.record("0.2.0-beta.1", older)
        with self.assertRaisesRegex(fr.ReleaseError, "not newer than 0.2.0-beta.2"):
            fr.plan_tag("0.2.0-beta.1", self.repo)

    def test_stable_fix_is_not_held_back_by_a_newer_beta(self) -> None:
        self.record("0.1.81.1", self.good)
        self.release("0.1.81.1")
        self.make_release("0.2.0-beta.1")
        self.write_version("0.1.81.2", code="print('fix')\n")
        fix = self.commit("0.1.81.2")
        self.record("0.1.81.2", fix)
        commit, _ = fr.plan_tag("0.1.81.2", self.repo)
        self.assertEqual(commit, fix)

    def test_stable_after_its_betas(self) -> None:
        self.make_release("0.2.0-beta.1")
        self.make_release("0.2.0-beta.2")
        self.write_version("0.2.0", code="print('stable')\n")
        stable = self.commit("0.2.0")
        self.record("0.2.0", stable)
        commit, _ = fr.plan_tag("0.2.0", self.repo)
        self.assertEqual(commit, stable)

    def test_stable_version_must_be_on_main(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "beta")
        self.write_version("0.1.81.2", code="print('only on beta')\n")
        on_beta = self.commit("0.1.81.2 on beta")
        self.record("0.1.81.2", on_beta)
        with self.assertRaisesRegex(fr.ReleaseError, "not on origin/main: a stable release comes from main"):
            fr.plan_tag("0.1.81.2", self.repo)

    def test_beta_may_come_from_the_beta_branch(self) -> None:
        run(self.repo, "checkout", "-q", "-b", "beta")
        self.write_version("0.2.0-beta.1", code="print('beta')\n")
        beta = self.commit("0.2.0-beta.1")
        self.record("0.2.0-beta.1", beta)
        commit, _ = fr.plan_tag("0.2.0-beta.1", self.repo)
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
            fr.plan_tag("0.2.0-beta.1", self.repo)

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
        self.assertLess(changelog.index("## 0.1.81.3"), changelog.index("## 0.1.81.2"), "history is kept, newest first")
        self.assertIn("exactly 0.1.81.1 again", changelog)
        self.commit("rollback to 0.1.81.1 as 0.1.81.3")
        commit, why = fr.plan_tag("0.1.81.3", self.repo)
        self.assertEqual(commit, run(self.repo, "rev-parse", "HEAD"))
        self.assertIn("same app and integration code as v0.1.81.1", why)

    def test_rollback_tag_refused_if_the_code_was_touched(self) -> None:
        self.make_bad_release()
        fr.rollback("0.1.81.1", None, False, self.repo)
        self.write("codex-cli-worker/server.py", "print('good, mostly')\n")
        self.commit("rollback plus an edit")
        with self.assertRaisesRegex(fr.ReleaseError, "differs from v0.1.81.1 in codex-cli-worker/server.py"):
            fr.plan_tag("0.1.81.3", self.repo)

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
        commit, why = fr.plan_tag("0.1.81.3", self.repo)
        self.assertEqual(commit, run(self.repo, "rev-parse", "HEAD"))
        self.assertIn("release/lab-passes/v0.1.81.1.json", why)

    def test_rollback_to_a_version_that_failed_its_lab_test_is_refused(self) -> None:
        self.make_old_release(result="fail")
        with self.assertRaisesRegex(fr.ReleaseError, "0.1.81.1 has no passed trial record"):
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
