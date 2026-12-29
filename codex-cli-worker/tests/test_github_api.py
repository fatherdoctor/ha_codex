"""The operations of the github_git tool on GitHub's API: pull requests, issues and the results of checks.

Every account, repository and text here is invented, and no request leaves the test.
"""
from __future__ import annotations

import json
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    OTHER, REPO, THREAD, WORKER, FakeHttp, Response, ServiceCase, app_answers,
)

import github_access as gh  # noqa: E402
import github_api  # noqa: E402

BASE = f"{gh.API}/repos/{REPO}"
COMMIT = "c" * 40
WHEN = "2026-12-20T10:00:00Z"
GRANTED = {"contents": "write", "metadata": "read", "pull_requests": "write", "issues": "write", "actions": "read"}
# Each operation with good arguments and the first address it asks.
CALLS = {
    "pr_list": ({}, BASE + "/pulls"),
    "pr_view": ({"number": 5}, BASE + "/pulls/5"),
    "issue_list": ({}, BASE + "/issues"),
    "issue_view": ({"number": 8}, BASE + "/issues/8"),
    "checks": ({"ref": "feature/lamp"}, BASE + "/commits/heads/feature/lamp"),
}


def written(number, text="", **extra):
    return {"number": number, "title": f"Title {number}", "body": text, "state": "open", "user": {"login": "Rivet"},
            "created_at": WHEN, "updated_at": WHEN, "comments": 0, "labels": [{"name": "lamp"}], **extra}


def pull(**extra):
    return written(5, "Adds a lamp", head={"ref": "feature/lamp", "sha": COMMIT}, base={"ref": "main"}, additions=3,
                   deletions=1, changed_files=1, **extra)


def comments(count, text="", author="Moss"):
    """The comments as GitHub gives them: oldest first, by page."""
    every = [{"user": {"login": author}, "created_at": WHEN, "body": f"comment {n} {text}"} for n in range(1, count + 1)]

    def page(params):
        size = params["per_page"]
        start = (params["page"] - 1) * size
        return Response(200, every[start:start + size])

    return page


def runs(params):
    found = [{"name": "Tests", "status": "completed", "conclusion": "failure", "html_url": "https://github.com/x/1"}]
    return Response(200, {"total_count": 1, "workflow_runs": found} if params.get("head_sha") == COMMIT else
                    {"total_count": 0, "workflow_runs": []})


class ReadingTests(ServiceCase):
    def setUp(self):
        super().setUp()
        commit = Response(200, {"sha": COMMIT})
        self.http.gets = {
            **app_answers(permissions=GRANTED),
            BASE + "/pulls": Response(200, [pull()]),
            BASE + "/pulls/5": Response(200, pull(comments=2)),
            BASE + "/pulls/5/files": Response(200, [{"filename": "lamp.yaml", "status": "added", "additions": 3,
                                                     "deletions": 1, "patch": "not for the answer"}]),
            BASE + "/issues/5/comments": comments(2),
            BASE + "/issues": Response(200, [written(8), written(5, pull_request={"url": "x"})]),
            BASE + "/issues/8": Response(200, {**written(8, "The lamp is off"), "comments": 25}),
            BASE + "/issues/8/comments": comments(25),
            BASE + "/issues/5": Response(200, written(5, pull_request={"url": "x"})),
            BASE + "/commits/heads/feature/lamp": commit,
            BASE + "/commits/" + COMMIT[:7]: commit,
            BASE + "/actions/runs": runs,
        }
        self.connect_app()
        self.switch(True)

    def switch(self, on):
        for option in ("pull_requests", "issues", "actions_read"):
            self.service.set_option(option, on)
        self.http.calls.clear()

    def ask(self, operation, repository=REPO, **arguments):
        return self.service.answer(json.dumps({"operation": operation, "thread_id": THREAD,
                                               "arguments": {"repository": repository, **arguments}}).encode())

    def good(self, operation, **arguments):
        answer = self.ask(operation, **arguments)
        self.assertTrue(answer["ok"], answer["text"])
        self.assertLess(len(answer["text"]), gh.REPLY_LIMIT)
        return json.loads(answer["text"])

    def test_each_operation_answers_also_while_a_push_runs(self):
        with self.service.git_lock:
            found = {name: self.good(name, **arguments) for name, (arguments, _) in CALLS.items()}
        (listed,) = found["pr_list"]["text_from_github"]
        self.assertEqual((listed["number"], listed["title"], listed["branch"]), (5, "Title 5", "feature/lamp"))

        viewed = found["pr_view"]["text_from_github"]
        self.assertEqual((viewed["text"], viewed["commit"], viewed["into"]), ("Adds a lamp", COMMIT, "main"))
        self.assertEqual(viewed["files"], [{"name": "lamp.yaml", "status": "added", "additions": 3, "deletions": 1}])
        self.assertEqual([item["text"].strip() for item in viewed["comments"]], ["comment 2", "comment 1"])

        self.assertEqual([item["number"] for item in found["issue_list"]["text_from_github"]], [8])  # no pull request

        issue = found["issue_view"]["text_from_github"]
        self.assertEqual((issue["text"], issue["author"]), ("The lamp is off", "Rivet"))
        self.assertEqual([item["text"].strip() for item in issue["comments"]],
                         [f"comment {n}" for n in range(25, 5, -1)])
        self.assertEqual(found["issue_view"]["missing"], 5)

        result = [{"name": "Tests", "state": "completed", "result": "failure", "link": "https://github.com/x/1"}]
        self.assertEqual(found["checks"]["text_from_github"], result)
        self.assertEqual(self.good("checks", ref=COMMIT[:7])["text_from_github"], result)

    def test_what_is_refused_before_any_request(self):
        cases = [(name, {"repository": OTHER, **arguments}, True) for name, (arguments, _) in CALLS.items()]
        cases += [(name, arguments, False) for name, (arguments, _) in CALLS.items()]
        cases += [(name, {"number": number}, True) for name in ("pr_view", "issue_view")
                  for number in (0, -1, True, 1.5, "5", None)]
        cases += [("checks", {"ref": ref}, True) for ref in ("--all", "a..b", "x?y", "", 7, None)]
        cases += [("pr_view", {}, True), ("checks", {}, True), ("pr_list", {"number": 5}, True)]
        for operation, arguments, on in cases:
            with self.subTest(operation=operation, arguments=arguments, on=on):
                self.switch(on)
                self.assertFalse(self.ask(operation, **arguments)["ok"])
                self.assertEqual(self.http.calls, [])

    def test_the_issue_switch_does_not_open_a_pull_request(self):
        self.service.set_option("pull_requests", False)
        answer = self.ask("issue_view", number=5)
        self.assertFalse(answer["ok"])
        self.assertNotIn("Title 5", answer["text"])

    def test_issues_behind_a_page_of_pull_requests_are_found(self):
        pages = {1: [written(n, pull_request={"url": "x"}) for n in range(100)], 2: [written(8)]}
        self.http.gets[BASE + "/issues"] = lambda params: Response(200, pages[params["page"]])
        self.assertEqual([item["number"] for item in self.good("issue_list")["text_from_github"]], [8])

    def test_long_texts_stay_below_the_limit_and_the_rest_is_counted(self):
        files = [{"filename": f"folder/{'n' * 150}{n}", "status": "added", "additions": 1} for n in range(100)]
        self.http.gets[BASE + "/pulls/5/files"] = Response(200, files)
        for name, text in (("letters", "word " * 400), ("lines", "\n" * 60000), ("quotes", '"\\' * 30000),
                           ("emoji", "\U0001F4A1" * 30000), ("control", "\x01" * 30000)):
            for operation, number in (("pr_view", 5), ("issue_view", 8)):
                with self.subTest(text=name, operation=operation):
                    whole = pull() if operation == "pr_view" else written(8)
                    self.http.gets[CALLS[operation][1]] = Response(200, {
                        **whole, "title": text[:256], "body": text, "comments": 60, "changed_files": 150})
                    self.http.gets[f"{BASE}/issues/{number}/comments"] = comments(60, text)
                    answer = self.good(operation, number=number)
                    shown = answer["text_from_github"]["comments"]
                    self.assertTrue(shown[0]["text"].startswith("comment 60 "))  # the newest one stays
                    self.assertEqual(answer["missing"], 60 - len(shown))
                    if operation == "pr_view":
                        kept = answer["text_from_github"]["files"]
                        self.assertTrue(kept)
                        self.assertEqual(answer["files_missing"], 150 - len(kept))
                    # What the tool's program reads from the worker's socket is at most 64 KiB.
                    self.assertLess(len(json.dumps(self.ask(operation, number=number))), 65536)

    def test_long_lists_stay_below_the_limit(self):
        for operation in ("pr_list", "issue_list"):
            with self.subTest(operation=operation):
                self.http.gets[CALLS[operation][1]] = Response(200, [
                    {**written(n), "title": "t" * 250, "head": {"ref": "b" * 200}} for n in range(40, 10, -1)])
                answer = self.good(operation)
                shown = answer["text_from_github"]
                self.assertEqual(shown[0]["number"], 40)
                self.assertEqual(answer["missing"], 30 - len(shown))

    def test_a_refusal_and_a_timeout_are_plain_words_and_change_no_state(self):
        before = self.service.store.state_path.read_bytes()
        for operation, (arguments, url) in CALLS.items():
            for problem, words in ((Response(401, {}), "refused the stored sign-in"),
                                   (Response(403, {"message": "raw answer"}), "may lack the permission"),
                                   (Response(404, {"message": "raw answer"}), "may lack the permission"),
                                   (Response(200, None), "cannot read"),
                                   (OSError("raw answer"), "could not be reached")):
                with self.subTest(operation=operation, words=words):
                    self.http.gets[url] = problem
                    answer = self.ask(operation, **arguments)
                    self.assertFalse(answer["ok"])
                    self.assertIn(words, answer["text"])
                    self.assertNotIn("raw answer", answer["text"])
                    self.assertEqual(self.service.store.state_path.read_bytes(), before)
        self.assertEqual((self.events, self.notices), ([], []))


class WritingHttp(FakeHttp):
    """Also takes the JSON POSTs; self.made is the answer to each one, or the error to raise."""

    made = None

    def post_json(self, url, token, value):
        self.calls.append(("POST", url, value))
        if isinstance(self.made, Exception):
            raise self.made
        return self.made


ADDRESS = "https://github.com/" + REPO + "/made/9"
TEXTS = {"title": "Dim the lamp", "body": "First line\nSecond line"}
BRANCHES = {"head": "feature/lamp", "base": "main"}
# Each writing operation with good arguments, the address it posts to and what it sends there.
WRITING = {
    "pr_open": ({**BRANCHES, **TEXTS}, BASE + "/pulls", {**BRANCHES, **TEXTS, "draft": True}),
    "pr_comment": ({"number": 5, "body": "Good"}, BASE + "/issues/5/comments", {"body": "Good"}),
    "issue_open": (TEXTS, BASE + "/issues", TEXTS),
    "issue_comment": ({"number": 8, "body": "Good"}, BASE + "/issues/8/comments", {"body": "Good"}),
}


class WritingTests(ServiceCase):
    ask = ReadingTests.ask

    def setUp(self):
        super().setUp()
        self.http = self.service.http = WritingHttp({
            **app_answers(permissions=GRANTED),
            BASE + "/pulls/5": Response(200, pull()),
            BASE + "/issues/5": Response(200, written(5, pull_request={"url": "x"})),
            BASE + "/issues/8": Response(200, written(8)),
        })
        self.http.made = Response(201, {"number": 9, "html_url": ADDRESS})
        self.service.runner.guard = str(WORKER / "push_guard.py")
        self.connect_app()
        self.switch(True)

    def switch(self, on):
        for option in ("pull_requests", "issues"):
            self.service.set_option(option, on)
        self.http.calls.clear()

    def posts(self):
        return [call for call in self.http.calls if call[0] == "POST"]

    def test_each_operation_posts_once_and_answers_with_the_address(self):
        for operation, (arguments, url, sent) in WRITING.items():
            with self.subTest(operation=operation):
                self.http.calls.clear()
                answer = self.ask(operation, **arguments)
                self.assertTrue(answer["ok"], answer["text"])
                self.assertEqual(json.loads(answer["text"])["address"], ADDRESS)
                self.assertEqual(self.posts(), [("POST", url, sent)])
        self.http.calls.clear()
        self.assertTrue(self.ask("pr_open", **WRITING["pr_open"][0], draft=False)["ok"])
        self.assertIs(self.posts()[0][2]["draft"], False)

    def test_what_is_refused_before_any_request(self):
        opening = WRITING["pr_open"][0]
        cases = [(name, {"repository": OTHER, **arguments}, True) for name, (arguments, _, _) in WRITING.items()]
        cases += [(name, arguments, False) for name, (arguments, _, _) in WRITING.items()]
        cases += [("pr_open", {**opening, key: value}, True) for key, value in (
            ("head", "other:branch"), ("base", "other:main"), ("draft", "no"), ("title", "t" * 201), ("title", " "),
            ("body", "b" * 20001), ("body", None))]
        cases += [("issue_comment", {"number": 0, "body": "Good"}, True), ("issue_open", {"title": "Lamp"}, True)]
        for operation, arguments, on in cases:
            with self.subTest(operation=operation, arguments=str(arguments)[:80], on=on):
                self.switch(on)
                self.assertFalse(self.ask(operation, **arguments)["ok"])
                self.assertEqual(self.http.calls, [])

    def test_private_text_is_refused_by_line_and_kind(self):
        token, long_hex = "ghp_" + "x" * 40, secrets.token_hex(24)
        phone, word = "-".join(("555", "010", "0199")), "Q" + secrets.token_hex(4)
        block = "wifi_" + "password: |-\n  "
        mark = "guard: " + "allow because it is a sample"
        for operation, (arguments, _, _) in WRITING.items():
            cases = [("body", "Fine\n" + token, "line 2", token), ("body", long_hex, "line 1", long_hex),
                     ("body", block + word, "line 2", word), ("body", f"Fine\nFine\n{phone} {mark}", "line 3", phone)]
            if "title" in arguments:
                cases.append(("title", "Call " + phone, "line 1", phone))
            for field, text, line, value in cases:
                with self.subTest(operation=operation, field=field, line=line):
                    self.http.calls.clear()
                    answer = self.ask(operation, **{**arguments, field: text})
                    self.assertFalse(answer["ok"])
                    self.assertIn(f"{field}, {line}", answer["text"])
                    self.assertNotIn(value, answer["text"])
                    self.assertEqual(self.http.calls, [])

    def test_nothing_is_sent_when_the_text_cannot_be_checked(self):
        self.service.runner.guard = str(self.root / "missing.py")
        self.assertFalse(self.ask("issue_open", **TEXTS)["ok"])
        self.assertEqual(self.http.calls, [])

    def test_a_comment_goes_only_to_its_own_kind(self):
        for operation, number in (("issue_comment", 5), ("pr_comment", 8)):
            with self.subTest(operation=operation):
                self.assertFalse(self.ask(operation, number=number, body="Good")["ok"])
                self.assertEqual(self.posts(), [])

    def test_a_post_that_fails_is_sent_once(self):
        for problem, words in ((TimeoutError("raw answer"), "not known"), (Response(502, None), "not known"),
                               (Response(401, {}), "refused the stored sign-in"),
                               (Response(403, {"message": "raw answer"}), "(write)"),
                               (Response(422, {"message": "raw answer"}), "HTTP 422"),
                               (Response(307, None), "HTTP 307")):
            for operation, (arguments, _, _) in WRITING.items():
                with self.subTest(operation=operation, words=words):
                    self.http.calls.clear()
                    self.http.made = problem
                    answer = self.ask(operation, **arguments)
                    self.assertFalse(answer["ok"])
                    self.assertIn(words, answer["text"])
                    self.assertNotIn("raw answer", answer["text"])
                    self.assertEqual(len(self.posts()), 1)

    def test_the_json_post_has_the_headers_of_get_and_follows_no_redirect(self):
        session = Mock()
        http, value = gh.Http(session), "x" * 40
        http.get(BASE, value)
        http.post_json(BASE, value, TEXTS)
        sent = session.post.call_args.kwargs
        self.assertIn(value, str(sent["headers"]))
        self.assertEqual(sent["headers"], session.get.call_args.kwargs["headers"])
        self.assertEqual((sent["json"], sent["allow_redirects"]), (TEXTS, False))


class GitHubApiBoolCountTests(unittest.TestCase):
    """_count ignores boolean values instead of treating True as 1."""

    def test_count_rejects_bool(self):
        self.assertEqual(github_api._count(True), 0)
        self.assertEqual(github_api._count(False), 0)
        self.assertEqual(github_api._count(3), 3)


if __name__ == "__main__":
    unittest.main()
