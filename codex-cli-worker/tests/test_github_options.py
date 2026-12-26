"""The three extra GitHub powers: off until an administrator turns them on, and never a change to how the sign-in works.

Every account, token and repository here is invented, and no request leaves the test.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_github_routes as routes  # noqa: E402  (as a module, so its tests do not run here again)
from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, OTHER, PAT, REPO, THREAD, Response, ServiceCase, app_answers, repo_item, token_answers,
)

import github_access as gh  # noqa: E402
import github_mcp  # noqa: E402

NAMES = ("pull_requests", "issues", "actions_read")
# The operations each switch opens, and the ones that need none.
OPENS = {"pull_requests": {"pr_list", "pr_view", "pr_open", "pr_comment"},
         "issues": {"issue_list", "issue_view", "issue_open", "issue_comment"}, "actions_read": {"checks"}}
ALWAYS = {"repos", "fetch", "pull", "push", "clone", "link"}
MINIMUM = {"contents": "write", "metadata": "read"}
EVERYTHING = {**MINIMUM, "pull_requests": "write", "issues": "write", "actions": "read"}


def switched_on(status):
    return [name for name in NAMES if status["options"][name]["on"]]


def grants(status):
    return {name: status["options"][name]["granted"] for name in NAMES}


def two_installations(second):
    """REPO in an installation that grants everything, OTHER in one with these permissions."""
    answers = app_answers()
    answers[gh.API + "/user/installations"] = Response(200, {"installations": [
        {"id": 7, "account": {"login": "example-owner"}, "permissions": EVERYTHING},
        {"id": 8, "account": {"login": "example-org"}, "permissions": second}]})
    answers[gh.API + "/user/installations/8/repositories"] = Response(200, {"repositories": [repo_item(OTHER)]})
    return answers


class OptionTests(ServiceCase):
    def connect(self, answers=None):
        self.http.gets = answers or app_answers()
        self.connect_app()

    def assert_git_works(self):
        self.assertEqual(self.service.status()["state"], "ok")
        self.assertTrue(self.service.can_work())
        self.assertEqual(self.service.connected_repositories(), [REPO])

    def test_a_state_file_of_0_5_1_has_every_option_off(self):
        self.service.store.write_credential("app", APP_TOKEN, None)
        self.service.store.write_state({
            "account": {"login": "example-owner"}, "permissions": MINIMUM, "permission_problem": None,
            "installations": [{"id": 7, "account": "example-owner", "permissions": MINIMUM}],
            "repositories": [{"full_name": REPO, "private": True, "push": True}],
            "expected": {"repositories": [REPO], "permissions": MINIMUM}, "missing": [], "extra": [],
            "last_check": {"at": "2026-12-20T10:00:00+00:00", "state": "ok", "reason": ""}})
        self.assertEqual(set(self.service.status()["options"]), set(NAMES))
        self.assertEqual(switched_on(self.service.status()), [])
        self.assert_git_works()
        self.assertEqual(switched_on(self.service.check()), [])
        self.assert_git_works()

    def test_a_switch_stays_on_until_it_is_turned_off_or_the_sign_in_ends(self):
        self.connect()
        self.assertEqual(switched_on(self.service.set_option("issues", True)), ["issues"])
        self.service.set_option("actions_read", True)
        self.assertEqual(switched_on(self.service.set_option("issues", False)), ["actions_read"])
        self.assertEqual(switched_on(self.service.check()), ["actions_read"])
        self.assertEqual(switched_on(self.service.disconnect()), [])
        self.connect()
        self.assertEqual(switched_on(self.service.status()), [])

    def test_only_the_same_account_keeps_the_switches(self):
        for account, expected in ((1, ["issues"]), (2, [])):
            with self.subTest(account=account):
                self.service.store.clear()
                self.connect()
                self.service.set_option("issues", True)
                self.http.gets[gh.API + "/user"] = Response(200, {"login": "example-owner", "id": account})
                self.service._complete_app(APP_TOKEN)
                self.assertEqual(switched_on(self.service.status()), expected)

    def test_a_wrong_name_or_type_and_no_sign_in_are_refused(self):
        with self.assertRaises(gh.GitHubError):
            self.service.set_option("issues", True)
        self.connect()
        for option, on in (("contents", True), (None, True), (["issues"], True), ("issues", 1), ("issues", "true"),
                           ("issues", None)):
            with self.subTest(option=option, on=on), self.assertRaises(gh.GitHubError):
                self.service.set_option(option, on)
        self.assertEqual(switched_on(self.service.status()), [])

    def test_the_tools_socket_cannot_turn_one_on(self):
        self.connect()
        change = {"option": "issues", "on": True}
        for payload in (change, {**change, "thread_id": THREAD},
                        *({"operation": name, "arguments": change, "thread_id": THREAD}
                          for name in ("options", "set_option", "repos"))):
            with self.subTest(payload=payload):
                self.assertFalse(self.service.answer(json.dumps(payload).encode())["ok"])
                self.assertEqual(switched_on(self.service.status()), [])

    def test_granted_is_what_the_app_holds(self):
        cases = (
            ("the minimum only", MINIMUM, (False, False, False)),
            ("everything", EVERYTHING, (True, True, True)),
            ("read where write is needed", {**EVERYTHING, "issues": "read"}, (True, False, True)),
            ("more than is needed", {**EVERYTHING, "actions": "write"}, (True, True, True)),
        )
        for name, permissions, expected in cases:
            with self.subTest(name=name):
                self.service.store.clear()
                self.connect(app_answers(permissions=permissions))
                for option in NAMES:
                    self.service.set_option(option, True)
                self.assertEqual(grants(self.service.check()), dict(zip(NAMES, expected)))
                self.assert_git_works()
                self.assertEqual((self.events, self.notices), ([], []))

    def test_the_installation_of_the_repository_decides(self):
        self.connect(two_installations(MINIMUM))
        self.service.set_option("issues", True)
        self.assertFalse(self.service.status()["options"]["issues"]["granted"])  # none picked, and the two differ
        for picked, granted in ((REPO, True), (OTHER, False)):  # the second pick makes it both
            self.service.pick(picked)
            self.assertIs(self.service.status()["options"]["issues"]["granted"], granted)
        self.service.require("issues", REPO)
        with self.assertRaises(gh.GitHubError):
            self.service.require("issues", OTHER)

    def test_a_token_does_not_say_what_it_was_granted(self):
        self.http.gets = token_answers()
        self.service.paste_token(PAT, REPO)
        self.assertEqual(grants(self.service.set_option("issues", True)), dict.fromkeys(NAMES))
        self.service.require("issues")

    def test_require_refuses_before_any_request(self):
        for permissions, on, refused in ((EVERYTHING, False, "are off"), (MINIMUM, True, "has not granted"),
                                         (EVERYTHING, True, None)):
            for option in NAMES:
                with self.subTest(option=option, on=on, refused=refused):
                    self.service.store.clear()
                    self.connect(app_answers(permissions=permissions))
                    self.service.set_option(option, on)
                    self.http.calls.clear()
                    if refused:
                        with self.assertRaisesRegex(gh.GitHubError, refused):
                            self.service.require(option)
                    else:
                        self.service.require(option)
                    self.assertEqual(self.http.calls, [])

    def test_a_switch_that_is_off_sends_nobody_to_a_setting(self):
        self.connect(app_answers(permissions=EVERYTHING))
        for option in NAMES:
            with self.subTest(option=option):
                with self.assertRaises(gh.GitHubError) as refused:
                    self.service.require(option, REPO)
                self.assertNotIn("Settings", str(refused.exception))


class ListedToolTests(ServiceCase):
    """What Codex is offered, asked over the worker's own socket."""

    def setUp(self):
        super().setUp()
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # The Home Assistant test plugin blocks sockets: allow the Unix socket only, the network stays blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        path = self.root / "github.sock"
        listener = self.service.serve(path)
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        replaced = patch.object(github_mcp, "SOCKET", str(path))
        replaced.start()
        self.addCleanup(replaced.stop)

    def assert_offered(self, expected):
        listed = {tool["name"]: tool for tool in github_mcp.respond({"method": "tools/list"})["tools"]}
        operations = {name: set(tool["inputSchema"]["properties"].get("operation", {"enum": ["push"]})["enum"])
                      for name, tool in listed.items()}
        writing = expected & set(gh.WRITES)
        self.assertEqual(operations, {"github_git": expected - writing - {"push"}, "github_push": {"push"},
                                      **({"github_write": writing} if writing else {})})
        whole = json.dumps(listed)
        named = {name for names in OPENS.values() for name in names if name in whole}
        self.assertEqual(named, expected - ALWAYS)  # also in the description and in each value's own

    def test_an_operation_is_listed_only_while_its_switch_is_on(self):
        self.assert_offered(ALWAYS)  # not connected
        self.connect_app()
        for on in ((), ("pull_requests",), ("issues",), ("actions_read",), NAMES, ()):
            with self.subTest(on=on):
                for option in NAMES:
                    self.service.set_option(option, option in on)
                self.assert_offered(ALWAYS.union(*(OPENS[option] for option in on)))

    def test_the_git_operations_stay_listed_when_the_worker_does_not_answer(self):
        self.connect_app()
        self.service.set_option("issues", True)
        with patch.object(github_mcp, "SOCKET", str(self.root / "missing.sock")):
            self.assert_offered(ALWAYS)


class OptionRouteTests(unittest.TestCase):
    ingress = routes.GitHubRouteTests.ingress

    def setUp(self):
        routes.GitHubRouteTests.setUp(self)
        self.service._complete_app(APP_TOKEN)

    def test_only_an_administrator_and_only_a_known_option(self):
        good = {"option": "issues", "on": True}
        cases = (
            ("no administrator", "synthetic-user", good, 403, []),
            ("another name", "synthetic-admin", {**good, "option": "contents"}, 400, []),
            ("another type", "synthetic-admin", {**good, "on": "true"}, 400, []),
            ("no values", "synthetic-admin", {}, 400, []),
            ("on", "synthetic-admin", good, 200, ["issues"]),
            ("off", "synthetic-admin", {**good, "on": False}, 200, []),
        )
        for name, user, body, code, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.ingress("POST", "/github/options", user=user, body=body).status_code, code)
                self.assertEqual(switched_on(self.service.status()), expected)


if __name__ == "__main__":
    unittest.main()
