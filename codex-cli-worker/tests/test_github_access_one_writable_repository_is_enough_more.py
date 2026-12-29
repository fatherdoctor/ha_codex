"""Push, fetch, pull, the push guard and planted transport settings, cut from
test_github_access_one_writable_repository_is_enough.py.

The helpers, fakes and base classes stay in test_github_access.py; this file takes what it needs from it, so
that no test runs twice. Every token, code and account here is invented; no test reaches GitHub.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, GIT_ID, REPO, WORKER, GitRunnerCase, PlantedServer, git,
)

import github_access as gh  # noqa: E402
from github_transfer import TransferFolder  # noqa: E402

# The name of the key a planted line carries (PushTests); the value behind it is invented and made at run time.
PLANTED_NAME = "api_password"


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
