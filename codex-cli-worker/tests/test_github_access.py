"""The GitHub sign-in's worker side: the store, the device sign-in, the access check and git for Codex.

Every token, code and account here is invented. No test reaches GitHub: the HTTP calls go to a fake, and the
git tests push to a local bare repository that stands in for github.com.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

import github_access as gh  # noqa: E402

THREAD = "11111111-2222-4333-8444-555555555555"  # synthetic
APP_TOKEN = "ghu_" + "A1b2C3d4E5" * 4  # synthetic
PAT = "github_pat_" + "Z9y8X7w6V5" * 8  # synthetic
CLASSIC = "ghp_" + "C3d4E5f6G7" * 4  # synthetic
REPO = "example-owner/house"
OTHER = "example-owner/garage"
# The starter kit's push guard (templates/guard/push_guard.py at its commit afb8282), copied unchanged.
KIT_GUARD_SHA256 = "c864ae31dd0190d71235aad389379c487dc8ca7090eef2e06cb8068e85a5c3e9"
GIT_ID = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
          "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeHttp:
    """Answers by URL; POST answers are taken in order. Records every call, never sends one."""

    def __init__(self, gets=None, posts=None):
        self.gets = dict(gets or {})
        self.posts = list(posts or [])
        self.by_token = {}  # the answers for one token, where two sign-ins see different ones
        self.calls = []

    def get(self, url, token, params=None):
        self.calls.append(("GET", url, token))
        answer = self.by_token.get(token, self.gets).get(url)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):  # an answer that depends on the page asked for
            return answer(params or {})
        return answer if answer is not None else Response(404, {"message": "Not Found"})

    def post(self, url, data):
        self.calls.append(("POST", url, dict(data)))
        return self.posts.pop(0)


# GitHub's Configure page of the example installation, where its owner adds repositories (invented id).
CONFIGURE_URL = "https://github.com/settings/installations/7"


def app_answers(repos=(REPO,), permissions=None, admin=True, push=True, user_status=200):
    """Canned GitHub answers for an App user token. The owner owns the repositories, so admin is true (F2)."""
    return {
        gh.API + "/user": Response(user_status, {"login": "example-owner", "id": 1}),
        gh.API + "/user/installations": Response(200, {"installations": [
            {"id": 7, "account": {"login": "example-owner"}, "html_url": CONFIGURE_URL,
             "permissions": permissions if permissions is not None else {"contents": "write", "metadata": "read"}}]}),
        gh.API + "/user/installations/7/repositories": Response(200, {"repositories": [
            {"full_name": name, "private": True, "permissions": {"admin": admin, "push": push, "pull": True}}
            for name in repos]}),
    }


# Far enough from the real clock that the access check never reads it as near expiry, on any day the tests run.
TOKEN_EXPIRY = (datetime.now(timezone.utc) + timedelta(days=60)).replace(microsecond=0)


def token_answers(push=True, expires=None):
    expires = expires or TOKEN_EXPIRY.strftime("%Y-%m-%d %H:%M:%S UTC")
    return {
        gh.API + "/user": Response(200, {"login": "example-owner", "id": 1}),
        f"{gh.API}/repos/{REPO}": Response(200, {"full_name": REPO, "private": True,
                                                 "permissions": {"admin": True, "push": push, "pull": True}},
                                           {"GitHub-Authentication-Token-Expiration": expires}),
        gh.API + "/user/repos": Response(200, [repo_item(REPO, push)]),
    }


def repo_item(name, push=True, private=True, **extra):
    return {"full_name": name, "private": private, "permissions": {"admin": push, "push": push, "pull": True}, **extra}


def listing(*items, scopes=None):
    """The answers for a token that opens these repositories; scopes: a classic token's X-OAuth-Scopes header."""
    def page(params):
        start = (params.get("page", 1) - 1) * 100
        return Response(200, list(items[start:start + 100]))

    answers = {gh.API + "/user": Response(200, {"login": "example-owner", "id": 1},
                                          {} if scopes is None else {"X-OAuth-Scopes": scopes}),
               gh.API + "/user/repos": page}
    for item in items:
        answers[f"{gh.API}/repos/{item['full_name']}"] = Response(200, item)
    return answers


def git(repo, *args, env=None, check=True):
    full = {**os.environ, **GIT_ID, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **(env or {})}
    return subprocess.run(["git", "-C", str(repo), *args], env=full, capture_output=True, text=True, check=check)


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.events, self.notices, self.logs = [], [], []
        self.http = FakeHttp(app_answers())
        self.service = gh.GitHubService(
            self.root / "data" / "github", client_id=lambda: "Iv23liExampleClient", http=self.http,
            fire_event=lambda event, data: self.events.append((event, data)),
            notify=lambda title, message: self.notices.append((title, message)),
            find_task=lambda thread: "task-1" if thread == THREAD else None,
            log=self.logs.append)

    def connect_app(self, working=(REPO,)):
        """Connect the App; git has used each repository in `working` through the add-on."""
        self.service._complete_app(APP_TOKEN)
        for name in working:
            self.service.remember_working(name)
        self.events.clear()
        self.notices.clear()


class StoreTests(ServiceCase):
    def test_credential_is_0600_in_a_0700_folder_and_state_has_no_token(self):
        self.connect_app()
        folder = self.root / "data" / "github"
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "credential.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((folder / "state.json").stat().st_mode), 0o600)
        self.assertNotIn(APP_TOKEN, (folder / "state.json").read_text())
        self.assertNotIn(APP_TOKEN, json.dumps(self.service.status()))
        self.assertNotIn(APP_TOKEN, "\n".join(self.logs))

    def test_a_loose_umask_still_writes_0600(self):
        old = os.umask(0)
        try:
            self.service.store.write_credential("app", APP_TOKEN, None)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(self.service.store.credential_path.stat().st_mode), 0o600)

    def test_disconnect_forgets_the_sign_in_and_gives_the_revoke_link(self):
        self.connect_app()
        status = self.service.disconnect()
        self.assertEqual(status["state"], "disconnected")
        self.assertEqual(status["revoke_url"], gh.APP_REVOKE_URL)
        self.assertFalse(self.service.store.credential_path.exists())
        self.assertFalse(self.service.store.state_path.exists())
        self.assertEqual(self.events[-1][1]["state"], "disconnected")


def code_answer():
    return Response(200, {"device_code": "synthetic-device-code", "user_code": "WXYZ-ABCD",
                          "verification_uri": "https://github.com/login/device", "expires_in": 900, "interval": 5})


def approval():
    return Response(200, {"access_token": APP_TOKEN, "token_type": "bearer"})


def not_installed():
    return {**app_answers(), gh.API + "/user/installations": Response(200, {"installations": []})}


class DeviceFlowTests(ServiceCase):
    def flow(self, *answers):
        self.http.posts = [code_answer(), *answers]
        flow = gh.DeviceFlow(self.http, "Iv23liExampleClient", self.service._complete_app, sleep=lambda s: False)
        public = flow.start()
        self.assertEqual(public["status"], "waiting_for_user")
        self.assertEqual(public["user_code"], "WXYZ-ABCD")
        self.assertNotIn("synthetic-device-code", json.dumps(public))
        return flow

    def test_pending_then_slow_down_then_success(self):
        flow = self.flow(Response(200, {"error": "authorization_pending"}), Response(200, {"error": "slow_down"}),
                         Response(200, {"access_token": APP_TOKEN, "token_type": "bearer"}))
        flow.run()
        self.assertEqual(flow.interval, 10)
        self.assertEqual(flow.public["status"], "completed")
        self.assertEqual(flow.public["user_code"], "")
        self.assertEqual(self.service.store.read_token(), APP_TOKEN)
        self.assertEqual(self.service.status()["state"], "ok")
        self.assertEqual(self.service.status()["repositories"], [{"full_name": REPO, "private": True, "push": True,
                                                                     "access": "Read and write"}])
        self.assertNotIn(APP_TOKEN, json.dumps(self.service.status()))
        posted = [call for call in self.http.calls if call[0] == "POST"]
        self.assertTrue(all("client_secret" not in call[2] for call in posted))

    def test_status_links_to_the_installations_configure_page(self):
        """'1 repository' is the App installation's set: the page links to GitHub's page that adds more."""
        self.flow(Response(200, {"access_token": APP_TOKEN, "token_type": "bearer"})).run()
        self.assertEqual(self.service.status()["add_repositories_url"], CONFIGURE_URL)

    def test_only_a_github_address_becomes_the_add_repositories_link(self):
        for url in ("http://github.com/settings/installations/7", "https://example.com/x", "javascript:alert(1)",
                    None, 7, "https://github.com/" + "a" * 300):
            with self.subTest(url=url):
                self.assertEqual(gh.configure_url({"html_url": url}), "")
                self.assertEqual(gh.add_repositories_url({"installations": [{"configure_url": url}]}), "")
        self.assertEqual(gh.add_repositories_url({"installations": [{"configure_url": ""}, {"configure_url": CONFIGURE_URL}]}),
                         CONFIGURE_URL)

    def test_status_gives_the_seconds_left_on_a_waiting_code_only(self):
        """The page counts down from the worker's clock; an ended flow has no countdown."""
        self.service.flow = self.flow()
        self.assertTrue(895 <= self.service.status()["flow"]["expires_in"] <= 900)
        self.service.flow.finish("expired", "The code expired before it was entered on GitHub.")
        self.assertNotIn("expires_in", self.service.status()["flow"])

    def test_expired_and_denied_store_nothing(self):
        for error, status in (("expired_token", "expired"), ("access_denied", "failed")):
            with self.subTest(error=error):
                flow = self.flow(Response(200, {"error": error}))
                flow.run()
                self.assertEqual(flow.public["status"], status)
                self.assertIsNone(self.service.store.read_token())

    def user_answers(self, *steps):
        """/user gives these in turn (a status, or an error to raise), and then the good answer."""
        steps = list(steps)
        good = app_answers()

        def user(_params):
            step = steps.pop(0) if steps else 200
            if isinstance(step, Exception):
                raise step
            return Response(step, {"login": "example-owner", "id": 1})

        return {**good, gh.API + "/user": user}

    def test_a_passing_problem_after_the_approval_still_connects(self):
        cases = [
            ("the token check answers 503", [approval()], [503], False),
            ("the token check has no network", [approval()], [OSError("synthetic network error")], False),
            ("a 502 page in place of the token", [Response(502), approval()], [], False),
            ("approved in the last interval", [approval()], [], True),
            ("approved in the last interval, then a 503", [approval()], [503], True),
        ]
        for name, posts, users, late in cases:
            with self.subTest(name=name):
                self.service.store.clear()
                self.http.gets = self.user_answers(*users)
                flow = self.flow(*posts)
                if late:
                    flow.deadline = 0.0
                flow.run()
                self.assertEqual(flow.public["status"], "completed")
                self.assertEqual(self.service.store.read_token(), APP_TOKEN)

    def test_an_app_installed_after_the_approval_connects_with_the_same_code(self):
        self.http.gets = not_installed()
        flow = self.service.flow = self.flow(approval())
        seen = []

        def install_later(_seconds):
            if flow.public["status"] == "needs_install":
                seen.append(json.dumps(self.service.status()))
                self.assertFalse(self.service.store.credential_path.exists())
                self.http.gets = app_answers()
            return False

        flow.sleep = install_later
        flow.run()
        self.assertEqual(len(seen), 1)
        self.assertNotIn(APP_TOKEN, seen[0] + json.dumps([self.service.status(), self.events, self.notices, self.logs]))
        self.assertEqual((self.service.status()["state"], flow.public["status"]), ("ok", "completed"))
        self.assertEqual([call[1] for call in self.http.calls if call[0] == "POST"],
                         [gh.DEVICE_CODE_URL, gh.ACCESS_TOKEN_URL])

    def test_a_refusal_and_the_end_of_the_wait_are_final(self):
        cases = [("GitHub refuses the token", {gh.API + "/user": Response(401, {})}),
                 ("the App is never installed", not_installed()),
                 ("GitHub never answers", {gh.API + "/user": Response(503, {})})]
        for name, answers in cases:
            with self.subTest(name=name):
                self.http.gets = answers
                flow = self.flow(approval())
                if flow.poll_once():  # held: the next try is the one after the deadline
                    flow.deadline = 0.0
                    self.assertFalse(flow.poll_once())
                self.assertEqual(flow.public["status"], "failed")
                self.assertIsNone(self.service.store.read_token())

    def test_a_store_that_cannot_write_fails_and_connect_asks_a_new_code(self):
        for method in ("write_credential", "write_state"):
            for before in (None, CLASSIC):
                with self.subTest(method=method, before=bool(before)):
                    self.service.store.clear()
                    if before:
                        self.service.store.write_credential("token", before, None)
                    self.http.calls.clear()
                    flow = self.service.flow = self.flow(approval())
                    with patch.object(self.service.store, method, side_effect=OSError(APP_TOKEN)):
                        flow.run()
                    status = self.service.status()
                    self.assertEqual(status["flow"]["status"], "failed")
                    self.assertNotIn(APP_TOKEN, json.dumps(status) + "\n".join(self.logs))
                    self.assertEqual(self.service.store.read_token(), before)
                    self.http.posts = [code_answer()]
                    try:
                        self.assertEqual(self.service.connect()["flow"]["status"], "waiting_for_user")
                    finally:
                        self.service.cancel()
                    self.assertEqual([call[1] for call in self.http.calls].count(gh.DEVICE_CODE_URL), 2)

    def test_cancel_during_the_token_check_stores_nothing(self):
        for stop, status in ((self.service.cancel, "canceled"), (self.service.disconnect, "idle")):
            with self.subTest(status=status):
                answers = app_answers()

                def user(_params, answer=answers[gh.API + "/user"], stop=stop):
                    stop()
                    return answer

                self.http.gets = {**answers, gh.API + "/user": user}
                flow = self.service.flow = self.flow(approval())
                flow.run()
                self.assertIsNone(self.service.store.read_token())
                self.assertEqual(self.service.status()["flow"]["status"], status)

    def test_a_held_approval_never_replaces_a_later_sign_in(self):
        for later in ("connect", "token"):
            with self.subTest(later=later):
                self.service.store.clear()
                self.http.gets = not_installed()
                held = self.service.flow = self.flow(approval())
                self.assertTrue(held.poll_once())
                if later == "connect":
                    self.http.posts = [code_answer()]
                    self.service.connect()
                else:
                    self.http.gets = token_answers()
                    self.service.paste_token(PAT, REPO)
                self.addCleanup(self.service.cancel)
                self.http.gets = app_answers()
                self.assertFalse(held.poll_once())
                self.assertEqual(self.service.store.read_token(), PAT if later == "token" else None)
                self.service.cancel()

    def test_the_built_in_client_id_and_the_option_override(self):
        self.assertEqual(gh.GITHUB_CLIENT_ID, "Iv23liyct2Akj5MXK0eF")
        self.assertEqual(self.service.client_id_value(), ("Iv23liExampleClient", "option"))
        self.service.client_id = lambda: ""
        self.assertEqual(self.service.client_id_value(), ("Iv23liyct2Akj5MXK0eF", "built_in"))

    def test_no_client_id_is_a_plain_refusal(self):
        with self.assertRaises(gh.GitHubError):
            gh.DeviceFlow(self.http, "", lambda token: None).start()


class CheckTests(ServiceCase):
    def check_with(self, answers):
        self.http.gets = answers
        return self.service.check()

    def test_owner_admin_on_the_repository_is_still_ok(self):
        """F2: the user's admin role is not the App's access."""
        self.connect_app()
        self.assertEqual(self.check_with(app_answers(admin=True))["state"], "ok")
        self.assertEqual(self.events, [])

    def test_each_bad_state_from_canned_answers(self):
        cases = [
            ("missing repository", app_answers(repos=()), "access_changed", "missing"),
            ("read only", app_answers(permissions={"contents": "read", "metadata": "read"}), "access_changed", None),
            ("no metadata", app_answers(permissions={"contents": "write"}), "access_changed", None),
            ("user lost write", app_answers(push=False), "access_changed", None),
            ("revoked", app_answers(user_status=401), "revoked", None),
        ]
        for name, answers, state, field in cases:
            with self.subTest(name=name):
                self.service.store.clear()
                self.http.gets = app_answers()
                self.connect_app()
                status = self.check_with(answers)
                self.assertEqual(status["state"], state)
                if field:
                    self.assertEqual(status[field], [REPO])
                self.assertEqual(len(self.events), 1)
                self.assertEqual(self.events[0][0], "codex_cli_github_access")
                self.assertEqual(self.events[0][1]["state"], state)
                self.assertEqual(self.events[0][1]["previous_state"], "ok")
                self.assertEqual(self.events[0][1]["source"], "worker")
                self.assertEqual(len(self.notices), 1)
                # The notice names where the GitHub part is now: inside Accounts and connections.
                self.assertIn("Settings > Accounts and connections > GitHub", self.notices[0][1])
                self.assertNotIn(APP_TOKEN, json.dumps(self.events) + json.dumps(self.notices))
                # The same state again: no second event, no second notice (one cause, one warning).
                self.check_with(answers)
                self.assertEqual(len(self.events), 1)
                self.assertEqual(len(self.notices), 1)

    def test_only_less_than_the_minimum_is_named(self):
        self.connect_app()
        status = self.check_with(app_answers(permissions={"contents": "write", "metadata": "read", "issues": "write"}))
        self.assertIsNone(status["permission_problem"])
        status = self.check_with(app_answers(permissions={"contents": "read", "metadata": "read"}))
        self.assertEqual(status["permission_problem"], "read only")
        status = self.check_with(app_answers(permissions={"metadata": "read"}))
        self.assertEqual(status["permission_problem"], "no Contents access")

    def test_expiry_near_and_past(self):
        now = datetime.now(timezone.utc)
        live = {"repositories": [{"full_name": REPO, "push": True}], "permission_problem": None}
        near = gh.judge({**live, "expires_at": gh.iso(now + timedelta(days=3))}, {"repositories": [REPO]}, [REPO], now)
        past = gh.judge({**live, "expires_at": gh.iso(now - timedelta(minutes=1))}, {"repositories": [REPO]}, [REPO], now)
        far = gh.judge({**live, "expires_at": gh.iso(now + timedelta(days=60))}, {"repositories": [REPO]}, [REPO], now)
        self.assertEqual((near["state"], past["state"], far["state"]), ("near_expiry", "expired", "ok"))

    def test_an_unreachable_github_is_failed_only_after_three_tries(self):
        self.connect_app()
        broken = {gh.API + "/user": OSError("synthetic network error")}
        for _ in range(2):
            self.assertEqual(self.check_with(broken)["state"], "ok")
        self.assertEqual(self.check_with(broken)["state"], "failed")
        self.assertEqual(len(self.events), 1)

    def test_accept_takes_the_new_set_only_when_the_minimum_is_there(self):
        """F10."""
        self.connect_app()
        self.check_with(app_answers(repos=(REPO, OTHER)))
        status = self.service.accept()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["expected_repositories"], [OTHER, REPO])
        self.check_with(app_answers(repos=(REPO, OTHER, "example-owner/shed"),
                                    permissions={"contents": "read", "metadata": "read"}))
        with self.assertRaises(gh.GitHubError):
            self.service.accept()

    def test_the_read_test_reports_each_repository(self):
        self.connect_app()
        self.http.gets[f"{gh.API}/repos/{REPO}"] = Response(200, {"full_name": REPO})
        self.assertTrue(self.service.read_test()["last_test"]["ok"])
        self.http.gets[f"{gh.API}/repos/{REPO}"] = Response(404, {})
        result = self.service.read_test()["last_test"]
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 404", result["text"])
        # Astro F5: a plain summary and a next step, with the HTTP number kept as the detail.
        self.assertTrue(result["text"].startswith(f"Read failed: GitHub did not return {REPO} (HTTP 404)."))
        self.assertIn("Look at the repositories listed on the card", result["text"])
        self.assertNotIn("Check now", result["text"])


class TokenFallbackTests(ServiceCase):
    def test_an_owner_token_with_admin_role_but_contents_only_is_accepted(self):
        """F2: accepted by the repository's push flag alone, not by the admin flag."""
        self.http.gets = token_answers()
        status = self.service.paste_token(PAT, REPO)
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["kind"], "token")
        self.assertEqual(status["expires_at"], gh.iso(TOKEN_EXPIRY))
        self.assertEqual(status["revoke_url"], gh.TOKEN_REVOKE_URL)
        self.assertNotIn(PAT, json.dumps(status) + "\n".join(self.logs))
        # A token reaches its one repository by design, so the page offers no Add repositories link.
        self.assertEqual(status["add_repositories_url"], "")

    def test_a_token_ends_the_page_message_of_an_earlier_app_sign_in(self):
        """Astro F2: a failed App sign-in no longer shows once a token connected; a waiting one stays."""
        self.http.gets = token_answers()
        self.service.flow = gh.DeviceFlow(self.http, "Iv23liExampleClient", self.service._complete_app)
        self.service.flow.finish("failed", "The sign-in was refused on GitHub.")
        status = self.service.paste_token(PAT, REPO)
        self.assertEqual(status["flow"]["status"], "idle")
        self.assertIsNone(self.service.flow)
        waiting = gh.DeviceFlow(self.http, "Iv23liExampleClient", self.service._complete_app)
        waiting.public = {**waiting.public, "status": "waiting_for_user", "user_code": "WXYZ-1234"}
        self.service.flow = waiting
        self.service.paste_token(PAT, REPO)
        self.assertIs(self.service.flow, waiting)

    def test_a_token_github_refuses_is_not_stored_and_never_echoed(self):
        self.http.gets = {gh.API + "/user": Response(401, {})}
        with self.assertRaises(gh.GitHubError) as raised:
            self.service.paste_token(PAT, REPO)
        self.assertNotIn(PAT, str(raised.exception))
        self.assertIsNone(self.service.store.read_token())

    def test_only_a_personal_access_token_and_a_plain_repository_name(self):
        for token, repository in (("gho_" + "a" * 36, REPO), ("ghp_short", REPO), ("not a token", None), (None, None),
                                  (PAT, "../etc"), (PAT, "owner/repo/extra"), (PAT, "-x/y")):
            with self.subTest(repository=repository), self.assertRaises(gh.GitHubError):
                self.service.paste_token(token, repository)
        self.assertEqual(self.http.calls, [])

    def test_a_near_expiry_token_is_reported(self):
        soon = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S UTC")
        self.http.gets = token_answers(expires=soon)
        self.service.paste_token(PAT, REPO)
        self.assertEqual(self.service.check()["state"], "near_expiry")


def words(status):
    return {repo["full_name"]: repo["access"] for repo in status["repositories"]}


class GitRunnerCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.config = root / "config"
        self.share = root / "share"
        self.share.mkdir()
        self.repo = self.config / "house"
        self.repo.mkdir(parents=True)
        self.markers = root / "markers"
        self.markers.mkdir()
        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
        (self.repo / "README.md").write_text("house\n")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-q", "-m", "first")
        self.runner = self.make_runner(gh.GitRunner)

    def make_runner(self, base):
        remote = self.remote

        class LocalRemote(base):
            """Stands the local bare repository in for github.com: a test-only rewrite added after the overrides."""

            def env(self, credentialed=True):
                env = super().env(credentialed)
                count = int(env["GIT_CONFIG_COUNT"])
                for key, value in ((f"url.{remote.as_uri()}.insteadOf", f"https://github.com/{REPO}.git"),
                                   ("protocol.file.allow", "always")):
                    env[f"GIT_CONFIG_KEY_{count}"], env[f"GIT_CONFIG_VALUE_{count}"] = key, value
                    count += 1
                env["GIT_CONFIG_COUNT"] = str(count)
                env.update(GIT_ID)
                return env

            def origin_repository(self, repo):
                return REPO

        return LocalRemote(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share,
                           askpass="/bin/false", guard=str(WORKER / "push_guard.py"))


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
        self.commit("secrets_here.yaml", "api_password: Synthetic9Value42\n")
        result = self.runner.push(str(self.repo))
        self.assertFalse(result["ok"])
        self.assertIn("ABORT literal secret: secrets_here.yaml:1", result["text"])
        self.assertNotIn("guard: allow", result["text"])
        self.assertNotIn("Synthetic9Value42", result["text"])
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


if __name__ == "__main__":
    unittest.main()
