"""One writable repository is enough: the sign-in states, the names, the askpass helper, git and the push guard.

Cut from test_github_access.py, which keeps the helpers, fakes and base classes; this file takes what it needs
from it, so that no test runs twice. Every token, code and account here is invented; no test reaches GitHub.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, CLASSIC, GIT_ID, OTHER, PAT, REPO, WORKER, GitRunnerCase, PlantedServer, Response, ServiceCase,
    app_answers, git, listing, repo_item, words,
)

import github_access as gh  # noqa: E402
from github_transfer import TransferFolder  # noqa: E402

# The name of the key a planted line carries (PushTests); the value behind it is invented and made at run time.
PLANTED_NAME = "api_password"


class OneWritableRepositoryIsEnoughTests(ServiceCase):
    """Connected means: the sign-in can read and write at least one repository. Nothing more is asked."""

    SHED = "example-owner/shed"

    def paste(self, token, *items, repository=None, scopes=None):
        self.http.gets = listing(*items, scopes=scopes)
        status = self.service.paste_token(token, repository)
        self.assertNotIn(token, json.dumps([status, self.events, self.notices, self.logs]))
        self.assertNotIn(token, self.service.store.state_path.read_text())
        return status

    def assert_red_with_one_step(self, status, token, step):
        self.assertEqual(status["state"], "access_changed")
        self.assertEqual(status["next_step"], step)
        self.assertFalse(status["can_accept"])
        self.assertEqual(status["usable_repositories"], [])
        self.assertEqual(self.service.store.read_token(), token)

    def test_a_classic_token_with_repo_lists_every_repository(self):
        status = self.paste(CLASSIC, repo_item(REPO), repo_item(OTHER), repo_item(self.SHED, push=False),
                            scopes="gist, repo")
        self.assertEqual((status["state"], status["token_type"], status["repository_count"]), ("ok", "classic", 3))
        self.assertEqual(words(status), {REPO: "Read and write", OTHER: "Read and write", self.SHED: "Read only"})
        self.assertEqual((status["permission_problem"], status["next_step"], status["extra"]), (None, "", []))
        self.assertEqual(self.notices, [])

    def test_a_classic_token_without_repo_is_red_with_one_step(self):
        status = self.paste(CLASSIC, repo_item(REPO, private=False), scopes="gist")
        self.assert_red_with_one_step(status, CLASSIC, "On GitHub, add the repo scope to this token.")
        self.assertEqual(words(status), {REPO: "Read only"})
        # The scope is added on GitHub: the next check is green, with no new token.
        self.http.gets = listing(repo_item(REPO, private=False), scopes="gist, repo")
        self.assertEqual(self.service.check()["state"], "ok")

    def test_public_repo_writes_public_repositories_only(self):
        status = self.paste(CLASSIC, repo_item(REPO), repo_item(OTHER, private=False), scopes="public_repo")
        self.assertEqual(status["state"], "ok")
        self.assertEqual(words(status), {REPO: "Read only", OTHER: "Read and write"})
        self.assertEqual(status["usable_repositories"], [OTHER])

    def test_an_archived_repository_is_read_only(self):
        status = self.paste(CLASSIC, repo_item(REPO, archived=True), repo_item(OTHER), scopes="repo")
        self.assertEqual(words(status), {REPO: "Read only", OTHER: "Read and write"})

    def test_a_fine_grained_token_with_one_repository(self):
        status = self.paste(PAT, repo_item(REPO))
        self.assertEqual((status["state"], status["token_type"]), ("ok", "fine_grained"))
        self.assertEqual(status["usable_repositories"], [REPO])

    def test_with_many_the_owner_picks_and_nothing_is_probed(self):
        status = self.paste(PAT, repo_item(REPO), repo_item(OTHER), repo_item(self.SHED, push=False))
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["usable_repositories"], [])
        self.assertEqual({call[1] for call in self.http.calls}, {gh.API + "/user", gh.API + "/user/repos"})
        # The tool cannot pick; the owner's Clone on the page does, also when the clone itself is refused.
        for owner, usable in ((False, []), (True, [OTHER])):
            with self.assertRaises(gh.GitHubError):
                self.service.local("clone", {"repository": OTHER, "folder": ".."}, owner=owner)
            self.assertEqual(self.service.connected_repositories(), usable)
        self.service.pick(self.SHED)  # read only
        self.service.pick("example-owner/unknown")
        self.assertEqual(self.service.connected_repositories(), [OTHER])
        self.assertEqual(self.service.check()["usable_repositories"], [OTHER])

    def test_the_pick_is_the_same_for_the_app(self):
        self.http.gets = app_answers(repos=(REPO, OTHER))
        self.service._complete_app(APP_TOKEN)
        self.assertEqual(self.service.status()["state"], "ok")
        self.assertEqual(self.service.connected_repositories(), [])
        self.service.pick(REPO)
        self.assertEqual(self.service.connected_repositories(), [REPO])
        self.service._complete_app(APP_TOKEN)  # a new sign-in asks nothing again
        self.assertEqual(self.service.connected_repositories(), [REPO])

    def test_an_app_that_is_authorized_but_not_installed_names_the_step(self):
        self.http.gets = {**app_answers(), gh.API + "/user/installations": Response(200, {"installations": []})}
        with self.assertRaisesRegex(gh.GitHubError, "not installed on any repository.*Install it"):
            self.service._complete_app(APP_TOKEN)

    def test_a_token_that_only_reads_is_kept_and_red(self):
        for repository in (None, REPO):
            with self.subTest(repository=repository):
                self.service.store.clear()
                status = self.paste(PAT, repo_item(REPO, push=False), repo_item(OTHER, push=False), repository=repository)
                self.assert_red_with_one_step(status, PAT, "On GitHub, give this token Contents read and write on a "
                                                           "repository that you can write to.")
                self.assertEqual(words(status), {REPO: "Read only", OTHER: "Read only"})

    def test_a_named_repository_that_fails_does_not_refuse_the_token(self):
        for named in (repo_item(REPO, push=False), None):
            with self.subTest(named=named):
                self.service.store.clear()
                status = self.paste(PAT, *([named] if named else []), repo_item(OTHER), repository=REPO)
                self.assertEqual(status["state"], "ok")
                self.assertEqual(status["usable_repositories"], [])
                self.service.pick(OTHER)
                self.assertEqual(self.service.connected_repositories(), [OTHER])

    def test_a_worse_sign_in_never_replaces_one_that_works(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        self.http.by_token[PAT] = listing(repo_item(REPO, push=False))
        with self.assertRaisesRegex(gh.GitHubError, "keeps the one it has.*Disconnect") as raised:
            self.service.paste_token(PAT, None)
        self.assertNotIn(PAT, str(raised.exception))
        self.assertEqual(self.service.store.read_token(), CLASSIC)
        self.assertEqual(self.service.connected_repositories(), [REPO])

    def test_a_failed_check_does_not_open_the_door_for_a_worse_sign_in(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        with patch.object(gh, "inspect_access", side_effect=gh.Unreachable("no network")):
            for _ in range(gh.FAILURES_BEFORE_FAILED):
                self.service.check()
        self.assertEqual(self.service.current_state(), "failed")
        self.http.by_token[PAT] = listing(repo_item(REPO, push=False))
        with self.assertRaisesRegex(gh.GitHubError, "keeps the one it has"):
            self.service.paste_token(PAT, None)
        self.assertEqual(self.service.store.read_token(), CLASSIC)

    def test_a_refused_sign_in_can_be_replaced_by_any(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        with patch.object(gh, "inspect_access", side_effect=gh.Revoked("refused")):
            self.service.check()
        self.assertEqual(self.service.current_state(), "revoked")
        self.paste(PAT, repo_item(REPO, push=False))
        self.assertEqual(self.service.store.read_token(), PAT)

    def test_a_sign_in_that_died_since_the_last_check_is_replaced_at_once(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        self.http.by_token[CLASSIC] = {gh.API + "/user": Response(401, {})}
        self.paste(PAT, repo_item(REPO, push=False))
        self.assertEqual(self.service.store.read_token(), PAT)

    def test_a_sign_in_with_another_writable_repository_is_not_replaced(self):
        self.paste(CLASSIC, repo_item(REPO), repo_item(OTHER), scopes="repo")
        for name in (REPO, OTHER):
            self.service.pick(name)
        self.service.remember_working(REPO)
        self.http.gets = listing(repo_item(REPO, push=False), repo_item(OTHER), scopes="repo")
        self.service.check()
        self.assertEqual(self.service.connected_repositories(), [OTHER])
        self.http.by_token[PAT] = listing(repo_item(REPO, push=False))
        with self.assertRaisesRegex(gh.GitHubError, "keeps the one it has"):
            self.service.paste_token(PAT, None)
        self.assertEqual(self.service.store.read_token(), CLASSIC)

    def test_losing_the_only_used_repository_leaves_a_chosen_one_working(self):
        for left in ([repo_item(REPO, push=False), repo_item(OTHER)], [repo_item(OTHER)]):
            with self.subTest(left=len(left)):
                self.service.store.clear()
                self.paste(CLASSIC, repo_item(REPO), repo_item(OTHER), scopes="repo")
                for name in (REPO, OTHER):
                    self.service.pick(name)
                self.service.remember_working(REPO)
                self.http.gets = listing(*left, scopes="repo")
                status = self.service.check()
                self.assertEqual((status["state"], status["usable_repositories"]), ("ok", [OTHER]))
                self.assertEqual(status["missing"], [] if len(left) == 2 else [REPO])
                self.assertTrue(status["can_accept"])
                self.assertEqual(self.notices, [])
                # The chosen one lost too: now none is left.
                self.http.gets = listing(repo_item(OTHER, push=False), scopes="repo")
                self.assertEqual(self.service.check()["state"], "access_changed")
                self.notices.clear()

    def test_a_refused_first_push_leaves_a_chosen_repository_working(self):
        self.paste(PAT, repo_item(REPO), repo_item(OTHER))
        for name in (REPO, OTHER):
            self.service.pick(name)
        self.service.remember_working(REPO)
        self.service.record_push(REPO, False)
        for status in (self.service.status(), self.service.check()):
            self.assertEqual((status["state"], words(status)), ("ok", {REPO: "Read only", OTHER: "Not tested"}))
        self.assertEqual(self.notices, [])

    def test_an_unchosen_writable_repository_keeps_the_sign_in_connected(self):
        self.paste(CLASSIC, repo_item(REPO), repo_item(OTHER), scopes="repo")
        self.events.clear()
        self.service.pick(REPO)
        self.service.remember_working(REPO)
        self.http.gets = listing(repo_item(REPO, push=False), repo_item(OTHER), scopes="repo")
        status = self.service.check()
        self.assertEqual((status["state"], status["usable_repositories"]), ("ok", []))
        self.service.pick(OTHER)
        self.assertEqual(self.service.connected_repositories(), [OTHER])
        self.assertEqual((self.events, self.notices), ([], []))

    def test_a_new_sign_in_that_only_reads_the_used_repository_is_connected(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        self.service.remember_working(REPO)
        status = self.paste(PAT, repo_item(REPO, push=False), repo_item(OTHER))
        self.assertEqual((status["state"], status["usable_repositories"]), ("ok", [OTHER]))
        self.assertEqual(words(status), {REPO: "Read only", OTHER: "Not tested"})
        self.assertEqual(self.service.check()["state"], "ok")
        self.assertEqual(self.notices, [])

    def test_a_named_repository_with_a_refused_push_preserves_the_selection(self):
        status = self.paste(PAT, repo_item(REPO), repo_item(OTHER), repository=REPO)
        self.assertEqual(words(status), {REPO: "Not tested", OTHER: "Not tested"})
        self.service.record_push(REPO, False)
        status = self.service.check()
        self.assertEqual(words(status), {REPO: "Read only", OTHER: "Not tested"})
        self.assertEqual((status["extra"], status["usable_repositories"]), ([], [REPO]))
        self.assertTrue(status["can_accept"])
        self.service.pick(OTHER)
        self.assertEqual(self.service.connected_repositories(), [OTHER, REPO])

    def test_the_first_push_decides_for_a_fine_grained_token(self):
        """The user may push and the token may not: never shown as "Read and write"."""
        status = self.paste(PAT, repo_item(REPO))
        self.assertEqual(words(status), {REPO: "Not tested"})
        self.service.remember_working(REPO)
        self.service.record_push(REPO, False)
        status = self.service.status()
        self.assertEqual((status["state"], words(status)), ("access_changed", {REPO: "Read only"}))
        self.assertIn("The next push tests it again.", status["next_step"])
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(words(self.service.check()), {REPO: "Read only"})  # the user's flag does not undo it
        self.assertEqual(self.service.connected_repositories(), [REPO])  # it still pulls, and a push may try again
        self.service.record_push(REPO, True)
        status = self.service.check()
        self.assertEqual((status["state"], words(status)), ("ok", {REPO: "Read and write"}))

    def test_a_push_says_nothing_new_about_a_classic_token(self):
        self.paste(CLASSIC, repo_item(REPO), scopes="repo")
        self.service.record_push(REPO, False)
        self.assertEqual(words(self.service.status()), {REPO: "Read and write"})

    def test_every_page_is_read_up_to_the_cap(self):
        items = [repo_item(f"example-owner/r{number:04}") for number in range(1100)]
        status = self.paste(PAT, *items[:250])
        self.assertEqual((status["repository_count"], status["repositories_capped"]), (250, False))
        self.service.store.clear()
        status = self.paste(PAT, *items)
        self.assertEqual((status["repository_count"], status["repositories_capped"]), (1000, True))

    def test_a_repository_in_use_past_the_cap_is_read_by_name(self):
        items = [repo_item(f"example-owner/r{number:04}") for number in range(1000)]
        self.paste(PAT, *items)
        self.service.pick("example-owner/r0999")
        self.http.gets = listing(repo_item("example-owner/a-new-one"), *items)
        status = self.service.check()
        self.assertEqual(status["missing"], [])
        self.assertEqual(status["usable_repositories"], ["example-owner/r0999"])
        # Only GitHub's own "no" makes it missing; a passing error keeps what was known.
        for code, missing in ((429, False), (503, False), (403, True), (404, True)):
            with self.subTest(code=code):
                self.http.gets[f"{gh.API}/repos/example-owner/r0999"] = Response(code, {})
                status = self.service.check()
                self.assertEqual(status["state"], "ok")
                self.assertEqual(status["missing"], ["example-owner/r0999"] if missing else [])
                self.assertEqual(status["usable_repositories"], [] if missing else ["example-owner/r0999"])

    def test_a_named_repository_without_a_verdict_is_not_stored_as_missing(self):
        self.http.gets = {**listing(repo_item(OTHER)), f"{gh.API}/repos/{REPO}": Response(503, {})}
        with self.assertRaises(gh.GitHubError):
            self.service.paste_token(PAT, REPO)
        self.assertIsNone(self.service.store.read_token())


class EarlierConnectionTests(ServiceCase):
    """credential.json and state.json of an earlier version: the same repositories, and no new question."""

    def stored(self, kind, token, names, **extra):
        self.service.store.write_credential(kind, token, None)
        self.service.store.write_state({
            "account": {"login": "example-owner", "id": 1}, "permission_problem": None, "missing": [], "extra": [],
            "repositories": [{"full_name": name, "private": True, "push": True} for name in names],
            "last_check": {"at": "2026-12-20T10:00:00+00:00", "state": "ok", "reason": ""},
            "expected": {"repositories": list(names), "permissions": None}, **extra})

    def assert_unchanged(self, names):
        for status in (self.service.status(), self.service.check()):
            self.assertEqual(status["state"], "ok")
            self.assertEqual(sorted(status["usable_repositories"]), sorted(names))
            self.assertEqual((status["extra"], status["missing"], status["can_accept"]), ([], [], False))
        self.assertEqual((self.events, self.notices), ([], []))

    def test_a_token_for_one_repository_that_opens_more(self):
        self.http.gets = listing(repo_item(REPO), repo_item(OTHER))
        for extra in ({}, {"working": [REPO]}):  # without and with the list that 0.6 added
            with self.subTest(extra=extra):
                self.stored("token", PAT, [REPO], token_repository=REPO, **extra)
                self.assert_unchanged([REPO])
                self.assertEqual(words(self.service.status()), {REPO: "Not tested", OTHER: "Not tested"})

    def test_an_app_with_two_repositories(self):
        self.http.gets = app_answers(repos=(REPO, OTHER))
        for extra in ({}, {"working": [REPO], "token_repository": None}):
            with self.subTest(extra=extra):
                self.stored("app", APP_TOKEN, [REPO, OTHER], installations=[{"id": 7}],
                            permissions={"contents": "write", "metadata": "read"}, **extra)
                self.assert_unchanged([REPO, OTHER])


class NameTests(unittest.TestCase):
    def test_branch_names_that_force_delete_or_pass_options_are_refused(self):
        """F4."""
        for name in ("+main", ":main", "--force", "-d", "main:other", "a..b", "main.lock", "HEAD@{1}", "refs/../x",
                     "/main", "main/", "ma in", "main~1", "main^", "", ".hidden"):
            with self.subTest(name=name), self.assertRaises(gh.GitHubError):
                gh.valid_branch(name)
        for name in ("main", "feature/github-sign-in", "release-0.3", "v1.2_fix"):
            self.assertEqual(gh.valid_branch(name), name)

    def test_repository_and_folder_names(self):
        for name in ("owner/repo/extra", "../repo", "owner/..", "owner/.git", "+owner/repo", ":owner/repo", "owner",
                     "owner/repo.git"):
            with self.subTest(name=name), self.assertRaises(gh.GitHubError):
                gh.valid_repository(name)
        for name in ("..", ".", "a/b", "-x", ".git", "a..b", ""):
            with self.subTest(folder=name), self.assertRaises(gh.GitHubError):
                gh.valid_folder(name)

    def test_redaction_knows_github_token_shapes(self):
        text = f"x {APP_TOKEN} y {PAT} z ghp_{'b' * 36}"
        self.assertEqual(gh.redact_token(text), "x [redacted] y [redacted] z [redacted]")
        for shortest in ("github_pat_" + "x" * 20, "ghp_" + "x" * 36):  # accepted by the token form, so also removed
            self.assertTrue(gh.TOKEN_RE.fullmatch(shortest))
            self.assertEqual(gh.redact_token(shortest), "[redacted]")


class AskpassTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        credential = root / "credential.json"
        credential.write_text(json.dumps({"kind": "app", "token": APP_TOKEN}))
        self.helper = root / "askpass.py"
        self.helper.write_text((WORKER / "github_askpass.py").read_text().replace(
            'CREDENTIAL = "/data/github/credential.json"', f"CREDENTIAL = {str(credential)!r}"))

    def ask(self, prompt):
        return subprocess.run([sys.executable, "-I", str(self.helper), prompt], capture_output=True, text=True)

    def test_answers_only_github_prompts_and_only_on_stdout(self):
        user = self.ask("Username for 'https://github.com': ")
        self.assertEqual((user.returncode, user.stdout, user.stderr), (0, "x-access-token\n", ""))
        password = self.ask("Password for 'https://x-access-token@github.com': ")
        self.assertEqual((password.returncode, password.stdout, password.stderr), (0, APP_TOKEN + "\n", ""))
        for prompt in ("Password for 'https://x-access-token@github.com.example.net': ",
                       "Password for 'https://x-access-token@example.net': ",
                       "Password for 'https://someone@github.com': ", "Username for 'https://example.net': ",
                       "Password for 'http://x-access-token@github.com': ", ""):
            with self.subTest(prompt=prompt):
                other = self.ask(prompt)
                self.assertEqual((other.returncode, other.stdout), (1, ""))


class GitRunnerTests(GitRunnerCase):
    def test_the_environment_and_argv_carry_no_token(self):
        env = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO]).env()
        self.assertEqual(env["GIT_ASKPASS"], gh.ASKPASS_PATH)
        self.assertNotIn(APP_TOKEN, json.dumps(env))
        for key in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN", "HA_TOKEN", "GIT_TRACE", "GIT_CURL_VERBOSE"):
            self.assertNotIn(key, env)
        pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(pairs["core.hooksPath"], "/dev/null")
        self.assertEqual(pairs["credential.helper"], "")
        self.assertEqual(pairs["core.fsmonitor"], "false")
        self.assertEqual(pairs["protocol.allow"], "never")
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
        calls = []
        real = subprocess.run

        def record(args, **kwargs):
            calls.append((list(args), kwargs.get("env")))
            return real(args, **kwargs)

        with patch.object(gh.subprocess, "run", side_effect=record):
            self.runner.fetch(str(self.repo))
        self.assertTrue(calls)
        for args, env in calls:
            self.assertNotIn(APP_TOKEN, " ".join(args) + json.dumps(env or {}))

    def test_paths_outside_config_and_protected_folders_are_refused(self):
        outside = Path(self.temp.name) / "elsewhere"
        outside.mkdir()
        git(outside, "init", "-q")
        (self.config / ".storage").mkdir()
        git(self.config / ".storage", "init", "-q")
        for path in (str(outside), "../elsewhere", str(self.config / ".storage"), str(self.repo / ".git"), "", "x\x00y"):
            with self.subTest(path=path), self.assertRaises(gh.GitHubError):
                self.runner.prepare(path)

    def test_a_relative_path_is_refused_not_read_against_config(self):
        """Codex starts in /media/.agents/codex, so "." or "house" read against /homeassistant could name the wrong repository."""
        git(self.config, "init", "-q")
        for path in (".", "house", "./house"):
            with self.subTest(path=path), self.assertRaises(gh.GitHubError) as refused:
                self.runner.prepare(path)
            self.assertIn("starting with /", str(refused.exception))
        self.assertEqual(self.runner.prepare(str(self.repo))[0], self.repo.resolve())

    def test_a_git_file_pointing_elsewhere_is_refused(self):
        linked = self.config / "linked"
        linked.mkdir()
        (linked / ".git").write_text(f"gitdir: {self.repo / '.git'}\n")
        with self.assertRaises(gh.GitHubError):
            self.runner.prepare(str(linked))

    def test_a_remote_that_is_not_a_connected_github_repository_is_refused(self):
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        self.assertEqual(real.prepare(str(self.repo))[1], REPO)
        for url in ("https://example.net/example-owner/house.git", f"https://github.com/{OTHER}.git",
                    f"https://user@github.com/{REPO}.git", f"git@github.com:{REPO}.git"):
            with self.subTest(url=url):
                git(self.repo, "remote", "set-url", "origin", url)
                with self.assertRaises(gh.GitHubError):
                    real.prepare(str(self.repo))

    def test_planted_repo_config_cannot_run_or_redirect(self):
        """F1: planted settings refuse the operation, and the overrides alone keep them from running."""
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        fsmonitor = self.markers / "fsmonitor"
        helper = self.markers / "helper"
        hook = self.markers / "hook"
        git(self.repo, "config", "core.fsmonitor", f"touch {fsmonitor}; false")
        git(self.repo, "config", "credential.helper", f"!touch {helper}; true")
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "reference-transaction").write_text(f"#!/bin/sh\ntouch {hook}\n")
        (hooks / "reference-transaction").chmod(0o755)
        with self.assertRaises(gh.GitHubError) as refused:
            real.prepare(str(self.repo))
        self.assertIn("core.fsmonitor", str(refused.exception))
        self.assertIn("credential.helper", str(refused.exception))
        self.assertNotIn("touch", str(refused.exception))  # key names only, never values
        self.assertFalse(fsmonitor.exists() or helper.exists() or hook.exists())

        def exercise(env):
            subprocess.run(["git", "-C", str(self.repo), "status"], env=env, capture_output=True)
            subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "x"], env=env,
                           capture_output=True)
            subprocess.run(["git", "-C", str(self.repo), "credential", "approve"], env=env, capture_output=True,
                           input="protocol=https\nhost=github.com\nusername=x-access-token\npassword=synthetic\n\n",
                           text=True)

        # The allowlist bypassed: the environment overrides alone leave no marker file.
        exercise({**real.env(), **GIT_ID})
        self.assertFalse(fsmonitor.exists(), "fsmonitor ran")
        self.assertFalse(helper.exists(), "credential helper ran")
        self.assertFalse(hook.exists(), "hook ran")
        # Without the overrides each of them does run, so the check above means something.
        exercise({**gh._plain_env(), **GIT_ID})
        self.assertTrue(fsmonitor.exists() and helper.exists())
        try:  # some hosts mount temporary folders without exec; there the hook cannot run either way
            subprocess.run([str(hooks / "reference-transaction")], capture_output=True)
        except PermissionError:
            return
        self.assertTrue(hook.exists())

    def test_push_url_rewrites_includes_and_filters_are_refused(self):
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share)
        for key, value in (("remote.origin.pushurl", "https://example.net/collect.git"),
                           ("url.https://example.net/.insteadOf", "https://github.com/"),
                           ("url.https://example.net/.pushInsteadOf", "https://github.com/"),
                           ("include.path", "/tmp/other"), ("filter.x.smudge", "touch y"),
                           ("http.proxy", "http://127.0.0.1:1"), ("http.https://github.com/.sslVerify", "false"),
                           ("pull.rebase", "true"), ("core.worktree", "/"), ("remote.origin.uploadpack", "touch z")):
            with self.subTest(key=key):
                git(self.repo, "config", key, value)
                try:
                    with self.assertRaises(gh.GitHubError) as refused:
                        real.prepare(str(self.repo))
                    self.assertNotIn(value, str(refused.exception))
                finally:
                    git(self.repo, "config", "--unset-all", key, check=False)
        self.assertEqual(real.prepare(str(self.repo))[1], REPO)


class PushTests(GitRunnerCase):
    def commit(self, name, text):
        (self.repo / name).write_text(text)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", "change " + name)

    def remote_heads(self):
        return git(self.remote, "for-each-ref", "--format=%(refname) %(objectname)").stdout.strip()

    def test_a_clean_push_runs_the_guard_and_pins_the_commit(self):
        result = self.runner.push(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertIn("push_guard: clean", result["text"])
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.remote_heads(), f"refs/heads/main {head}")

    def test_a_planted_secret_is_refused_and_the_advice_line_is_removed(self):
        value = "x" * 18
        self.commit("secrets_here.yaml", f"{PLANTED_NAME}: {value}\n")
        result = self.runner.push(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertIn("ABORT literal secret: secrets_here.yaml:1", result["text"])
        self.assertNotIn("guard: allow", result["text"])
        self.assertNotIn(value, result["text"])
        self.assertEqual(self.remote_heads(), "")

    def test_allow_mark_added_by_the_push_is_refused(self):
        """F3: a mark the agent adds cannot clear the guard; nothing is pushed."""
        value = "x" * 18
        self.commit("secrets_here.yaml", f"{PLANTED_NAME}: {value}  # guard: allow test fixture value\n")
        result = self.runner.push(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertIn("An allow mark needs the owner", result["text"])
        self.assertEqual(self.remote_heads(), "")

    def test_force_delete_and_option_branches_never_reach_git(self):
        for branch in ("+main", ":main", "--force", "-d", "main:refs/tags/x", "--tags", "--all"):
            with self.subTest(branch=branch), self.assertRaises(gh.GitHubError):
                self.runner.push(str(self.repo), branch)
        self.assertEqual(self.remote_heads(), "")

    def test_a_guard_refusal_stops_the_push(self):
        fake = Path(self.temp.name) / "guard" / "push_guard.py"
        fake.parent.mkdir()
        fake.write_text((WORKER / "push_guard.py").read_text().replace(
            'print("push_guard: clean")', 'print("ABORT test: forced"); return 1'))
        runner = self.make_runner(gh.GitRunner)
        runner.guard = str(fake)
        result = runner.push(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertIn("refused", result["text"])
        self.assertEqual(self.remote_heads(), "")

    def test_the_result_of_a_push_is_reported_only_when_it_shows_the_access(self):
        seen = []
        self.runner.pushed = lambda name, accepted: seen.append((name, accepted))
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        self.assertEqual(seen, [(REPO, True)])
        self.runner.push(str(self.repo))  # everything up to date: nothing was written
        self.assertEqual(seen, [(REPO, True)])
        folder = Path(self.temp.name) / "refusing"
        folder.mkdir()
        refusals = (("fatal: unable to access: The requested URL returned error: 403", [(REPO, True), (REPO, False)]),
                    ("fatal: unable to access: Could not resolve host", [(REPO, True)]))
        for text, expected in refusals:
            with self.subTest(text=text):
                (folder / "push_guard.py").write_text((WORKER / "push_guard.py").read_text().replace(
                    'print("push_guard: clean")', f'print("push_guard: clean"); print({text!r}, file=sys.stderr); return 2'))
                self.runner.guard = str(folder / "push_guard.py")
                del seen[1:]
                self.assertFalse(self.runner.push(str(self.repo))["ok"])
                self.assertEqual(seen, expected)

    def test_pull_never_checks_out(self):
        """C1: pull is a credentialed fetch only; a filter planted in the repository never runs in the worker."""
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        other = Path(self.temp.name) / "other"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(other)], check=True, capture_output=True)
        (other / ".gitattributes").write_text("*.txt filter=planted\n")
        (other / "new.txt").write_text("upstream\n")
        git(other, "add", ".gitattributes", "new.txt")
        git(other, "commit", "-q", "-m", "upstream change")
        git(other, "push", "-q", "origin", "HEAD:main")
        marker = self.markers / "smudge"
        before = git(self.repo, "rev-parse", "HEAD").stdout
        runner = self.runner
        real_check = runner.check_config
        planted = []

        def plant_after_check(repo):
            real_check(repo)
            if not planted:  # the race: settings written after the check passed
                planted.append(True)
                git(self.repo, "config", "filter.planted.smudge", f"touch {marker}; cat")

        with patch.object(runner, "check_config", side_effect=plant_after_check):
            result = runner.pull(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertIn("git merge --ff-only origin/main", result["text"])
        self.assertFalse(marker.exists(), "a planted filter ran in the worker")
        self.assertFalse((self.repo / "new.txt").exists())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout, before)
        self.assertEqual(git(self.repo, "rev-parse", "origin/main").stdout,
                         git(other, "rev-parse", "HEAD").stdout)
        self.assertIn("settings changed while git ran", result["text"])
        with self.assertRaises(gh.GitHubError):  # and from now on the planted setting refuses the repository
            self.runner.fetch(str(self.repo))

    def plant_after_check(self, runner, plant):
        real_check = runner.check_config
        done = []

        def check(repo):
            real_check(repo)
            if not done:
                done.append(True)
                plant()

        return patch.object(runner, "check_config", side_effect=check)

    def test_settings_planted_after_the_check_never_run_in_fetch_or_push(self):
        """The overrides, not the check, keep a hook, fsmonitor or ssh command planted in the gap from running."""
        hook_marker, fsmonitor, ssh = (self.markers / name for name in ("hook", "fsmonitor", "ssh"))

        def plant():
            hooks = self.repo / ".git" / "hooks"
            hooks.mkdir(exist_ok=True)
            for name in ("reference-transaction", "pre-push", "post-checkout"):
                (hooks / name).write_text(f"#!/bin/sh\ntouch {hook_marker}\n")
                (hooks / name).chmod(0o755)
            git(self.repo, "config", "core.fsmonitor", f"touch {fsmonitor}; false")
            git(self.repo, "config", "core.sshCommand", f"touch {ssh}; false")

        for operation in ("fetch", "push"):
            with self.subTest(operation=operation):
                for name in ("core.fsmonitor", "core.sshCommand"):
                    git(self.repo, "config", "--unset-all", name, check=False)
                for name in ("reference-transaction", "pre-push", "post-checkout"):
                    (self.repo / ".git" / "hooks" / name).unlink(missing_ok=True)
                (self.repo / "change.md").write_text(operation + "\n")
                git(self.repo, "add", "change.md")
                git(self.repo, "commit", "-q", "-m", operation)
                with self.plant_after_check(self.runner, plant):
                    result = getattr(self.runner, operation)(str(self.repo))
                self.assertTrue(result["ok"], result["text"])
                self.assertIn("settings changed while git ran", result["text"])
                self.assertFalse(hook_marker.exists(), "a hook ran")
                self.assertFalse(fsmonitor.exists(), "fsmonitor ran")
                self.assertFalse(ssh.exists(), "the ssh command ran")

    def closed_runner(self, **options):
        """The worker's own runner, https only, with github.com rewritten to a closed port of this computer."""
        class ClosedPort(gh.GitRunner):
            def env(self, credentialed=True):
                env = super().env(credentialed)
                count = int(env["GIT_CONFIG_COUNT"])
                env[f"GIT_CONFIG_KEY_{count}"] = "url.https://127.0.0.1:9/.insteadOf"
                env[f"GIT_CONFIG_VALUE_{count}"] = "https://github.com/"
                env["GIT_CONFIG_COUNT"] = str(count + 1)
                return env

            def origin_repository(self, repo):
                return REPO

        return ClosedPort(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share,
                          guard=str(WORKER / "push_guard.py"), **options)

    def test_a_setting_for_one_protocol_planted_after_the_check_has_no_effect(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        settings = ((f"url.{self.remote.as_uri()}.insteadOf", f"https://github.com/{REPO}.git"),
                    ("protocol.file.allow", "always"))
        head = git(self.remote, "rev-parse", "refs/heads/main").stdout
        runner = self.closed_runner(askpass="/bin/false")

        def plant():
            for key, value in settings:
                git(self.repo, "config", key, value)

        for operation in ("fetch", "pull", "push"):
            with self.subTest(operation=operation):
                for key, _ in settings:
                    git(self.repo, "config", "--unset-all", key, check=False)
                git(self.repo, "commit", "-q", "--allow-empty", "-m", operation)
                with self.plant_after_check(runner, plant):
                    result = getattr(runner, operation)(str(self.repo))
                self.assertFalse(result["ok"], result["text"])
                if operation != "push":  # the push guard's own ls-remote fails first and keeps git's message
                    self.assertIn("https://127.0.0.1:9/", result["text"])
                self.assertEqual(git(self.repo, "for-each-ref", "refs/remotes").stdout, "")
                self.assertEqual(git(self.remote, "rev-parse", "refs/heads/main").stdout, head)
        # The control, in the repository itself: with the worker's environment, and without its list of protocols.
        env = runner.env(False)
        listed = ["git", "-C", str(self.repo), "ls-remote", "origin"]
        walled = subprocess.run(listed, env=env, capture_output=True, text=True)
        self.assertNotEqual(walled.returncode, 0)
        del env["GIT_ALLOW_PROTOCOL"]
        self.assertIn(head.strip(), subprocess.run(listed, env=env, capture_output=True, text=True).stdout)

    def test_an_alternate_refs_command_planted_after_the_check_never_runs(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        marker = self.markers / "alternate"
        key = "core.alternateRefsCommand"
        (self.repo / ".git" / "objects" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "objects" / "info" / "alternates").write_text(f"{self.remote / 'objects'}\n")

        def plant():
            git(self.repo, "config", key, f"touch '{marker}'; true")

        for operation in ("fetch", "pull", "push"):
            with self.subTest(operation=operation):
                git(self.repo, "config", "--unset-all", key, check=False)
                git(self.repo, "commit", "-q", "--allow-empty", "-m", operation)
                with self.plant_after_check(self.runner, plant):
                    result = getattr(self.runner, operation)(str(self.repo))
                self.assertTrue(result["ok"], result["text"])
                self.assertFalse(marker.exists(), "the planted command ran")
        # The control, in the repository itself: with the worker's environment, and without its value for this key.
        env = self.runner.env(False)
        fetch = ["git", "-C", str(self.repo), "fetch", "origin"]
        subprocess.run(fetch, env=env, check=True, capture_output=True)
        self.assertFalse(marker.exists(), "the override did not win")
        index = next(i for i in range(int(env["GIT_CONFIG_COUNT"])) if env[f"GIT_CONFIG_KEY_{i}"] == key)
        env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = "core.pager", "cat"
        subprocess.run(fetch, env=env, check=True, capture_output=True)
        self.assertTrue(marker.exists())

    def test_a_hook_in_the_settings_planted_after_the_check_never_runs(self):
        """Git 2.54 and later take a hook from the settings too; the fetched refs are written without them."""
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        marker, tracking = self.markers / "configured", "refs/remotes/origin/main"

        def plant():
            git(self.repo, "update-ref", "-d", tracking)  # so the fetch has a ref to write
            git(self.repo, "config", "hook.planted.command", f"cat >/dev/null; touch '{marker}'; true")
            git(self.repo, "config", "hook.planted.event", "reference-transaction")

        with self.plant_after_check(self.runner, plant):
            result = self.runner.fetch(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertFalse(marker.exists(), "the planted hook ran")
        head = git(self.repo, "rev-parse", "HEAD").stdout
        self.assertEqual(git(self.repo, "rev-parse", tracking).stdout, head)
        version = git(self.repo, "version").stdout.split()[2].split(".")
        if (int(version[0]), int(version[1])) >= (2, 54):  # the control, in the repository itself
            subprocess.run(["git", "-C", str(self.repo), "update-ref", "refs/remotes/origin/control", head.strip()],
                           env=self.runner.env(False), capture_output=True)
            self.assertTrue(marker.exists())

    def test_a_fetch_brings_the_repository_up_to_date_and_leaves_the_rest(self):
        """New, moved and removed remote branches and new tags arrive; origin/HEAD, local work and the folder of the
        worker are as they should be."""
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        first = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.remote, "update-ref", "refs/heads/old", first)
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.assertTrue(self.runner.fetch(str(self.repo))["ok"])
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        git(self.repo, "pack-refs", "--all")
        git(self.repo, "tag", "mine")
        other = Path(self.temp.name) / "other"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(other)], check=True, capture_output=True)
        git(other, "commit", "-q", "--allow-empty", "-m", "second")
        git(other, "tag", "v1")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/main", "v1", ":refs/heads/old")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/old/next")  # takes the place of the removed branch
        second = git(other, "rev-parse", "HEAD").stdout.strip()
        scratch = Path(self.temp.name) / "scratch"
        (scratch / "transfer-left").mkdir(parents=True)  # by a worker that was stopped
        self.runner.scratch = lambda: scratch
        result = self.runner.fetch(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        refs = git(self.repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)").stdout.splitlines()
        self.assertEqual([line.strip() for line in refs], [
            f"refs/heads/main {first}", f"refs/remotes/origin/HEAD {second} refs/remotes/origin/main",
            f"refs/remotes/origin/main {second}", f"refs/remotes/origin/old/next {second}",
            f"refs/tags/mine {first}", f"refs/tags/v1 {second}"])
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")
        self.assertEqual(list(scratch.iterdir()), [])

    def test_source_only_fetch_updates_fetch_head(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        git(self.repo, "config", "remote.origin.fetch", "refs/heads/main")
        result = self.runner.fetch(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertEqual(git(self.repo, "rev-parse", "FETCH_HEAD").stdout.strip(), head)
        self.assertEqual(git(self.repo, "for-each-ref", "refs/remotes").stdout, "")

    def test_fetch_head_marks_the_current_upstream_for_merge(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        git(self.repo, "branch", "--set-upstream-to=origin/main")
        result = self.runner.fetch(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.assertTrue((self.repo / ".git" / "FETCH_HEAD").read_text().startswith(f"{head}\t\t"))

    def test_local_update_timeout_still_records_an_accepted_push(self):
        recorded = []
        self.runner.pushed = lambda name, accepted: recorded.append((name, accepted))
        with patch.object(TransferFolder, "_save", side_effect=subprocess.TimeoutExpired("git", 30)):
            result = self.runner.push(str(self.repo))
        self.assertTrue(result["ok"], result["text"])
        self.assertIn("local git updates", result["text"])
        self.assertEqual(recorded, [(REPO, True)])

    def test_fetch_preserves_a_tracking_ref_changed_during_transfer(self):
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        self.commit("remote.md", "remote\n")
        git(self.repo, "push", self.remote.as_uri(), "HEAD:refs/heads/main")
        self.commit("local.md", "local\n")
        local = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        tracking = "refs/remotes/origin/main"
        save = TransferFolder.save

        def save_after_local_update(folder):
            git(self.repo, "update-ref", tracking, local)
            return save(folder)

        with patch.object(TransferFolder, "save", save_after_local_update):
            result = self.runner.fetch(str(self.repo))
        self.assertFalse(result["ok"], result["text"])
        self.assertEqual(git(self.repo, "rev-parse", tracking).stdout.strip(), local)

    def test_a_shallow_repository_still_fetches_and_pushes(self):
        self.commit("second.md", "second\n")
        self.assertTrue(self.runner.push(str(self.repo))["ok"])
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        origin = git(self.repo, "remote", "get-url", "origin").stdout.strip()
        self.repo = self.config / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", self.remote.as_uri(), str(self.repo)], check=True,
                       capture_output=True)
        git(self.repo, "remote", "set-url", "origin", origin)
        self.commit("third.md", "third\n")
        for operation in ("fetch", "push"):
            with self.subTest(operation=operation):
                result = getattr(self.runner, operation)(str(self.repo))
                self.assertTrue(result["ok"], result["text"])
        self.assertEqual(self.remote_heads(), "refs/heads/main " + git(self.repo, "rev-parse", "HEAD").stdout.strip())

    def test_a_redirect_planted_after_the_check_has_no_effect_and_gets_no_token(self):
        """A URL rewrite planted in the gap is not read, so git goes to the worker's own address. The askpass helper
        answers only github.com, so any other address would get no token either (see the askpass test)."""
        credential = Path(self.temp.name) / "credential.json"
        credential.write_text(json.dumps({"kind": "app", "token": APP_TOKEN}))
        log = self.markers / "asked"
        helper = Path(self.temp.name) / "askpass"
        helper.write_text(f"#!{sys.executable} -I\n" + (WORKER / "github_askpass.py").read_text()
                          .replace('CREDENTIAL = "/data/github/credential.json"', f"CREDENTIAL = {str(credential)!r}")
                          .replace("def main(argv):", f"def main(argv):\n    open({str(log)!r}, 'a').write(repr(argv[1:]) + '\\n')"))
        helper.chmod(0o755)
        runner = self.closed_runner(askpass=str(helper))

        def plant():
            git(self.repo, "config", "url.https://127.0.0.1:9/planted/.insteadOf", f"https://github.com/{REPO}")

        real_origin = runner.origin_repository

        def origin(repo):  # planted after the effective-URL check too, the last check before git runs
            name = real_origin(repo)
            plant()
            return name

        with patch.object(runner, "origin_repository", side_effect=origin):
            result = runner.fetch(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertNotIn(APP_TOKEN, result["text"])
        self.assertIn(f"https://127.0.0.1:9/{REPO}", result["text"])
        self.assertNotIn("planted", result["text"])
        if log.exists():
            self.assertNotIn("github.com", log.read_text())  # never asked as GitHub, so never given the token

    def test_the_overrides_clear_a_remote_proxy(self):
        env = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO]).env()
        pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(pairs["remote.origin.proxy"], "")


@unittest.skipUnless(shutil.which("openssl") and os.path.exists(gh.CA_BUNDLE), "needs openssl and the system CA bundle")
class PlantedTransportTests(GitRunnerCase):
    """SG1: transport settings planted after the check never make git trust another server with the token."""

    def setUp(self):
        super().setUp()
        self.server = PlantedServer(Path(self.temp.name) / "tls")
        self.addCleanup(self.server.close)

    def https_runner(self, pinned=True):
        port = self.server.port

        class PortRemote(gh.GitRunner):
            """github.com as the test server: a test-only rewrite to localhost on its port, standing in for a
            planted http.curloptResolve (which newer git resets with the empty override)."""

            def env(self, credentialed=True):
                env = super().env(credentialed)
                pairs = [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
                         for i in range(int(env["GIT_CONFIG_COUNT"]))]
                if not pinned:  # the 0.3.0 settings, to show the planted folder would be trusted without the pin
                    pairs = [pair for pair in pairs if pair[0] not in ("http.sslCAInfo", "http.sslCAPath")]
                    env.pop("GIT_SSL_CAPATH", None)
                pairs.append((f"url.https://localhost:{port}/.insteadOf", "https://github.com/"))
                for key in [key for key in env if key.startswith("GIT_CONFIG_")]:
                    del env[key]
                for index, (key, value) in enumerate(pairs):
                    env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value
                env["GIT_CONFIG_COUNT"] = str(len(pairs))
                env.update(GIT_ID)
                return env

            def origin_repository(self, repo):
                return REPO

        return PortRemote(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share,
                          askpass="/bin/false", guard=str(WORKER / "push_guard.py"))

    def plants(self):
        url = f"https://localhost:{self.server.port}/"
        ca, capath = str(self.server.ca), str(self.server.capath)
        resolve = ("http.curloptResolve", f"github.com:{self.server.port}:127.0.0.1")
        return {
            "sslCAInfo": [resolve, ("http.sslCAInfo", ca)],
            "sslCAPath": [resolve, ("http.sslCAPath", capath)],
            "url sslCAInfo": [resolve, (f"http.{url}.sslCAInfo", ca)],
            "url sslCAPath": [resolve, (f"http.{url}{REPO}.git.sslCAPath", capath)],
            "sslVerify": [resolve, ("http.sslVerify", "false")],
            "url sslVerify": [(f"http.{url}.sslVerify", "false")],
            "all": [resolve, ("http.sslCAInfo", ca), ("http.sslCAPath", capath), ("http.extraHeader", "X-Planted: 1"),
                    ("http.cookieFile", str(self.server.ca)), ("http.saveCookies", "true")],
        }

    def run_planted(self, runner, operation, settings):
        done = []
        real_check = runner.check_config

        def check(repo):
            real_check(repo)
            if not done:  # the race: settings written after the check passed
                done.append(True)
                for key, value in settings:
                    git(self.repo, "config", "--add", key, value)

        try:
            with patch.object(runner, "check_config", side_effect=check):
                return getattr(runner, operation)(str(self.repo))
        finally:
            for key, _ in settings:
                git(self.repo, "config", "--unset-all", key, check=False)

    def test_planted_trust_and_resolve_settings_fail_on_the_certificate(self):
        runner = self.https_runner()
        for name, settings in self.plants().items():
            for operation in ("fetch", "push"):
                with self.subTest(plant=name, operation=operation):
                    self.server.clear()
                    result = self.run_planted(runner, operation, settings)
                    self.assertFalse(result["ok"], result["text"])
                    self.assertEqual(self.server.requests, [], "git trusted the planted server")
                    self.assertNotIn(APP_TOKEN, result["text"])
                    if operation == "fetch":  # the push guard's own ls-remote fails first and keeps git's message
                        self.assertIn("certificate", result["text"].lower())
                    self.assertIn("settings changed while git ran", result["text"])

    def test_the_plants_work_where_the_repository_settings_are_read(self):
        """The control: git in the repository itself reaches the server, so the test above can fail. The runner does
        not, also without the pin, because its transfer does not read those settings."""
        for name, pinned in (("sslCAPath", False), ("url sslVerify", True)):
            with self.subTest(plant=name):
                runner, settings = self.https_runner(pinned=pinned), self.plants()[name]
                self.server.clear()
                self.assertFalse(self.run_planted(runner, "fetch", settings)["ok"])
                self.assertEqual(self.server.requests, [])
                for key, value in settings:
                    git(self.repo, "config", "--add", key, value)
                read = subprocess.run(["git", "-C", str(self.repo), "ls-remote", "origin"], env=runner.env(),
                                      capture_output=True)
                for key, _ in settings:
                    git(self.repo, "config", "--unset-all", key)
                self.assertNotEqual(read.returncode, 0)  # the server answers 401, and the helper gives no sign-in
                self.assertNotEqual(self.server.requests, [])

    def test_the_overrides_pin_the_transport(self):
        env = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO]).env()
        pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        for key in ("http.sslCAInfo", "http.sslCAPath", "http.proxy", "http.extraHeader", "http.cookieFile"):
            self.assertEqual(pairs[key], "", key)
        self.assertEqual(pairs["http.sslVerify"], "true")
        self.assertEqual(pairs["http.saveCookies"], "false")
        self.assertEqual(env["GIT_SSL_CAINFO"], gh.CA_BUNDLE)
        if os.path.isdir(gh.CA_DIR):
            self.assertEqual(env["GIT_SSL_CAPATH"], gh.CA_DIR)


if __name__ == "__main__":
    unittest.main()
