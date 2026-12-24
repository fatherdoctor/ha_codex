"""The GitHub sign-in's worker side, part two: the git runner, the push guard, the planted settings and the dispatch.

Cut from test_github_access.py so each file stays under 1,000 lines. The helpers, the constants and the base cases
stay in that file, and this one imports them. Every token, code and account here is invented. No test reaches
GitHub: the git tests push to a local bare repository that stands in for github.com.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))  # this folder, so the import below works

from test_github_access import (  # noqa: E402  (shared helpers and constants; it also puts the worker folder on the path)
    APP_TOKEN, GIT_ID, KIT_GUARD_SHA256, OTHER, REPO, THREAD, WORKER, GitRunnerCase, Response, ServiceCase,
    app_answers, git, repo_item, words)

import github_access as gh  # noqa: E402
import github_mcp  # noqa: E402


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
        # The planted text is made at run time: the push guard scans the lines of this file, and a name with a
        # value behind it written here would hold the push. The test plants the same text in the pushed commit.
        name, value = "api_" + "password", "Synthetic" + "9Value42"
        self.commit("secrets_here.yaml", f"{name}: {value}\n")
        result = self.runner.push(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertIn("ABORT literal secret" ": secrets_here.yaml:1", result["text"])
        self.assertNotIn("guard: allow", result["text"])
        self.assertNotIn(value, result["text"])
        self.assertEqual(self.remote_heads(), "")

    def test_allow_mark_added_by_the_push_is_refused(self):
        """F3: a mark the agent adds cannot clear the guard; nothing is pushed."""
        self.commit("secrets_here.yaml", "api_password: Synthetic9Value42  # guard: allow test fixture value\n")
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

    def test_a_redirect_planted_after_the_check_gets_no_token(self):
        """A URL rewrite planted in the gap cannot be undone by the environment; the askpass helper answers
        only github.com, so the redirected request gets no token (see the askpass test), and the run fails."""
        credential = Path(self.temp.name) / "credential.json"
        credential.write_text(json.dumps({"kind": "app", "token": APP_TOKEN}))
        log = self.markers / "asked"
        helper = Path(self.temp.name) / "askpass"
        helper.write_text(f"#!{sys.executable} -I\n" + (WORKER / "github_askpass.py").read_text()
                          .replace('CREDENTIAL = "/data/github/credential.json"', f"CREDENTIAL = {str(credential)!r}")
                          .replace("def main(argv):", f"def main(argv):\n    open({str(log)!r}, 'a').write(repr(argv[1:]) + '\\n')"))
        helper.chmod(0o755)
        runner = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share, askpass=str(helper))

        def plant():
            git(self.repo, "config", "url.http://127.0.0.1:9/.insteadOf", "https://github.com/")

        real_origin = runner.origin_repository

        def origin(repo):  # planted after the effective-URL check too, the last check before git runs
            name = real_origin(repo)
            plant()
            return name

        with patch.object(runner, "origin_repository", side_effect=origin):
            result = runner.fetch(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertNotIn(APP_TOKEN, result["text"])
        if log.exists():
            self.assertNotIn("github.com", log.read_text())  # never asked as GitHub, so never given the token

    def test_the_overrides_clear_a_remote_proxy(self):
        env = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO]).env()
        pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(pairs["remote.origin.proxy"], "")


PLANTED_SERVER = r"""
import http.server, ssl, sys
folder, log = sys.argv[1], sys.argv[2]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open(log, "a") as out:
            out.write(self.path + "\n")
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="planted"')
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *_args):
        pass


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, *_args):  # a refused handshake is the expected outcome
        pass


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(folder + "/srv.pem", folder + "/srv.key")
server = Server(("127.0.0.1", 0), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
print(server.server_address[1], flush=True)
server.serve_forever()
"""


class PlantedServer:
    """A local HTTPS server with a github.com certificate signed by a CA a task could plant (SG1)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.ca = folder / "planted-ca.pem"
        self.capath = folder / "planted-capath"
        self.capath.mkdir(parents=True)
        ext = folder / "ext"
        ext.write_text("subjectAltName=DNS:github.com,DNS:localhost\n")

        def ssl_cmd(*args):
            subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=folder)

        ssl_cmd("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", str(self.ca), "-days",
                "2", "-subj", "/CN=Planted CA", "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign")
        ssl_cmd("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "srv.key", "-out", "srv.csr", "-subj", "/CN=github.com")
        ssl_cmd("x509", "-req", "-in", "srv.csr", "-CA", str(self.ca), "-CAkey", "ca.key", "-CAcreateserial",
                "-out", "srv.pem", "-days", "2", "-extfile", str(ext))
        name = subprocess.run(["openssl", "x509", "-noout", "-subject_hash", "-in", str(self.ca)], check=True,
                              capture_output=True, text=True).stdout.strip()
        (self.capath / f"{name}.0").write_bytes(self.ca.read_bytes())
        # A child process serves, so a test run that blocks sockets in the test process still works.
        self.log = folder / "requests.log"
        self.process = subprocess.Popen([sys.executable, "-I", "-c", PLANTED_SERVER, str(folder), str(self.log)],
                                        stdout=subprocess.PIPE, text=True)
        self.port = int(self.process.stdout.readline())

    @property
    def requests(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def clear(self):
        self.log.unlink(missing_ok=True)

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stdout.close()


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

    def test_without_the_pin_the_planted_folder_is_trusted(self):
        """The control: the same plant reaches the server on the 0.3.0 settings, so the test above can fail."""
        result = self.run_planted(self.https_runner(pinned=False), "fetch", self.plants()["sslCAPath"])
        self.assertFalse(result["ok"])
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
        (tool,) = github_mcp.TOOLS
        self.assertEqual(tool["name"], "github_git")
        schema = tool["inputSchema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]["operation"]["enum"]), set(gh.OPERATIONS))
        self.assertTrue(all("maxLength" in value for key, value in schema["properties"].items() if key != "operation"))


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
        lines = (WORKER / "config.yaml").read_text().split("backup_exclude:\n", 1)[1].splitlines()
        exclusions = [line.split("- ", 1)[1].strip('"') for line in lines[:lines.index(next(
            line for line in lines if not line.startswith("  - ")))]]
        self.assertIn("*/github", exclusions)
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary) / "data"
            for relative in ("github/credential.json", "github/state.json", "github/credential.json.tmp",
                             "github-notes", "tasks/kept.txt"):
                (data / relative).parent.mkdir(parents=True, exist_ok=True)
                (data / relative).write_text("fixture")
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as archive:
                archive.add(data, arcname="data", filter=lambda info: None if any(
                    PurePosixPath(info.name).match(pattern) for pattern in exclusions) else info)
            buffer.seek(0)
            names = tarfile.open(fileobj=buffer).getnames()
        self.assertIn("data/github-notes", names)
        self.assertFalse(any(name == "data/github" or name.startswith("data/github/") for name in names), names)

    def test_the_bundled_guard_is_the_kit_guard_unchanged(self):
        self.assertEqual(hashlib.sha256((WORKER / "push_guard.py").read_bytes()).hexdigest(), KIT_GUARD_SHA256)

    def test_the_image_installs_the_helper_and_a_read_only_guard(self):
        docker = (WORKER / "Dockerfile").read_text()
        self.assertIn("COPY github_askpass.py /usr/local/bin/codex-github-askpass", docker)
        self.assertIn("COPY push_guard.py /usr/share/ha_codex/push_guard.py", docker)
        self.assertIn("chmod 0444 /usr/share/ha_codex/push_guard.py", docker)
        self.assertIn("COPY github_access.py github_local.py github_mcp.py /", docker)


if __name__ == "__main__":
    unittest.main()
