"""The GitHub sign-in's worker side: the store, the device sign-in, the access check and git for Codex.

Every token, code and account here is invented. No test reaches GitHub: the HTTP calls go to a fake, and the
git tests push to a local bare repository that stands in for github.com. The helpers, fakes and base classes stay
here, and the git tests are in two files cut from here: test_github_access_one_writable_repository_is_enough.py
and test_github_access_clone_link.py.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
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

    def test_an_answer_that_github_cannot_give_now_counts_as_one_of_three_tries(self):
        passing = [
            ("500", Response(500, {})), ("502 with no JSON", Response(502)), ("429", Response(429, {})),
            ("403, no requests remain", Response(403, {}, {"X-RateLimit-Remaining": "0"})),
            ("403, wait first", Response(403, {}, {"Retry-After": "60"})),
            ("403, the message names the limit", Response(403, {"message": "You have exceeded a secondary rate limit."})),
        ]
        for url in (gh.API + "/user", gh.API + "/user/installations"):
            for name, answer in passing:
                with self.subTest(url=url, name=name):
                    self.service.disconnect()
                    self.http.gets = app_answers()
                    self.connect_app()
                    broken = {**app_answers(), url: answer}
                    for _ in range(2):
                        self.assertEqual(self.check_with(broken)["state"], "ok")
                        self.assertEqual(self.service.connected_repositories(), [REPO])
                    self.assertEqual(self.check_with(broken)["state"], "failed")
                    self.assertEqual(len(self.events), 1)
                    self.assertEqual(self.check_with(app_answers())["state"], "ok")
                    self.assertEqual(self.service.connected_repositories(), [REPO])

    def test_a_403_that_is_no_rate_limit_is_failed_at_once(self):
        self.connect_app()
        refused = Response(403, {"message": "Forbidden"}, {"X-RateLimit-Remaining": "4999"})
        self.assertEqual(self.check_with({gh.API + "/user": refused})["state"], "failed")

    def test_a_rate_limit_on_one_repository_is_no_verdict_about_it(self):
        self.http.gets = {**listing(repo_item(OTHER)),
                          f"{gh.API}/repos/{REPO}": Response(403, {}, {"X-RateLimit-Remaining": "0"})}
        live = gh.inspect_access(self.http, PAT, "token", REPO)
        self.assertEqual(live["unread"], {REPO: 403})

    def test_codex_is_told_that_a_failed_check_is_not_a_missing_sign_in(self):
        ask = {"operation": "repos", "arguments": {}, "thread_id": THREAD}
        missing = self.service.dispatch(ask)
        self.connect_app()
        for _ in range(gh.FAILURES_BEFORE_FAILED):
            self.check_with({gh.API + "/user": OSError("synthetic network error")})
        failed = self.service.dispatch(ask)
        self.assertEqual((missing["ok"], failed["ok"]), (False, False))
        self.assertIn("not connected", missing["text"])
        self.assertNotIn("not connected", failed["text"])
        self.assertIn("still stored", failed["text"])

    def test_a_refused_sign_in_is_expired_when_its_stored_date_is_past(self):
        now = datetime.now(timezone.utc)
        cases = [("past", now - timedelta(days=1), "expired"), ("later", now + timedelta(days=30), "revoked"),
                 ("no date", None, "revoked")]
        for name, expires, state in cases:
            with self.subTest(name=name):
                self.service.disconnect()
                self.http.gets = token_answers()
                self.service.paste_token(PAT, REPO)
                self.service.store.write_credential("token", PAT, gh.iso(expires))
                self.service.store.write_state({**self.service.store.read_state(), "expires_at": gh.iso(expires)})
                self.assertEqual(self.check_with({gh.API + "/user": Response(401, {})})["state"], state)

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


class PlainWordsTests(ServiceCase):
    """An answer that is not a success gets a plain sentence: never an HTTP code, never the token, never the
    answer's own text. The state keeps its codes; only what the user reads changes."""

    def test_each_answer_gets_its_sentence(self):
        answer_text = "synthetic answer text"
        cases = [
            ("a 403 that is no rate limit",
             {**listing(), gh.API + "/user": Response(403, {"message": answer_text}, {"X-RateLimit-Remaining": "4999"})},
             gh.GitHubError, "GitHub refused the request for the account."),
            ("a 429", {**listing(), gh.API + "/user": Response(429, {"message": answer_text})},
             gh.Unreachable, "GitHub cannot answer now for the account."),
            ("a 503", {**listing(), gh.API + "/user": Response(503, {"message": answer_text})},
             gh.Unreachable, "GitHub cannot answer now for the account."),
            ("a repository GitHub does not return",
             {**listing(), f"{gh.API}/repos/{REPO}": Response(404, {"message": answer_text})},
             None, f"the token cannot read {REPO}"),
        ]
        for name, answers, error, sentence in cases:
            with self.subTest(name=name):
                self.http.gets = answers
                if error is None:
                    live = gh.inspect_access(self.http, PAT, "token", REPO)
                    shown = live["permission_problem"]
                else:
                    with self.assertRaises(error) as raised:
                        gh.inspect_access(self.http, PAT, "token", REPO)
                    self.assertIs(type(raised.exception), error)  # a passing answer stays Unreachable, a refusal a GitHubError
                    shown = str(raised.exception)
                self.assertEqual(shown, sentence)
                self.assertNotIn(PAT, shown)
                self.assertNotIn(answer_text, shown)


class PageWordsTests(unittest.TestCase):
    """The page's one map from the worker's state codes to sentences, and the places that read it: Reason,
    Access and Last check, and the fallback that shows an unknown code as it is. Running the page needs a
    browser (tests/browser_github_words.cjs covers the card there); this reads the script as text, as the
    other page tests do, so a run without a browser still turns red when the map or one of its uses goes."""

    def setUp(self):
        self.page = (WORKER / "web" / "assets" / "chat-connections.js").read_text(encoding="utf-8")

    def test_the_map_and_its_uses_stay(self):
        entries = [
            ('"read only"', "This sign-in is read only and cannot change a repository"),
            ('"no Contents access"', "GitHub gave the sign-in no access to Contents; change it on GitHub"),
            ('"no Metadata read"', "GitHub gave the sign-in no read of Metadata; change it on GitHub"),
            ('"no repo scope"', "The token has no repo scope; add it on GitHub"),
            ('"the App is not installed on any repository"', "The App is not installed on any repository; install it on GitHub"),
            ('"no repository is reached"', "GitHub shared no repository with the sign-in; choose one on GitHub"),
            ('"repositories removed"', "A repository in use is no longer reached by this sign-in"),
            ('"unreachable"', "The last check did not reach GitHub"),
        ]
        for code, sentence in entries:
            with self.subTest(code=code):
                self.assertIn(f"{code}: \"{sentence}\"", self.page)
        uses = [
            ("the map is declared", "const GITHUB_CODE_WORDS = {"),
            ("an unknown code falls back to itself", "return GITHUB_CODE_WORDS[text] || text;"),
            ("Reason shows the mapped sentence", 'const reason = githubCodeWords(github.last_check.reason).replace(/\\.$/, "");'),
            ("Access shows the mapped sentence", "? githubCodeWords(github.permission_problem)"),
            ("Last check shows the mapped sentence", "github.last_check.reason ? `: ${githubCodeWords(github.last_check.reason, github.last_check.state)}`"),
        ]
        for what, line in uses:
            with self.subTest(what=what):
                self.assertIn(line, self.page)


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
                env[f"GIT_CONFIG_KEY_{count}"] = f"url.{remote.as_uri()}.insteadOf"
                env[f"GIT_CONFIG_VALUE_{count}"] = f"https://github.com/{REPO}.git"
                env["GIT_CONFIG_COUNT"] = str(count + 1)
                env["GIT_ALLOW_PROTOCOL"] = "file"  # the runner itself allows https only
                env.update(GIT_ID)
                return env

            def origin_repository(self, repo):
                return REPO

        return LocalRemote(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share,
                           askpass="/bin/false", guard=str(WORKER / "push_guard.py"))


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


class GitHubServiceStatusRaceTests(unittest.TestCase):
    """GitHubService.status and current_state read a consistent snapshot without blocking on service.lock."""

    def test_status_does_not_tear_state_and_credential_on_concurrent_disconnect(self):
        with tempfile.TemporaryDirectory() as folder:
            service = gh.GitHubService(Path(folder))
            service.store.write_credential("token", "synthetic-token", None)
            service.store.write_state({
                "account": {"login": "octocat"},
                "repositories": [{"full_name": "octocat/home", "private": False, "push": True, "access": "Read and write"}],
                "picked": ["octocat/home"],
                "last_check": {"at": "2026-12-29T00:00:00+00:00", "state": "ok", "reason": ""},
            })

            original_read_state = service.store.read_state
            disconnect_thread = None

            def race_on_first_read():
                nonlocal disconnect_thread
                result = original_read_state()
                if disconnect_thread is None:
                    disconnect_thread = threading.Thread(target=service.disconnect, daemon=True)
                    disconnect_thread.start()
                    # If status() does not hold store.lock, disconnect() clears credential/state between reads.
                    disconnect_thread.join(timeout=0.1)
                return result

            with patch.object(service.store, "read_state", side_effect=race_on_first_read):
                snapshot = service.status()

            assert disconnect_thread is not None
            disconnect_thread.join(timeout=2)

            if snapshot["state"] == "disconnected":
                self.assertIsNone(snapshot["account"])
                self.assertEqual(snapshot["repositories"], [])
            else:
                self.assertEqual(snapshot["state"], "ok")
                self.assertEqual(snapshot["kind"], "token")
                self.assertEqual(snapshot["account"], {"login": "octocat"})

    def test_status_does_not_lose_flow_between_public_and_deadline_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            service = gh.GitHubService(Path(folder))

            threads: list[threading.Thread] = []

            class RacingFlow:
                deadline = time.monotonic() + 300

                @property
                def public(self):
                    t = threading.Thread(target=service.disconnect, daemon=True)
                    threads.append(t)
                    t.start()
                    t.join(timeout=0.05)
                    return {"status": "waiting_for_user", "user_code": "ABCD-EFGH2",
                            "verification_uri": "https://github.com/login/device",
                            "expires_at": "2026-12-29T01:00:00+00:00", "error": ""}

                def cancel(self):
                    pass

            service.flow = RacingFlow()
            snapshot = service.status()
            for t in threads:
                t.join(timeout=2)
            self.assertEqual(snapshot["flow"]["status"], "waiting_for_user")
            self.assertIn("expires_in", snapshot["flow"])

    def test_status_answers_while_service_lock_is_held(self):
        with tempfile.TemporaryDirectory() as folder:
            service = gh.GitHubService(Path(folder))
            entered = threading.Event()
            release = threading.Event()

            def hold_lock():
                with service.lock:
                    entered.set()
                    release.wait(timeout=5)

            holder = threading.Thread(target=hold_lock, daemon=True)
            holder.start()
            self.assertTrue(entered.wait(timeout=2))
            result_box: list[dict] = []
            try:
                reader = threading.Thread(target=lambda: result_box.append(service.status()), daemon=True)
                reader.start()
                reader.join(timeout=1.5)
                self.assertFalse(reader.is_alive(), "status() blocked while service.lock was held")
                self.assertEqual(result_box[0]["state"], "disconnected")
            finally:
                release.set()
                holder.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
