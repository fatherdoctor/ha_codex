"""The git work trees the GitHub Link form offers (github_local.py), and the time limit of a push, the words of a
refusal and the fetch rules of a repository (github_runner.py).

Every repository is made here with `git init` in a temporary folder; every owner, name and credential is invented.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import github_local  # noqa: E402
import github_options  # noqa: E402
import github_runner  # noqa: E402
import push_guard  # noqa: E402
from github_local import list_local, parse_origin  # noqa: E402
from test_github_access import (  # noqa: E402  (two base classes without tests of their own)
    OTHER, REPO, THREAD, GitRunnerCase, ServiceCase,
)
from test_github_access import git as author_git  # noqa: E402  (with a name for the commits)

ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1"}
# Built from parts at run time, so no file holds a value of a token's shape.
FAKE_SECRET = "synthetic" + "-secret-" + "0" * 8


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), *args], env=ENV, check=True, capture_output=True)


def work_tree(folder: Path, origin: str | None = None) -> Path:
    folder.mkdir(parents=True)
    git(folder, "init", "-q")
    if origin is not None:
        git(folder, "remote", "add", "origin", origin)
    return folder


class ParseOriginTests(unittest.TestCase):
    def test_the_forms_git_accepts(self):
        cases = {
            "https://github.com/example-owner/house.git": ("github.com", "example-owner/house"),
            "https://github.com/example-owner/house": ("github.com", "example-owner/house"),
            "https://github.com/example-owner/house/": ("github.com", "example-owner/house"),
            "https://GitHub.com/example-owner/house.git": ("github.com", "example-owner/house"),
            "git@github.com:example-owner/house.git": ("github.com", "example-owner/house"),
            "ssh://git@github.com/example-owner/house.git": ("github.com", "example-owner/house"),
            "ssh://git@github.com:22/example-owner/house.git": ("github.com", "example-owner/house"),
            "https://git.example.net/team/tools.git": ("git.example.net", "team/tools"),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(parse_origin(url), expected)

    def test_a_credential_in_the_url_is_dropped(self):
        for url in (f"https://example-user:{FAKE_SECRET}@github.com/example-owner/house.git",
                    f"https://{FAKE_SECRET}@github.com/example-owner/house.git"):
            with self.subTest(url=url):
                host, repository = parse_origin(url)
                self.assertEqual((host, repository), ("github.com", "example-owner/house"))
                self.assertNotIn(FAKE_SECRET, f"{host}{repository}")

    def test_other_shapes_give_no_repository(self):
        for url in ("", "   ", "/share/other-copy", "file:///share/other-copy", "https://github.com/only-owner",
                    "https://github.com/a/b/c", "https://github.com/example-owner/house?x=1#y", "not a url",
                    "https://github.com/../etc"):
            with self.subTest(url=url):
                self.assertIsNone(parse_origin(url)[1])


class ListLocalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.share = base / "share"
        self.config = base / "homeassistant"
        self.share.mkdir()
        self.config.mkdir()

    def listing(self, connected=("example-owner/house",)):
        roots = [(self.share, ("HomeAssistant",)), (self.config, (".storage", ".git/hooks"))]
        return list_local(roots, connected, ENV)

    def test_lists_work_trees_directly_under_each_root_with_their_origin(self):
        work_tree(self.share / "house", "https://github.com/example-owner/house.git")
        work_tree(self.share / "tools", "git@github.com:example-owner/tools.git")
        work_tree(self.share / "plain")
        (self.share / "not-git").mkdir()
        (self.share / "file.txt").write_text("synthetic")
        work_tree(self.share / "outer" / "nested", "https://github.com/example-owner/house.git")
        listing = self.listing()
        self.assertFalse(listing["more"])
        self.assertEqual(listing["repositories"], [
            {"name": "house", "path": f"{self.share}/house", "origin_host": "github.com",
             "origin_repository": "example-owner/house", "linked": True},
            {"name": "plain", "path": f"{self.share}/plain", "origin_host": None, "origin_repository": None,
             "linked": False},
            {"name": "tools", "path": f"{self.share}/tools", "origin_host": "github.com",
             "origin_repository": "example-owner/tools", "linked": False},
        ])

    def test_the_configuration_folder_itself_is_offered(self):
        git(self.config, "init", "-q")
        names = [item["path"] for item in self.listing()["repositories"]]
        self.assertEqual(names, [str(self.config)])

    def test_protected_folders_and_links_are_left_out(self):
        work_tree(self.share / "HomeAssistant", "https://github.com/example-owner/house.git")
        work_tree(self.config / ".storage")
        work_tree(self.share / "real")
        (self.share / "alias").symlink_to(self.share / "real")
        linked_git = self.share / "linked-git"
        linked_git.mkdir()
        (linked_git / ".git").symlink_to(self.share / "real" / ".git")
        paths = [item["path"] for item in self.listing()["repositories"]]
        self.assertEqual(paths, [f"{self.share}/real"])

    def test_no_credential_or_url_reaches_the_listing(self):
        work_tree(self.share / "house", f"https://example-user:{FAKE_SECRET}@github.com/example-owner/house.git")
        text = repr(self.listing())
        self.assertNotIn(FAKE_SECRET, text)
        self.assertNotIn("example-user", text)
        self.assertNotIn("https://", text)

    def test_connected_names_match_without_case_and_keep_the_connected_spelling(self):
        work_tree(self.share / "house", "https://github.com/Example-Owner/House.git")
        item = self.listing()["repositories"][0]
        self.assertTrue(item["linked"])
        self.assertEqual(item["origin_repository"], "example-owner/house")

    def test_linked_needs_github_and_a_connected_repository(self):
        work_tree(self.share / "mirror", "https://git.example.net/example-owner/house.git")
        work_tree(self.share / "house", "https://github.com/example-owner/house.git")
        for connected, expected in (((), [False, False]), (("example-owner/house",), [True, False])):
            with self.subTest(connected=connected):
                self.assertEqual([item["linked"] for item in self.listing(connected)["repositories"]], expected)

    def test_two_origin_urls_give_no_origin(self):
        folder = work_tree(self.share / "house", "https://github.com/example-owner/house.git")
        git(folder, "config", "--add", "remote.origin.url", "https://github.com/example-owner/other.git")
        item = self.listing()["repositories"][0]
        self.assertEqual((item["origin_host"], item["origin_repository"], item["linked"]), (None, None, False))

    def test_an_include_is_not_followed(self):
        """The listing reads the folder's own settings file only, as Link's settings check does."""
        folder = work_tree(self.share / "house")
        extra = self.share / "extra.cfg"
        extra.write_text('[remote "origin"]\n\turl = https://github.com/example-owner/house.git\n')
        git(folder, "config", "include.path", str(extra))
        self.assertIsNone(self.listing()["repositories"][0]["origin_repository"])

    def test_the_result_and_the_scan_are_capped(self):
        for index in range(4):
            work_tree(self.share / f"repo{index}")
        original = (github_local.MAX_RESULTS, github_local.MAX_ENTRIES)
        self.addCleanup(lambda: (setattr(github_local, "MAX_RESULTS", original[0]),
                                 setattr(github_local, "MAX_ENTRIES", original[1])))
        github_local.MAX_RESULTS = 2
        listing = self.listing()
        self.assertEqual(len(listing["repositories"]), 2)
        self.assertTrue(listing["more"])
        github_local.MAX_RESULTS, github_local.MAX_ENTRIES = 100, 3
        self.assertEqual(len(self.listing()["repositories"]), 3)

    def test_a_missing_root_gives_an_empty_list(self):
        roots = [(self.share / "absent", ())]
        self.assertEqual(list_local(roots, (), ENV), {"repositories": [], "more": False})


# Stands in for the push guard: its check is clean at once, and its push, a child process as in the real guard, ends
# only when the file `go` is there. The child then writes `late`; a stopped one never does.
SLOW_GUARD = """
import subprocess, sys

FOLDER = {folder!r}
CHILD = '''
import pathlib, sys, time
folder = pathlib.Path(sys.argv[1])
(folder / "started").touch()
end = time.monotonic() + 60
while not (folder / "go").exists() and time.monotonic() < end:
    time.sleep(0.05)
(folder / "late").touch()
'''


def hook_lines(repo, remote, refs):
    return [], refs


def pushed_ranges(repo, remote, lines):
    return [], [], []


if __name__ == "__main__":
    subprocess.run([sys.executable, "-I", "-c", CHILD, FOLDER])
"""


class SlowPushTests(GitRunnerCase):
    def test_a_push_past_a_limit_is_stopped_whole_and_its_result_is_not_known(self):
        """Either limit ends it: the one of a single step, and the one the check and the push share."""
        reported = []
        self.runner.pushed = lambda name, accepted: reported.append((name, accepted))
        for limit in ("GIT_TIMEOUT_SECONDS", "PUSH_SECONDS"):
            with self.subTest(limit=limit):
                folder = Path(self.temp.name) / limit
                folder.mkdir()
                guard = folder / "push_guard.py"
                guard.write_text(SLOW_GUARD.format(folder=str(folder)))
                self.runner.guard = str(guard)
                with patch.object(github_runner, limit, 5):
                    result = self.runner.push(str(self.repo))
                (folder / "go").touch()
                time.sleep(1)  # a child that still runs sees `go` within a twentieth of this
                self.assertTrue((folder / "started").exists(), "the push did not start")
                self.assertFalse((folder / "late").exists(), "the push went on after the answer")
                self.assertFalse(result["ok"])
                self.assertIn("not known", result["text"])
                self.assertIn("Fetch", result["text"])
        self.assertEqual(reported, [])

    def test_the_check_and_the_push_end_before_the_default_stall_limit(self):
        config = (Path(github_runner.__file__).parent / "config.yaml").read_text(encoding="utf-8")
        stall = int(config.split("task_stall_seconds:", 1)[1].split(None, 1)[0])
        last_look = 30  # the settings are read once more after the push
        self.assertLess(github_runner.PUSH_SECONDS + last_look, stall)


class NamedRepositoryTests(GitRunnerCase):
    """A push goes to the repository that its permission card names, or nowhere."""

    connect_app = ServiceCase.connect_app

    def setUp(self):
        super().setUp()
        ServiceCase.setUp(self)
        self.connect_app()
        self.service.runner = self.runner
        self.runner.connected = lambda: [REPO, OTHER]

    def push(self, repository):
        return self.service.answer(json.dumps({"operation": "push", "thread_id": THREAD, "arguments": {
            "path": str(self.repo), "repository": repository, "branch": "main"}}).encode())

    def pushed(self):
        return bool(author_git(self.remote, "for-each-ref", "refs/heads/main").stdout.strip())

    def test_only_the_origin_can_be_named(self):
        for repository, taken in ((OTHER, False), ("example-owner/unknown", False), (REPO, True)):
            with self.subTest(repository=repository):
                answer = self.push(repository)
                self.assertEqual((answer["ok"], self.pushed()), (taken, taken), answer["text"])

    def test_an_origin_that_changes_after_the_check_gets_no_push(self):
        origins = [REPO, OTHER]  # at the check, and at the push itself

        def origin_repository(runner, _repo):
            """As the real one: an origin that the runner may not use is refused."""
            name = origins.pop(0)
            if name not in runner.connected():
                raise github_runner.GitHubError("The origin remote is not one of the connected GitHub repositories.")
            return name

        with patch.object(type(self.runner), "origin_repository", origin_repository):
            answer = self.push(REPO)
        self.assertEqual((answer["ok"], self.pushed(), origins), (False, False, []), answer["text"])


class RefusalWordsTests(GitRunnerCase):
    def test_the_advice_of_a_refused_push_is_the_one_that_helps(self):
        first = author_git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.repo / "door.pem").write_text("synthetic\n")
        author_git(self.repo, "add", "door.pem")
        author_git(self.repo, "commit", "-q", "-m", "add a file")
        author_git(self.repo, "rm", "-q", "door.pem")
        author_git(self.repo, "commit", "-q", "-m", "remove it again")
        refused = self.runner.push(str(self.repo))  # the file is gone, and an earlier commit still holds it
        self.assertFalse(refused["ok"])
        self.assertIn("door.pem", refused["text"])
        self.assertIn("commits that were not pushed yet", refused["text"])
        author_git(self.repo, "reset", "-q", "--soft", first)  # what the advice says
        author_git(self.repo, "commit", "-q", "--allow-empty", "-m", "without the file")
        taken = self.runner.push(str(self.repo))
        self.assertTrue(taken["ok"], taken["text"])

    def test_the_guide_names_the_files_that_cannot_be_pushed(self):
        guide = (Path(github_runner.__file__).parent / "DOCS.md").read_text(encoding="utf-8")
        section = guide.split("## Connect GitHub", 1)[1].split("\n## ", 1)[0]
        cases = (
            # the name in the guide, a path with it
            ("secrets.yaml", "secrets.yaml"), (".storage/", ".storage/example"), (".key", "door.key"),
            (".pem", "door.pem"), (".p12", "door.p12"), (".pfx", "door.pfx"), ("id_rsa", "id_rsa"),
            ("id_ed25519", "id_ed25519"), ("id_ecdsa", "id_ecdsa"), (".env", ".env"),
            (".git-credentials", ".git-credentials"), (".credentials.json", ".credentials.json"),
            (".claudecode/", ".claudecode/example"), (".tar", "copy.tar"), (".tar.gz", "copy.tar.gz"), (".db", "house.db"),
        )
        for name, path in cases:
            with self.subTest(name=name):
                self.assertIn(f"`{name}`", section)
                self.assertTrue(any(rule.search(path) for rule in push_guard.FORBIDDEN_PATHS))
        self.assertTrue(any(rule.search("emergency kit.txt") for rule in push_guard.FORBIDDEN_PATHS))

    def test_a_refusal_names_the_card_where_the_page_has_it(self):
        runner = github_runner.GitRunner(lambda: None, lambda: [REPO], config_root=self.config, share_root=self.share)

        def refusal(call, *args):
            with self.assertRaises(github_runner.GitHubError) as refused:
                call(*args)
            return str(refused.exception)

        texts = {"not connected": refusal(runner.connected_name, OTHER)}
        git(self.repo, "remote", "set-url", "origin", f"https://github.com/{OTHER}.git")
        texts["another origin"] = refusal(runner.prepare, str(self.repo))
        git(self.repo, "remote", "remove", "origin")
        texts["no origin"] = refusal(runner.prepare, str(self.repo))
        git(self.repo, "config", "core.pager", "cat")
        texts["a setting"] = refusal(runner.prepare, str(self.repo))
        for case, text in texts.items():
            with self.subTest(case=case):
                self.assertIn("Settings > Accounts and connections > GitHub", text)
        # The card has no control for the three options, so their refusal does not send anyone to Settings.
        for option in github_options.OPTIONS:
            with self.subTest(option=option):
                text = github_options.refusal(option, {}, "app", [REPO])
                self.assertIn("off", text)
                self.assertNotIn("Settings", text)


class FetchRuleTests(GitRunnerCase):
    def test_a_fetch_writes_only_below_the_remote_branches_and_keeps_local_ones(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])  # the remote has main, and not the branch `mine`
        git(self.repo, "branch", "mine")
        cases = (
            # fetch rule, taken
            ("+refs/heads/*:refs/heads/*", False),
            ("+refs/*:refs/*", False),
            ("refs/heads/main:mine", False),
            ("+refs/heads/*:refs/remotes/originals/*", False),
            ("+refs/tags/*:refs/tags/*", False),
            ("+refs/heads/*:refs/remotes/origin/*", True),
            ("+refs/heads/main:refs/remotes/origin/main", True),
            ("refs/heads/main", True),  # no target: it writes no ref
        )
        for rule, taken in cases:
            with self.subTest(rule=rule):
                git(self.repo, "config", "--replace-all", "remote.origin.fetch", rule)
                if taken:
                    result = self.runner.fetch(str(self.repo))
                    self.assertTrue(result["ok"], result["text"])
                else:
                    with self.assertRaises(github_runner.GitHubError) as refused:
                        self.runner.fetch(str(self.repo))
                    self.assertIn("remote.origin.fetch", str(refused.exception))
                git(self.repo, "show-ref", "--verify", "refs/heads/mine")  # fails when the branch is gone

    def test_a_second_fetch_rule_is_read_too(self):
        git(self.repo, "config", "--add", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
        with self.assertRaises(github_runner.GitHubError):
            self.runner.fetch(str(self.repo))


if __name__ == "__main__":
    unittest.main()
