"""The GitHub sign-in's worker side: the store, the device sign-in, the access check and git for Codex.

Every token, code and account here is invented. No test reaches GitHub: the HTTP calls go to a fake, and the
git tests push to a local bare repository that stands in for github.com. The git runner and push tests are in
test_github_access_more.py, cut so each file stays under 1,000 lines; the helpers, constants and base cases stay
here, and that file imports them.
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
import github_mcp  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
