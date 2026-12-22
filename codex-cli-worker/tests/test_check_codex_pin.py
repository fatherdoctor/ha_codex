"""scripts/check_codex_pin.py: say when the pinned Codex is more than 14 days behind the stable releases."""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("check_codex_pin", ROOT / "scripts" / "check_codex_pin.py")
pin_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pin_check)

TODAY = date(2026, 3, 31)
PINNED = "FROM scratch\nARG CODEX_VERSION=0.166.0\nENV CODEX_VERSION=${CODEX_VERSION}\n"


def day(age: int) -> str:
    return (TODAY - timedelta(days=age)).isoformat()


def release(version: str, age: int, **fields) -> dict:
    return {"tag_name": f"rust-v{version}", "published_at": f"{day(age)}T10:00:00Z", "prerelease": False,
            "draft": False, **fields}


OWN = release("0.166.0", 60)


class CodexPinTests(unittest.TestCase):
    def run_check(self, releases, dockerfile: str = PINNED) -> tuple[int, str]:
        """Run the script on a release list (or raw text) and return its exit code and what it printed."""
        with tempfile.TemporaryDirectory() as folder:
            docker, listing = Path(folder, "Dockerfile"), Path(folder, "releases.json")
            docker.write_text(dockerfile, encoding="utf-8")
            listing.write_text(releases if isinstance(releases, str) else json.dumps(releases), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = pin_check.main(["--dockerfile", str(docker), "--releases", str(listing),
                                       "--today", TODAY.isoformat()])
        return code, out.getvalue()

    def test_exit_codes(self) -> None:
        cases = [
            ("newer, 20 days old", [release("0.167.0", 20), OWN], PINNED, 1),
            ("newer, 15 days old", [release("0.167.0", 15), OWN], PINNED, 1),
            ("newer, 14 days old", [release("0.167.0", 14), OWN], PINNED, 0),
            ("a fresh release does not hide an old one", [release("0.168.0", 1), release("0.167.0", 20)], PINNED, 1),
            ("numbers, not text", [release("0.9.0", 200), OWN], PINNED, 0),
            ("same version", [OWN], PINNED, 0),
            ("only alphas newer", [release("0.167.0-alpha.1", 20, prerelease=True),
                                   release("0.167.0-alpha.2", 20), OWN], PINNED, 0),
            ("drafts, pre-releases and other tags", [release("0.167.0", 20, draft=True, published_at=None),
                                                     release("0.168.0", 20, prerelease=True),
                                                     release("", 20, tag_name="v9.9.9"), OWN], PINNED, 0),
            ("empty list", [], PINNED, 2),
            ("no stable release", [release("0.167.0-alpha.1", 20, prerelease=True)], PINNED, 2),
            ("not JSON", "<html>", PINNED, 2),
            ("not a list", {"message": "Not Found"}, PINNED, 2),
            ("release without a date", [release("0.167.0", 20, published_at=None)], PINNED, 2),
            ("no pin", [OWN], "FROM scratch\n", 2),
        ]
        for name, releases, dockerfile, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.run_check(releases, dockerfile)[0], expected)

    def test_the_line_names_both_versions_and_the_oldest_newer_date(self) -> None:
        _, text = self.run_check([release("0.179.0", 2), release("0.167.0", 20), OWN])
        self.assertEqual(len(text.splitlines()), 1)
        for part in ("0.166.0", "0.179.0", day(20)):
            self.assertIn(part, text)

    def test_missing_file_is_not_a_finding(self) -> None:
        with redirect_stderr(io.StringIO()):
            self.assertEqual(pin_check.main(["--releases", str(ROOT / "no-such-file.json")]), 2)

    def test_workflow_permissions_and_scripts(self) -> None:
        workflow = yaml.safe_load((ROOT / "ci" / "codex-pin.yml").read_text(encoding="utf-8"))
        self.assertEqual(workflow["permissions"], {"contents": "read", "issues": "write"})
        for job in workflow["jobs"].values():
            self.assertNotIn("permissions", job)
            for step in job["steps"]:
                self.assertNotIn("github.event", step.get("run", ""))


if __name__ == "__main__":
    unittest.main()
