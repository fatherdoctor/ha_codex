"""The clone link, the socket operations and the guard rows, cut from test_github_access.py.

The helpers, fakes and base classes stay in test_github_access.py; this file takes what it needs from it, so that
no test runs twice. Every token, code and account here is invented; no test reaches GitHub.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, KIT_GUARD_SHA256, OTHER, REPO, THREAD, WORKER, GitRunnerCase, Response, ServiceCase, app_answers,
    git, repo_item, words,
)

import github_access as gh  # noqa: E402
import github_mcp  # noqa: E402
import github_runner  # noqa: E402


class CloneLinkTests(GitRunnerCase):
    def published(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")

    def test_clone_goes_to_share_by_default_with_a_plain_origin_and_no_hooks(self):
        self.published()
        result = self.runner.clone(REPO)
        self.assertTrue(result["ok"], result["text"])
        target = self.share / "house"
        self.assertEqual(result["path"], str(target.resolve()))
        self.assertEqual((target / "README.md").read_text(), "house\n")
        config = (target / ".git" / "config").read_text()
        self.assertIn(f"url = https://github.com/{REPO}.git", config)
        self.assertNotIn(APP_TOKEN, config)
        self.assertNotIn("helper", config)
        hooks = target / ".git" / "hooks"
        self.assertEqual(list(hooks.glob("*")) if hooks.exists() else [], [])
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        self.assertEqual(real.prepare(str(target))[1], REPO)

    def test_clone_into_a_named_folder_under_share(self):
        self.published()
        for folder in ("copy_a", "copy.b", "_c"):
            with self.subTest(folder=folder):
                result = self.runner.clone(REPO, folder)
                self.assertTrue(result["ok"], result["text"])
                self.assertTrue((self.share / folder / "README.md").exists())

    def test_clone_refuses_bad_names_existing_folders_elsewhere_and_other_repositories(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (self.share / "HomeAssistant").mkdir()
        (self.share / "escape").symlink_to(outside)
        (self.share / "taken").mkdir()
        for repository, folder in ((REPO, ".."), (REPO, "a/b"), (REPO, ".hidden"), (REPO, "a..b"), (REPO, "-x"),
                                   (REPO, "taken"), (OTHER, "new"), ("+example-owner/house", "new"),
                                   (REPO, "/etc/x"), (REPO, f"{outside}/x"), (REPO, f"{self.share}/x"),
                                   (REPO, f"{self.config}/x"), (REPO, "HomeAssistant"), (REPO, "escape"), (REPO, 7)):
            with self.subTest(repository=repository, folder=folder), self.assertRaises(gh.GitHubError):
                self.runner.clone(repository, folder)
        self.assertEqual(list(outside.iterdir()), [])

    def publish(self, *names):
        """Commit these files and put main on the stand-in for GitHub."""
        git(self.repo, "add", *names)
        git(self.repo, "commit", "-q", "-m", "more files")
        git(self.repo, "push", "-q", self.remote.as_uri(), "HEAD:refs/heads/main")
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")

    def hidden_folder(self):
        folder = Path(self.temp.name) / "hidden"
        folder.mkdir()
        self.runner.scratch = lambda: folder
        return folder

    def test_a_setting_in_the_target_folder_has_no_effect_while_a_clone_runs(self):
        self.published()
        target, hidden = self.share / "house", self.hidden_folder()
        real_run = github_runner.run_group
        reads = []

        def run(args, env, timeout):
            (target / ".git").mkdir(parents=True)
            (target / ".git" / "config").write_text("[user]\n\tname = target\n")
            (target / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
            (target / ".git" / "objects").mkdir()
            (target / ".git" / "refs").mkdir()
            result = real_run(args, env, timeout)
            clone = Path(args[2]) / args[-1]
            self.assertTrue(clone.is_relative_to(hidden))
            read_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(hidden),
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            for folder in (clone, target):
                reads.append(subprocess.run(["git", "-C", str(folder), "config", "user.name"],
                                            env=read_env, capture_output=True, text=True).stdout.strip())
            shutil.rmtree(target)
            return result

        with patch.object(github_runner, "run_group", side_effect=run):
            result = self.runner.clone(REPO)
        self.assertTrue(result["ok"], result["text"])
        self.assertEqual(reads, ["", "target"])
        self.assertEqual((target / "README.md").read_text(), "house\n")
        self.assertNotIn("name = target", (target / ".git" / "config").read_text())

    def test_a_clone_arrives_complete_or_leaves_nothing(self):
        script = self.repo / "run.sh"
        script.write_text("exit 0\n")
        script.chmod(0o755)
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "first.md").symlink_to("../README.md")
        self.publish("run.sh", "docs")
        target, hidden = self.share / "house", self.hidden_folder()
        (hidden / "transfer-left").mkdir()  # by a worker that was stopped
        broken, real_rename, real_copy = OSError(errno.EIO, "synthetic error"), os.rename, shutil.copyfileobj

        def across(source, dest):  # /share is another mount than the worker's folder
            if hidden.resolve() in Path(source).parents:
                raise OSError(errno.EXDEV, "another mount")
            real_rename(source, dest)

        def last_step_fails(source, dest):
            if hidden.resolve() not in Path(source).parents:
                raise broken
            across(source, dest)

        def copy_fails_late(source, dest):
            real_copy(source, dest)
            raise broken

        def a_user_makes_the_target(source, dest):
            self.assertFalse((target / ".git").exists(), "an unfinished clone is at the target")
            target.mkdir(exist_ok=True)
            (target / "notes.txt").write_text("notes\n")
            real_copy(source, dest)

        def target_before_move(source, dest):
            target.mkdir(exist_ok=True)
            (target / "notes.txt").write_text("notes\n")
            real_rename(source, dest)

        for name, rename, copy, arrives, stays in (
                ("same mount", real_rename, real_copy, True, []),
                ("another mount", across, real_copy, True, []),
                ("the move fails", broken, real_copy, False, []),
                ("the copy fails", across, copy_fails_late, False, []),
                ("the finished copy cannot be renamed", last_step_fails, real_copy, False, []),
                ("the target is made during the copy", across, a_user_makes_the_target, False, ["house"]),
                ("the target is made at the move", target_before_move, real_copy, False, ["house"])):
            with self.subTest(name=name), patch.object(os, "rename", side_effect=rename), \
                    patch.object(shutil, "copyfileobj", side_effect=copy):
                if arrives:
                    result = self.runner.clone(REPO)
                    self.assertTrue(result["ok"], result["text"])
                    self.assertEqual([path.name for path in self.share.iterdir()], ["house"])
                    self.assertEqual(target.stat().st_mode & 0o777, self.repo.stat().st_mode & 0o777)
                    self.assertEqual(git(target, "status", "--porcelain").stdout, "")
                    self.assertTrue((target / "run.sh").stat().st_mode & 0o100)
                    self.assertEqual(os.readlink(target / "docs" / "first.md"), "../README.md")
                    git(target, "fsck", "--strict")
                    shutil.rmtree(target)
                else:
                    with self.assertRaises(gh.GitHubError):
                        self.runner.clone(REPO)
                    self.assertEqual([path.name for path in self.share.iterdir()], stays)
                    if stays:  # what a user made there is not changed
                        self.assertEqual([path.name for path in target.iterdir()], ["notes.txt"])
                        shutil.rmtree(target)
                self.assertEqual(list(hidden.iterdir()), [])

    def test_link_sets_origin_and_writes_no_credential(self):
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO, OTHER], config_root=self.config, share_root=self.share)
        git(self.repo, "remote", "remove", "origin")
        result = real.link(OTHER, str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertEqual(git(self.repo, "remote", "get-url", "origin").stdout.strip(), f"https://github.com/{OTHER}.git")
        self.assertTrue(real.link(REPO, str(self.repo))["ok"])
        self.assertEqual(real.prepare(str(self.repo))[1], REPO)
        config = (self.repo / ".git" / "config").read_text()
        self.assertNotIn(APP_TOKEN, config)
        self.assertNotIn("helper", config)

    def test_link_works_under_share(self):
        local = self.share / "notes"
        local.mkdir()
        git(local, "init", "-q", "-b", "main")
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        self.assertTrue(real.link(REPO, str(local))["ok"])
        self.assertEqual(real.prepare(str(local))[1], REPO)

    def test_link_keeps_the_allowlist_and_refuses_protected_and_escaping_paths(self):
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        git(self.repo, "config", "core.fsmonitor", "touch marker")
        with self.assertRaises(gh.GitHubError):
            real.link(REPO, str(self.repo))
        git(self.repo, "config", "--unset", "core.fsmonitor")
        house = self.share / "HomeAssistant"
        house.mkdir()
        git(house, "init", "-q")
        outside = Path(self.temp.name) / "outside_repo"
        outside.mkdir()
        git(outside, "init", "-q")
        (self.share / "through_link").symlink_to(outside)
        before = (house / ".git" / "config").read_text()
        for repository, path in (("example-owner/other", str(self.repo)), (REPO, "/tmp"), ("../x", str(self.repo)),
                                 (REPO, str(house)), (REPO, str(self.share / "through_link")), (REPO, str(outside))):
            with self.subTest(repository=repository, path=path), self.assertRaises(gh.GitHubError):
                real.link(repository, path)
        self.assertEqual((house / ".git" / "config").read_text(), before)
        self.assertNotIn("github.com", (outside / ".git" / "config").read_text())


class DispatchTests(ServiceCase):
    def payload(self, operation, thread=THREAD, **arguments):
        return {"operation": operation, "arguments": arguments, "thread_id": thread}

    def test_a_wrong_or_unbound_thread_id_is_refused(self):
        self.connect_app()
        for thread in ("", "99999999-2222-4333-8444-555555555555", "abcdefab-2222-4333-8444-555555555555".upper(),
                       "\u05e9\u05dc\u05d5\u05dd", ["x"], None, 7):
            with self.subTest(thread=thread):
                answer = self.service.answer(json.dumps(self.payload("repos", thread=thread)).encode())
                self.assertFalse(answer["ok"])
                self.assertIn("ended", answer["text"])

    def test_a_request_with_a_capability_key_or_without_a_thread_id_is_refused(self):
        self.connect_app()
        base = self.payload("repos")
        for payload in ({**base, "capability": "x"}, {key: value for key, value in base.items() if key != "thread_id"},
                        {"operation": "repos", "arguments": {}, "capability": THREAD}):
            with self.subTest(payload=payload):
                answer = self.service.answer(json.dumps(payload).encode())
                self.assertFalse(answer["ok"])
                self.assertIn("thread_id", answer["text"])

    def test_every_operation_reaches_the_runner_in_a_read_only_chat(self):
        """0.3.6: the GitHub read-only limit is gone; Read only is Codex's read-only sandbox only."""
        self.connect_app()
        calls = []

        class Runner:
            def fetch(self, path):
                calls.append(("fetch", path))
                return gh.reply(True, "fetched")

            def pull(self, path, branch=None):
                calls.append(("pull", path))
                return gh.reply(True, "pulled")

            def push(self, path, branch=None):
                calls.append(("push", path))
                return gh.reply(True, "pushed")

        self.service.runner = Runner()
        self.assertFalse(hasattr(self.service, "read_only"))
        for operation in ("fetch", "pull", "push"):
            answer = self.service.answer(json.dumps(self.payload(operation, path="/homeassistant")).encode())
            self.assertTrue(answer["ok"], answer)
        self.assertEqual(calls, [("fetch", "/homeassistant"), ("pull", "/homeassistant"), ("push", "/homeassistant")])

    def test_no_reply_ever_holds_the_token(self):
        """F9: the socket has no operation that returns the credential."""
        self.connect_app()
        replies = [self.service.answer(json.dumps(self.payload(op, **args)).encode()) for op, args in (
            ("repos", {}), ("fetch", {"path": "/nowhere"}), ("push", {"path": "/homeassistant", "branch": "+main"}),
            ("token", {}), ("credential", {}), ("repos", {"path": "x"}))]
        replies.append(self.service.answer(b"not json"))
        self.assertNotIn(APP_TOKEN, json.dumps(replies))
        self.assertNotIn(APP_TOKEN, json.dumps(self.service.status()))

    def test_not_connected_is_one_plain_sentence(self):
        answer = self.service.answer(json.dumps(self.payload("repos")).encode())
        self.assertEqual(answer, {"ok": False, "text": "GitHub is not connected on this box; the owner connects it "
                                                       "on the add-on page."})

    def test_the_mcp_tool_schema_is_closed_and_bounded(self):
        operations = {}
        for tool in github_mcp.TOOLS:
            schema = tool["inputSchema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertTrue(all("maxLength" in value for key, value in schema["properties"].items() if key != "operation"))
            operations[tool["name"]] = set(schema["properties"].get("operation", {"enum": ["push"]})["enum"])
        # Each operation is in one tool: the ones that send something to GitHub are not in github_git.
        self.assertEqual(operations, {"github_git": set(gh.OPERATIONS) - {"push", *gh.WRITES}, "github_push": {"push"},
                                      "github_write": set(gh.WRITES)})


class OneLostRepositoryTests(GitRunnerCase):
    """A repository that goes away changes its own line; a pull in another one still works."""

    def setUp(self):
        super().setUp()
        ServiceCase.setUp(self)

    def test_the_others_go_on(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])  # something to pull
        self.http.gets = app_answers(repos=(REPO, OTHER))
        self.service._complete_app(APP_TOKEN)
        for name in (REPO, OTHER):
            self.service.pick(name)
            self.service.remember_working(name)
        self.service.runner = self.runner
        checked = gh.GitRunner(lambda: APP_TOKEN, self.service.connected_repositories, config_root=self.config,
                               share_root=self.share)
        read_only = app_answers(repos=(REPO, OTHER))
        read_only[gh.API + "/user/installations/7/repositories"] = Response(200, {"repositories": [
            repo_item(REPO), repo_item(OTHER, push=False)]})
        self.events.clear()
        for answers, missing in ((app_answers(repos=(REPO,)), [OTHER]), (read_only, [])):
            with self.subTest(missing=missing):
                self.http.gets = answers
                status = self.service.check()
                self.assertEqual((status["state"], status["missing"]), ("ok", missing))
                self.assertTrue(status["can_accept"])
                self.assertEqual(status["usable_repositories"], [REPO])
                self.assertEqual(checked.prepare(str(self.repo))[1], REPO)  # the origin check
                result = self.service.dispatch({"operation": "pull", "arguments": {"path": str(self.repo)},
                                                "thread_id": THREAD})
                self.assertTrue(result["ok"], result["text"])
                with self.assertRaises(gh.GitHubError):
                    checked.connected_name(OTHER)
        self.assertEqual(words(status), {REPO: "Read and write", OTHER: "Read only"})
        self.assertEqual((self.events, self.notices), ([], []))
        self.assertFalse(self.service.accept()["can_accept"])
        # The last one lost: now the whole sign-in needs attention.
        self.http.gets = app_answers(repos=(OTHER,), push=False)
        self.assertEqual(self.service.check()["state"], "access_changed")
        self.assertEqual(len(self.notices), 1)
        self.assertFalse(self.service.can_work())


class GuardRowsTests(unittest.TestCase):
    """The text checks name the folder too; the mask in codex-bwrap is the one that holds."""


    def test_the_backup_leaves_the_github_folder_out(self):
        """The sign-in folder below the data folder is not in the backup; the app's own folder and its skills are."""
        lines = (WORKER / "config.yaml").read_text().split("backup_exclude:\n", 1)[1].splitlines()
        exclusions = [line.split("- ", 1)[1].strip('"') for line in lines[:lines.index(next(
            line for line in lines if not line.startswith("  - ")))]]
        self.assertIn("data/*/github", exclusions)
        # The same folder in the other form, for the Supervisor that matches the path inside the archive.
        self.assertIn("data/github", exclusions)
        # The Supervisor matches from the right, and does not enter a folder it leaves out; this model takes the whole
        # path on the host. The host part in front is made up; only the part from the app's folders on is the app's.
        data = PurePosixPath("/mnt/data/supervisor/apps/data/local_codex_cli")
        own = PurePosixPath("/mnt/data/supervisor/apps/config/local_codex_cli")

        def left_out(path):
            """True when the Supervisor leaves this path out of the app backup."""
            folders = [folder for folder in (path, *path.parents)
                       if folder.is_relative_to(data) or folder.is_relative_to(own)]
            return any(folder.match(pattern) for folder in folders for pattern in exclusions)

        sign_in = data / "github"
        self.assertTrue(left_out(sign_in), sign_in)
        self.assertTrue(left_out(sign_in / "credential.json"), sign_in)
        self.assertFalse(left_out(data / "github-notes"), data / "github-notes")
        self.assertFalse(left_out(own / "github"), own / "github")
        self.assertFalse(left_out(own / "skills" / "github"), own / "skills" / "github")

    def test_the_bundled_guard_is_the_kit_guard_unchanged(self):
        self.assertEqual(hashlib.sha256((WORKER / "push_guard.py").read_bytes()).hexdigest(), KIT_GUARD_SHA256)

    def test_the_image_installs_the_helper_and_a_read_only_guard(self):
        docker = (WORKER / "Dockerfile").read_text()
        self.assertIn("COPY github_askpass.py /usr/local/bin/codex-github-askpass", docker)
        self.assertIn("COPY push_guard.py /usr/share/ha_codex/push_guard.py", docker)
        self.assertIn("chmod 0444 /usr/share/ha_codex/push_guard.py", docker)
        self.assertIn("COPY github_access.py github_local.py github_options.py github_mcp.py /", docker)


if __name__ == "__main__":
    unittest.main()
