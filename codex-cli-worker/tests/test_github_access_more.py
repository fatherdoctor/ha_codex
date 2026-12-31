"""The device sign-in: the codes it posts, the answers GitHub gives, and what the store keeps of them.

Cut from test_github_access.py, which keeps the helpers, fakes and base classes; this file takes what it needs from
it, so that no test runs twice. Every token, code and account here is invented; no test reaches GitHub, the HTTP
calls go to the fake in test_github_access.py.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, CLASSIC, CONFIGURE_URL, PAT, REPO, ServiceCase, Response, app_answers, token_answers,
)

import github_access as gh  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
