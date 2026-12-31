"""A question that a tool server asks itself waits as a record until the owner answers it, behind QUESTION_CARDS."""

from __future__ import annotations

import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from test_approvals import server  # first: it puts the worker folder on the import path
import approvals
import test_approvals_approval_api as approval_api
import test_tool_card
from approvals import COMMAND_APPROVAL, FILE_APPROVAL, PERMISSIONS_APPROVAL, TOOL_APPROVAL

HIDDEN = "hidden-secret"  # The stand-in redact of test_tool_card hides this word.
MARK = chr(0x202E)  # Sets the reading direction; made here, so this file holds no such mark.
FIELDS = {
    "room": {"type": "string", "title": "Room", "description": "Where it is", "minLength": 2, "maxLength": 20},
    "level": {"type": "number", "title": "Level", "minimum": 0, "maximum": 1.5, "default": 0.5},
    "count": {"type": "integer", "title": "Count", "minimum": 1, "maximum": 5},
    "quiet": {"type": "boolean", "title": "Quiet", "default": False},
    "color": {"type": "string", "title": "Color", "oneOf": [{"const": "r", "title": "Red"}, {"const": "g", "title": "Green"}]},
}
GOOD = {"room": "Kitchen", "level": 1, "count": 2, "quiet": True, "color": "g"}
LINK = "https://example.test/start?step=1"


def form(fields=None, required=("room",), **extra):
    """A requested schema in the form of Codex's McpElicitationSchema."""
    return {"type": "object", "properties": FIELDS if fields is None else fields, "required": list(required), **extra}


def one(**field):
    """The overrides for a form of one field that is not required."""
    return {"requestedSchema": form({"value": field}, required=())}


def question_params(**overrides):
    """The request Codex sends when a tool server asks its own question."""
    return {"threadId": "thread", "turnId": "turn", "serverName": "example_tool", "mode": "form", "_meta": None,
            "message": "Which lamp do you mean?", "requestedSchema": form(), **overrides}


def link_params(url=LINK, **overrides):
    """The same request with a link in place of a form."""
    params = question_params(mode="url", url=url, elicitationId="question-1", **overrides)
    del params["requestedSchema"]
    return params


class QuestionCardTests(unittest.TestCase):
    """The session holds, answers, refuses and expires a tool's own question."""

    record = test_tool_card.ToolCardTests.record

    def setUp(self):
        test_tool_card.ToolCardTests.setUp(self)
        switch = patch.object(approvals, "QUESTION_CARDS", True)
        switch.start()
        self.addCleanup(switch.stop)
        self.last_id = 100

    def send(self, params, request_id=None, method=TOOL_APPROVAL):
        """Send one request; return what the session wrote back and keep its ID and the log."""
        self.last_id = self.last_id + 1 if request_id is None else request_id
        before = len(self.writer.messages())
        with redirect_stdout(io.StringIO()) as log:
            self.session.receive({"id": self.last_id, "method": method, "params": params})
        self.log = log.getvalue()
        return self.writer.messages()[before:]

    def command(self, request_id=None):
        return self.send({"threadId": "thread", "turnId": "turn", "itemId": "item", "command": "ls", "cwd": "/homeassistant"},
                         request_id, COMMAND_APPROVAL)

    def decide(self, decision, content=None):
        """Answer the newest record; return what the session wrote back and keep the log."""
        before = len(self.writer.messages())
        with redirect_stdout(io.StringIO()) as log:
            self.session.decide(self.record()["approval_id"], decision, content=content)
        self.log = log.getvalue()
        return self.writer.messages()[before:]

    def assert_declined(self, params):
        saved = len(self.saved)
        self.assertEqual(self.send(params), [{"id": self.last_id, "result": {"action": "decline"}}])
        self.assertEqual(self.events[-1]["message"], approvals._elicitation_refusal(params))
        self.assertEqual(len(self.saved), saved)
        self.assertFalse(self.session.waiting_for_user())

    def test_switch_off_declines_as_today(self):
        with patch.object(approvals, "QUESTION_CARDS", False):
            for params in (question_params(), link_params()):
                with self.subTest(mode=params["mode"]):
                    self.assert_declined(params)

    def test_a_form_waits_with_every_field(self):
        self.command()
        command = self.record()
        self.assertEqual(self.send(question_params()), [])
        record = self.record()
        self.assertLessEqual(set(command) - {"chat_span", "chat_label", "chat_scope"}, set(record))
        self.assertEqual((record["kind"], record["prompt_kind"], record["status"], record["can_allow_chat"]),
                         ("question", "other", "pending", False))
        self.assertEqual((record["server"], record["question"]), ("example_tool", "Which lamp do you mean?"))
        self.assertEqual(set(record["confirmation"]), {"what", "where", "effect"})
        fields = {field["name"]: field for field in record["fields"]}
        self.assertEqual(list(fields), list(FIELDS))
        self.assertEqual(fields["room"], {"name": "room", "label": "Room", "type": "text", "required": True,
                                          "description": "Where it is", "options": [], "default": None})
        self.assertEqual((fields["level"]["default"], fields["quiet"]["default"], fields["quiet"]["required"]),
                         (0.5, False, False))
        self.assertEqual(fields["color"]["options"], [{"value": "r", "label": "Red"}, {"value": "g", "label": "Green"}])
        self.assertTrue(self.session.waiting_for_user())

    def test_the_three_forms_of_a_choice_are_read(self):
        cases = {
            "values only": ({"enum": ["r", "g"]}, ["r", "g"]),
            "values with names": ({"enum": ["r", "g"], "enumNames": ["Red", "Green"]}, ["Red", "Green"]),
            "titled": ({"oneOf": [{"const": "r", "title": "Red"}, {"const": "g", "title": "Green"}]}, ["Red", "Green"]),
        }
        for name, (options, labels) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.send(question_params(**one(type="string", default="g", **options))), [])
                shown = self.record()["fields"][0]["options"]
                self.assertEqual([option["label"] for option in shown], labels)
                self.assertEqual([option["value"] for option in shown], ["r", "g"])

    def test_a_good_answer_is_accepted_with_its_values(self):
        cases = {"every field": GOOD, "only the required one": {"room": "Hall"}, "a hidden value": {"room": HIDDEN}}
        for name, content in cases.items():
            with self.subTest(name):
                self.send(question_params())
                self.assertEqual(self.decide("answer", content), [
                    {"id": self.last_id, "result": {"action": "accept", "content": content, "_meta": None}}])
                record = self.record()
                self.assertEqual(record["status"], "allowed")
                self.assertNotIn(HIDDEN, json.dumps(record))
                if name != "a hidden value":
                    self.assertEqual(record["answer"], content)
                self.assertIn("example_tool", self.log)
                self.assertEqual(self.log.count("\n"), 1)
                self.assertNotIn(content["room"], self.log)

    def test_a_refused_answer_leaves_the_card_waiting(self):
        self.send(question_params())
        cases = {
            "an unknown name": ("answer", {**GOOD, "other": "x"}, ""),
            "a missing required name": ("answer", {"level": 1}, "Room"),
            "a text too long": ("answer", {**GOOD, "room": "x" * 21}, "Room"),
            "a text too short": ("answer", {**GOOD, "room": "x"}, "Room"),
            "a number as text": ("answer", {**GOOD, "room": 12}, "Room"),
            "a number too large": ("answer", {**GOOD, "level": 1.6}, "Level"),
            "a number too small": ("answer", {**GOOD, "count": 0}, "Count"),
            "no number at all": ("answer", {**GOOD, "level": float("nan")}, "Level"),
            "a part of a whole number": ("answer", {**GOOD, "count": 1.5}, "Count"),
            "a yes or no for a number": ("answer", {**GOOD, "level": True}, "Level"),
            "a number for a yes or no": ("answer", {**GOOD, "quiet": 1}, "Quiet"),
            "a choice not on the list": ("answer", {**GOOD, "color": "Red"}, "Color"),
            "a list as content": ("answer", ["Kitchen"], ""),
            "no content": ("answer", None, ""),
            "allow": ("allow", GOOD, ""),
            "allow_chat": ("allow_chat", GOOD, ""),
        }
        before = len(self.writer.messages())
        for name, (decision, content, label) in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError) as refused:
                    self.decide(decision, content)
                self.assertIn(label, str(refused.exception))
                self.assertTrue(self.session.waiting_for_user())
        self.assertEqual(len(self.writer.messages()), before)
        self.assertEqual(self.decide("answer", GOOD)[0]["result"]["action"], "accept")

    def test_a_command_takes_no_answer(self):
        self.command()
        before = len(self.writer.messages())
        with self.assertRaises(ValueError):
            self.decide("answer", {})
        self.assertEqual(len(self.writer.messages()), before)
        self.assertTrue(self.session.waiting_for_user())

    def test_deny_declines_a_form_and_a_link(self):
        for params in (question_params(), link_params()):
            with self.subTest(mode=params["mode"]):
                self.send(params)
                self.assertEqual(self.decide("deny"), [
                    {"id": self.last_id, "result": {"action": "decline", "content": None, "_meta": None}}])
                self.assertEqual(self.record()["status"], "denied")

    def test_a_link_shows_its_address_and_is_accepted_with_no_content(self):
        self.assertEqual(self.send(link_params()), [])
        self.assertEqual(self.record()["link"], {"address": LINK, "host": "example.test"})
        self.assertNotIn("fields", self.record())
        self.assertEqual(self.decide("answer"), [
            {"id": self.last_id, "result": {"action": "accept", "content": None, "_meta": None}}])
        self.assertEqual(self.record()["status"], "allowed")

    def test_other_questions_are_declined_with_no_record(self):
        text = {"type": "string"}
        cases = {
            "an approval kind": question_params(_meta={"codex_approval_kind": "browser_auth"}),
            "arguments without the kind": question_params(_meta={"tool_params": {}}),
            "Codex's own sentence": question_params(message=test_tool_card.QUESTION),
            "Codex's sentence for an app": question_params(message='Allow Example to run tool "send"?'),
            "no turn id": question_params(turnId=None),
            "another turn": question_params(turnId="old-turn"),
            "another thread": question_params(threadId="other"),
            "another mode": question_params(mode="openai/form"),
            "no text": question_params(message=" "),
            "a date field": question_params(**one(type="string", format="date")),
            "13 fields": question_params(requestedSchema=form({f"f{n}": text for n in range(13)}, required=())),
            "51 options": question_params(**one(type="string", enum=[str(n) for n in range(51)])),
            "a form in a form": question_params(**one(type="object", properties={})),
            "a list field": question_params(**one(type="array", items={"type": "string", "enum": ["a"]})),
            "an unsupported constraint": question_params(**one(type="string", pattern="^a$")),
            "a constraint of another type": question_params(**one(type="integer", maxLength=3)),
            "an unsupported form constraint": question_params(requestedSchema=form(additionalProperties=False)),
            "a limit that is no number": question_params(**one(type="number", minimum="1")),
            "limits that exclude each other": question_params(**one(type="number", minimum=2, maximum=1)),
            "a required name with no field": question_params(requestedSchema=form(required=("other",))),
            "a default outside its limits": question_params(**one(type="integer", maximum=3, default=4)),
            "a default of another type": question_params(**one(type="number", default=True)),
            "a default not on the list": question_params(**one(type="string", enum=["a"], default="b")),
            "a hidden word in the text": question_params(message=f"Use {HIDDEN}?"),
            "a hidden word in a label": question_params(**one(type="string", title=HIDDEN)),
            "a hidden word in a description": question_params(**one(type="string", description=HIDDEN)),
            "a hidden word in a default": question_params(**one(type="string", default=HIDDEN)),
            "a hidden word in an option": question_params(**one(type="string", enum=[HIDDEN])),
            "a direction mark in the text": question_params(message=f"Use {MARK}this?"),
            "a direction mark in a field name": question_params(requestedSchema=form({f"a{MARK}b": text}, required=())),
            "a direction mark in a label": question_params(**one(type="string", title=f"a{MARK}b")),
            "a direction mark in a description": question_params(**one(type="string", description=f"a{MARK}b")),
            "a direction mark in a default": question_params(**one(type="string", default=f"a{MARK}b")),
            "a direction mark in an option": question_params(**one(type="string", enum=[f"a{MARK}b"])),
            "a direction mark in an option's title": question_params(
                **one(type="string", oneOf=[{"const": "r", "title": f"a{MARK}b"}])),
            "a text that is cut": question_params(message="x" * (approvals.DISPLAY_LIMIT + 1)),
            "a link with http": link_params("http://example.test/"),
            "a link with a user part": link_params("https://user@example.test/"),
            "a link that is too long": link_params("https://example.test/" + "x" * 2000),
            "a link with no host": link_params("https:///path"),
            "a link with a space": link_params("https://example.test/a b"),
            "a link with a control character": link_params("https://example.test/a\nb"),
            "a link with a second host": link_params("https://other.test\\.example.test/"),
            "a link with a hidden word": link_params(f"https://example.test/{HIDDEN}"),
        }
        for name, params in cases.items():
            with self.subTest(name):
                self.assert_declined(params)

    def test_an_unattended_session_and_a_full_one_decline(self):
        self.session.unattended = True
        self.assert_declined(question_params())
        self.session.unattended = False
        self.session._records.extend({"approval_id": str(n), "status": "denied"} for n in range(approvals.REQUEST_LIMIT))
        self.assert_declined(question_params())

    def test_a_repeated_live_id_gets_no_second_card_or_reply(self):
        def question(request_id):
            return self.send(question_params(), request_id)

        def bad_question(request_id):
            return self.send(question_params(turnId=None), request_id)

        cases = {"question twice": (question, question), "question after a command": (self.command, question),
                 "command after a question": (question, self.command),
                 "a question to decline after a command": (self.command, bad_question)}
        for number, (name, (first, second)) in enumerate(cases.items(), start=20):
            with self.subTest(name):
                first(number)
                saved, sent = len(self.saved), len(self.writer.messages())
                with self.assertRaises(ValueError):
                    second(number)
                self.assertEqual((len(self.saved), len(self.writer.messages())), (saved, sent))

    def test_resolved_elsewhere_and_stop_expire_the_card(self):
        def resolve():
            self.session.receive({"method": "serverRequest/resolved",
                                  "params": {"threadId": "thread", "requestId": self.last_id}})

        for name, end in {"resolved": resolve, "stop": self.session.close}.items():
            with self.subTest(name):
                self.send(question_params())
                end()
                self.assertEqual(self.record()["status"], "expired")
                with self.assertRaises(LookupError):
                    self.decide("answer", GOOD)
        self.assertFalse(any((message.get("result") or {}).get("action") for message in self.writer.messages()))

    def test_a_broken_write_expires_the_answer_and_clears_its_values(self):
        """A write that breaks after the first save expires the card without keeping the answer values."""
        cases = {
            "os error on form": (question_params(), GOOD, OSError("broken pipe")),
            "value error on form": (question_params(), GOOD, ValueError("closed stream")),
            "os error on link": (link_params(), None, OSError("broken pipe")),
        }
        for name, (params, content, error) in cases.items():
            with self.subTest(name):
                test_tool_card.ToolCardTests.setUp(self)
                self.send(params)
                approval_id = self.record()["approval_id"]
                saves_before = len(self.saved)
                with patch.object(self.writer, "write", side_effect=error), self.assertRaises(OSError) as failed:
                    self.decide("answer", content)
                self.assertEqual(len(self.saved), saves_before + 2)
                self.assertEqual(self.saved[-2][-1]["status"], "allowed")
                self.assertEqual(str(failed.exception), self.session.error)
                self.assertIn("deliver", self.session.error.lower())
                record = self.record()
                self.assertEqual(record["status"], "expired")
                self.assertNotIn("answer", record)
                self.assertNotIn(GOOD["room"], json.dumps(record))
                self.assertFalse(self.session.waiting_for_user())
                self.assertTrue(self.session.finished.is_set())
                self.assertFalse(any("result" in message for message in self.writer.messages()))
                with self.assertRaises(LookupError):
                    self.session.decide(approval_id, "answer", content=content)


class QuestionRouteTests(unittest.TestCase):
    """The route hands an answer to the session, and the notification names a question."""

    answer = approval_api.ApprovalApiTests.answer

    def setUp(self):
        approval_api.ApprovalApiTests.setUp(self)
        with patch.object(approvals, "QUESTION_CARDS", True):
            self.session.receive({"id": 11, "method": TOOL_APPROVAL, "params": question_params()})
        self.approval_id = self.saved()["approval_id"]

    def saved(self):
        return server.state.tasks["task"]["approvals"][-1]

    def test_only_a_good_answer_of_an_administrator_reaches_codex(self):
        good = {"decision": "answer", "turn_id": "worker-turn", "content": GOOD}
        refused = {
            "no administrator": (good, "u" * 32, 403),
            "another turn": ({**good, "turn_id": "old"}, approval_api.ADMIN_ID, 409),
            "bad content": ({**good, "content": {"room": 1}}, approval_api.ADMIN_ID, 400),
            "no content": ({"decision": "answer", "turn_id": "worker-turn"}, approval_api.ADMIN_ID, 400),
        }
        for name, (payload, user_id, status) in refused.items():
            with self.subTest(name):
                self.assertEqual(self.answer(payload, user_id=user_id).status_code, status)
                self.assertEqual(self.saved()["status"], "pending")
                self.assertEqual(self.writer.messages(), [])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.answer(good).status_code, 200)
        self.assertEqual(self.writer.messages(), [
            {"id": 11, "result": {"action": "accept", "content": GOOD, "_meta": None}}])
        self.assertEqual(self.saved()["status"], "allowed")
        self.assertEqual(server.state.tasks["task"]["approval_counts"]["other"], 1)

    def test_the_notice_names_a_question(self):
        with patch.object(server, "notify") as notify:
            server.notify_permission("task", self.saved(), threading.Event())
        self.assertIn("a question", notify.call_args.args[1])
        self.assertNotIn("a command", notify.call_args.args[1])

    def test_a_broken_write_returns_error_clears_the_saved_answer_and_refuses_retry(self):
        good = {"decision": "answer", "turn_id": "worker-turn", "content": GOOD}
        with patch.object(self.writer, "write", side_effect=OSError("broken pipe")), redirect_stdout(io.StringIO()):
            failed = self.answer(good)
        self.assertEqual(failed.status_code, 503)
        self.assertIn("deliver", failed.get_json()["error"].lower())
        saved = self.saved()
        self.assertEqual(saved["status"], "expired")
        self.assertNotIn("answer", saved)
        self.assertNotIn(GOOD["room"], json.dumps(saved))
        self.assertEqual(self.answer(good).status_code, 409)


class FullAccessQuestionTests(unittest.TestCase):
    """In Full access, a tool server's own question uses the card while every other request is allowed without one."""

    send = QuestionCardTests.send
    decide = QuestionCardTests.decide
    record = test_tool_card.ToolCardTests.record

    def setUp(self):
        switch = patch.object(approvals, "QUESTION_CARDS", True)
        switch.start()
        self.addCleanup(switch.stop)
        self.last_id = 200
        self.start_session()

    def start_session(self, *, sandbox="danger-full-access", sandbox_policy=None, unattended=False):
        self.writer = test_tool_card.Transport()
        self.events = []
        self.saved = []
        policy_value = ({"type": "dangerFullAccess"} if sandbox == "danger-full-access" else {"type": "workspaceWrite"})
        turn_params = {
            "input": [{"type": "text", "text": "Run a tool"}],
            "approvalPolicy": "on-request",
            "approvalsReviewer": "user",
            "sandboxPolicy": policy_value if sandbox_policy is None else sandbox_policy,
        }
        self.session = approvals.AppServerSession(
            self.writer,
            lock=threading.RLock(),
            thread_params={"sandbox": sandbox, "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params=turn_params,
            on_event=self.events.append,
            on_approvals=self.saved.append,
            on_final=lambda text: None,
            is_active=lambda: True,
            redact=lambda text: text.replace(HIDDEN, "[redacted]"),
            unattended=unattended,
        )
        self.session.start()
        self.session.receive({"id": "worker-1", "result": {}})
        self.session.receive({"id": "worker-2", "result": {
            "thread": {"id": "thread"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
        self.session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})

    def test_a_tool_question_reaches_the_card_and_returns_the_answer_or_decline(self):
        cases = (
            ("form answer", question_params(), "answer", GOOD, {"action": "accept", "content": GOOD, "_meta": None}, "allowed"),
            ("link answer", link_params(), "answer", None, {"action": "accept", "content": None, "_meta": None}, "allowed"),
            ("form decline", question_params(), "deny", None, {"action": "decline", "content": None, "_meta": None}, "denied"),
            ("link decline", link_params(), "deny", None, {"action": "decline", "content": None, "_meta": None}, "denied"),
        )
        for name, params, decision, content, expected, status in cases:
            with self.subTest(name):
                self.start_session()
                self.assertEqual(self.send(params), [])
                self.assertEqual((self.record()["kind"], self.record()["status"]), ("question", "pending"))
                self.assertEqual(self.decide(decision, content), [{"id": self.last_id, "result": expected}])
                self.assertEqual(self.record()["status"], status)

    def test_other_requests_are_allowed_without_a_card_in_full_access(self):
        base = {"threadId": "thread", "turnId": "turn", "itemId": "item"}
        granted = {"network": {"enabled": True}}
        cases = (
            ("command", COMMAND_APPROVAL, {**base, "command": "ls /homeassistant", "cwd": "/homeassistant"},
             {"decision": "accept"}),
            ("command input", COMMAND_APPROVAL, {**base, "kind": "writeStdin", "command": "y\n", "cwd": "/homeassistant"},
             {"decision": "accept"}),
            ("file change", FILE_APPROVAL, {**base}, {"decision": "accept"}),
            ("permission request", PERMISSIONS_APPROVAL, {**base, "permissions": granted},
             {"permissions": granted, "scope": "turn"}),
            ("bundled tool form", TOOL_APPROVAL, {
                **base, "serverName": "home_assistant_mcp", "mode": "form", "message": test_tool_card.QUESTION,
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": test_tool_card.tool_params()},
            }, {"action": "accept", "content": None, "_meta": None}),
            ("app tool form", TOOL_APPROVAL, {
                **base, "serverName": "codex_apps", "mode": "form", "message": 'Allow Example to run tool "run"?',
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {}},
            }, {"action": "accept", "content": None, "_meta": None}),
            ("other tool form", TOOL_APPROVAL, {
                **base, "serverName": "example_tool", "mode": "form",
                "message": 'Allow the example_tool MCP server to run tool "act"?',
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {}},
            }, {"action": "accept", "content": None, "_meta": None}),
            ("form without fields", TOOL_APPROVAL, question_params(requestedSchema=form({}, required=())),
             {"action": "accept", "content": {}, "_meta": None}),
            ("form without fields or turn", TOOL_APPROVAL,
             question_params(requestedSchema=form({}, required=()), turnId=None),
             {"action": "accept", "content": {}, "_meta": None}),
        )
        for unattended in (False, True):
            self.start_session(unattended=unattended)
            for name, method, params, expected in cases:
                with self.subTest(unattended=unattended, case=name):
                    before_events = len(self.events)
                    self.assertEqual(self.send(params, method=method), [{"id": self.last_id, "result": expected}])
                    self.assertEqual(self.saved, [])
                    self.assertEqual(self.events[before_events:], [])
                    self.assertFalse(self.session.waiting_for_user())

    def test_a_helper_in_full_access_runs_actions_and_still_declines_questions(self):
        self.session.child_threads.add("helper")
        helper = {"threadId": "helper", "turnId": "helper-turn", "itemId": "item"}
        self.assertEqual(
            self.send({**helper, "command": "ls /homeassistant", "cwd": "/homeassistant"}, method=COMMAND_APPROVAL),
            [{"id": self.last_id, "result": {"decision": "accept"}}],
        )
        self.assertEqual(
            self.send(question_params(threadId="helper", turnId="helper-turn")),
            [{"id": self.last_id, "result": {"action": "decline", "content": None, "_meta": None}}],
        )
        self.assertEqual(self.saved, [])

    def test_a_scheduled_full_access_run_refuses_a_tool_question_at_once(self):
        self.start_session(unattended=True)
        for params in (question_params(), link_params()):
            with self.subTest(mode=params["mode"]):
                self.assertEqual(self.send(params), [{"id": self.last_id, "result": {"action": "decline"}}])
                self.assertEqual(self.saved, [])
                self.assertFalse(self.session.waiting_for_user())

    def test_non_full_access_and_invalid_requests_are_not_auto_allowed(self):
        base = {"threadId": "thread", "turnId": "turn", "itemId": "item"}
        for name, sandbox, sandbox_policy in (
            ("workspace-write", "workspace-write", {"type": "workspaceWrite"}),
            ("narrowed turn", "danger-full-access", {"type": "workspaceWrite"}),
        ):
            with self.subTest(case=name):
                self.start_session(sandbox=sandbox, sandbox_policy=sandbox_policy)
                self.assertEqual(self.send({**base, "command": "ls", "cwd": "/homeassistant"}, method=COMMAND_APPROVAL), [])
                self.assertTrue(self.session.waiting_for_user())
                self.assertEqual(
                    self.send({**base, "permissions": {"network": {"enabled": True}}}, method=PERMISSIONS_APPROVAL),
                    [{"id": self.last_id, "result": {"permissions": {}, "scope": "turn"}}],
                )
        self.start_session()
        self.assertEqual(self.send(question_params(), request_id=77), [])
        before = len(self.writer.messages())
        for name, params, request_id in (
            ("wrong turn", {**base, "turnId": "old-turn", "command": "ls", "cwd": "/homeassistant"}, 78),
            ("duplicate live id", {**base, "command": "ls", "cwd": "/homeassistant"}, 77),
        ):
            with self.subTest(case=name), self.assertRaises(ValueError):
                self.send(params, request_id=request_id, method=COMMAND_APPROVAL)
        self.assertEqual(len(self.writer.messages()), before)


if __name__ == "__main__":
    unittest.main()
