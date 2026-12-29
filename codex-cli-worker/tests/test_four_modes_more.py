"""The Full access switch, tool-approval contracts, review-event types and page checks for the four modes."""
import sys
import threading
import tomllib
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import Mock, patch

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import approvals
import full_access
import github_mcp
import ha_call
import tool_threads
import test_approvals as approval_tests
import test_attachments as attachments
import test_cx_pair_f as admin
import test_four_modes as four_modes
import test_ha_call as ha_calls
from test_server import server

SHIPPED = four_modes.SHIPPED


class SwitchTests(unittest.TestCase):
    """What turning the switch on or off does beside the setting file: waiting messages, the requirements,
    remote control and the start of the app."""

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = four_modes.LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = four_modes.LaunchTests.switch
    choose = four_modes.LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress

    def setUp(self):
        self.enterContext(patch.object(server, "shared_handoff", ""))
        self.enterContext(patch.object(server, "shared_handoff_error", ""))
        self.setUp_launch()
        self.queue = []
        self.stack.enter_context(patch.object(server, "message_queue", self.queue))
        self.stack.enter_context(patch.object(server, "MESSAGE_QUEUE_FILE", self.root / "message_queue.json"))
        self.requirements = self.root / "etc" / "requirements.toml"

    def allows_full_access(self):
        return "danger-full-access" in tomllib.loads(self.requirements.read_text(encoding="utf-8"))["allowed_sandbox_modes"]

    def test_a_waiting_message_returns_to_default_when_the_switch_goes_off(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.queue.append({"task_id": self.task_id, "prompt": "Clean up the logs", "permission_mode": "full-access"})
        self.assertEqual(self.switch({"enabled": False}).status_code, 200)
        self.assertEqual(self.queue[0]["permission_mode"], "default")

    def test_a_failed_write_when_turning_on_leaves_it_off(self):
        real_text = full_access.requirements_text

        def refuse_when_on(enabled, shipped):
            if enabled:
                raise ValueError("The shipped requirements do not hold the expected sandbox modes line.")
            return real_text(enabled, shipped)

        with patch.object(full_access, "requirements_text", side_effect=refuse_when_on):
            response = self.switch({"enabled": True, "confirm": full_access.WARNING_ID})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "Could not change Full access. It is off.")
        self.assertFalse(full_access.is_on())
        self.assertFalse(self.allows_full_access())

    def test_a_failed_write_when_turning_off_does_not_say_it_is_off(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.assertTrue(self.allows_full_access())
        with patch.object(full_access, "write_requirements", side_effect=OSError("disk full")):
            response = self.switch({"enabled": False})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], server.FULL_ACCESS_STILL_ALLOWED)
        self.assertNotIn("It is off", response.get_json()["error"])
        self.assertIn(server.PERMISSION_NAMES["default"], response.get_json()["error"])
        # Chats on the page are off at once; the requirements file still allows it, as the answer says.
        self.assertFalse(full_access.is_on())
        self.assertTrue(self.allows_full_access())

    def test_a_retried_write_after_a_failure_puts_the_shipped_file_back(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        real_write = full_access.write_requirements
        calls = []

        def fail_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("busy")
            return real_write(*args, **kwargs)

        with patch.object(full_access, "write_requirements", side_effect=fail_once):
            response = self.switch({"enabled": False})
        self.assertEqual(response.get_json()["error"], "Could not change Full access. It is off.")
        self.assertEqual(self.requirements.read_text(encoding="utf-8"), SHIPPED.read_text(encoding="utf-8"))

    def test_remote_control_restarts_on_each_change(self):
        supervisor = server.remote_control_supervisor
        for body in ({"enabled": True, "confirm": full_access.WARNING_ID}, {"enabled": False}):
            with self.subTest(body=body), patch.object(supervisor, "enabled", return_value=True), \
                    patch.object(supervisor, "stop_keeping_choice", return_value={"state": "off"}) as stop, \
                    patch.object(supervisor, "resume") as resume, patch.object(server, "begin_shared_handoff"), \
                    patch.object(server, "host_works", return_value=False):  # No host answers in this test.
                self.assertEqual(self.switch(body).status_code, 200)
                stop.assert_called_once_with()
                resume.assert_called_once_with()

    def test_remote_control_that_is_off_stays_off(self):
        supervisor = server.remote_control_supervisor
        with patch.object(supervisor, "enabled", return_value=False), patch.object(supervisor, "resume") as resume:
            self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        resume.assert_not_called()

    def test_the_start_of_the_app_writes_the_requirements_for_the_saved_setting(self):
        full_access.set_enabled(True, "admin-fixture")
        self.requirements.write_text(SHIPPED.read_text(encoding="utf-8"), encoding="utf-8")  # As a new image ships it.
        server.write_full_access_requirements_at_start()
        self.assertTrue(self.allows_full_access())
        source = (ROOT / "server.py").read_text(encoding="utf-8")
        main = source[source.index("\ndef main() -> None:"):]
        main = main[:main.index("\nif __name__")]
        self.assertIn("write_full_access_requirements_at_start()", main)
        self.assertLess(main.index("write_full_access_requirements_at_start()"), main.index("load_task_index()"))

    def test_a_failed_write_at_start_turns_the_setting_off(self):
        full_access.set_enabled(True, "admin-fixture")
        real_text = full_access.requirements_text

        def refuse_when_on(enabled, shipped):
            if enabled:
                raise ValueError("The shipped requirements do not hold the expected sandbox modes line.")
            return real_text(enabled, shipped)

        with patch.object(full_access, "requirements_text", side_effect=refuse_when_on):
            server.write_full_access_requirements_at_start()
        self.assertFalse(full_access.is_on())
        self.assertFalse(self.allows_full_access())


class StandInCodex:
    """What Codex 0.166.0 does before it runs the call tool, for the device-call contract tests.

    A test double, not Codex. It follows the pinned source, codex-rs/core/src/mcp_tool_call.rs at rust-v0.166.0
    (the step-0 check of the plan): with approval policy "never" and the danger-full-access sandbox, a tool runs with
    no question (mcp_permission_prompt_is_auto_approved). With the reviewer auto_review, the reviewer answers and
    the client sees only its two events. Otherwise Codex sends mcpServer/elicitation/request and runs the tool once
    only when the answer is "accept" (request_mcp_tool_user_approval, parse_mcp_tool_approval_elicitation_response).
    Running the tool is a real request through the worker's call service, so the fake Home Assistant records it.
    """

    # The tool of the home_assistant_call server that is asked about and run: "call", or "app" for a change of an app.
    tool = "call"
    server_name = "home_assistant_call"
    # A tool in the approval mode "auto": the question offers the session answer, and that answer ends the questions
    # (session_mcp_tool_approval_key and normalize_approval_decision_for_mode, at rust-v0.179.0).
    auto = remembered = False

    def __init__(self, session, transport, calls, key, thread):
        self.session, self.transport, self.calls, self.key, self.thread = session, transport, calls, key, thread
        self.asked = None

    def run(self, arguments):
        return self.calls.dispatch({"tool": self.tool, "thread_id": ha_calls.THREAD, "arguments": arguments})

    def call(self, arguments, review_status=None):
        """Ask to run the tool. Return the tool's result when it ran now, else None."""
        if self.thread["approvalPolicy"] == "never" and self.thread["sandbox"] == "danger-full-access":
            return self.run(arguments)
        if self.remembered:
            return self.run(arguments)
        if self.thread["approvalsReviewer"] == "auto_review":
            review = {"threadId": "thread", "turnId": "turn", "reviewId": "review-1", "targetItemId": "call-1",
                      "action": {"type": "mcpToolCall", "server": self.server_name, "toolName": self.tool}}
            self.session.receive({"method": "item/autoApprovalReview/started",
                                  "params": {**review, "review": {"status": "inProgress"}}})
            self.session.receive({"method": "item/autoApprovalReview/completed",
                                  "params": {**review, "review": {"status": review_status, "riskLevel": "high"}}})
            return self.run(arguments) if review_status == "approved" else None
        self.asked = arguments
        self.session.receive({"id": "call-1", "method": "mcpServer/elicitation/request", "params": {
            "threadId": "thread", "turnId": "turn", "serverName": self.server_name, "mode": "form",
            "message": f'Allow the {self.server_name} MCP server to run tool "{self.tool}"?', "requestedSchema": {},
            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": arguments,
                      **({"persist": ["session", "always"]} if self.auto else {})}}})
        return None

    def answered(self):
        """Run the asked call when the client's answer to it is accept; return the tool's result, or None."""
        replies = [message for message in self.transport.messages() if message.get("id") == "call-1"]
        if replies and replies[-1].get("result", {}).get("action") == "accept":
            self.remembered = self.auto and (replies[-1]["result"].get("_meta") or {}).get("persist") == "session"
            return self.run(self.asked)
        return None


class DeviceCallContractTests(unittest.TestCase):
    """A Home Assistant MCP device write follows the page's permission mode."""

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = four_modes.LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = four_modes.LaunchTests.switch
    choose = four_modes.LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    REQUEST: ClassVar[dict] = {"domain": "light", "service": "turn_off",
                               "data": {"entity_id": "light.kitchen_ceiling"}}

    def setUp(self):
        self.setUp_launch()
        self.calls = self.key = None
        self.requests = []
        self.assertIn('mcp_servers.home_assistant_mcp.tools.call_service_tool.approval_mode="prompt"',
                      server.build_app_server_args())

    def hass_codex(self, mode):
        codex = self.codex(mode)
        codex.server_name = "home_assistant_mcp"
        codex.tool = "call_service_tool"

        def run(arguments):
            self.requests.append((f"/api/services/{arguments['domain']}/{arguments['service']}", arguments["data"]))
            return {"status": "ok"}

        codex.run = run
        return codex

    def codex(self, mode):
        """Start the chat's exchange in this mode as the page does, with a stand-in Codex in front of it."""
        self.assertEqual(self.choose(mode).status_code, 200)
        options = server.task_options(self.task_id)
        proc = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.object(server, "AppServerSession") as made:
            server.create_approval_session(self.task_id, proc, "Turn off the kitchen light", self.root / "final",
                                           None, {}, options)
        kwargs = made.call_args.kwargs
        self.transport = approval_tests.Transport()
        self.events, self.records = [], []
        session = approvals.AppServerSession(
            self.transport, lock=threading.RLock(), thread_params=kwargs["thread_params"],
            turn_params=kwargs["turn_params"], on_event=self.events.append, on_approvals=self.records.append,
            on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text)
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}}})
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})
        self.session = session
        return StandInCodex(session, self.transport, self.calls, self.key, kwargs["thread_params"])

    def sent(self):
        return self.requests

    def card(self):
        return self.records[-1][-1]

    def test_hass_mcp_write_runs_only_after_the_mode_allows_it(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        cases = (
            ("default", "allow", True, True),
            ("default", "deny", True, False),
            ("read-only", "allow", True, True),
            ("read-only", "deny", True, False),
            ("read-only", "close", True, False),
            ("auto-review", "approved", False, True),
            ("auto-review", "denied", False, False),
            ("full-access", None, False, True),
        )
        for mode, decision, asks, runs in cases:
            with self.subTest(mode=mode, decision=decision):
                self.requests.clear()
                codex = self.hass_codex(mode)
                result = codex.call(self.REQUEST, review_status=decision)
                if asks:
                    self.assertIsNone(result)
                    self.assertEqual(self.sent(), [])
                    self.assertEqual(self.card()["status"], "pending")
                    self.assertEqual(self.card()["tool"], "home_assistant_mcp.call_service_tool")
                    if decision == "close":
                        self.session.close()
                    else:
                        self.session.decide(self.card()["approval_id"], decision)
                    result = codex.answered()
                else:
                    self.assertEqual(self.records, [])
                if mode == "auto-review":
                    reviews = [event for event in self.events if event["type"] == "auto_review"]
                    self.assertEqual([event["status"] for event in reviews], ["inProgress", decision])
                    if decision == "denied":
                        self.assertEqual(server.auto_review_step(reviews[-1])["status"], "failed")
                self.assertEqual(result, {"status": "ok"} if runs else None)
                expected = [("/api/services/light/turn_off", {"entity_id": "light.kitchen_ceiling"})]
                self.assertEqual(self.sent(), expected if runs else [])


class AppChangeContractTests(unittest.TestCase):
    """The same contract for one change of an app: what reaches a stand-in Supervisor in each mode, and when.

    The tool is "app" of the same server, with the launch's own approval mode; the request is the worker's own.
    """

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = four_modes.LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = four_modes.LaunchTests.switch
    choose = four_modes.LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    start_codex = DeviceCallContractTests.codex
    card = DeviceCallContractTests.card
    REQUEST: ClassVar[dict] = {"action": "restart", "slug": "example_app"}
    SENT: ClassVar[list] = [("POST", "/addons/example_app/restart"), ("GET", "/addons/example_app/info")]

    def setUp(self):
        self.setUp_launch()
        self.sent = []

        def supervisor(method):
            def answer(url, **options):
                self.sent.append((method, url.removeprefix("http://supervisor")))
                data = ({"addons": [{"slug": "example_app", "installed": False}]}  # A removal reads the store back.
                        if url.endswith("/store/addons") else {"slug": "example_app", "state": "started"})
                return Mock(status_code=200, text="", json=Mock(return_value={"result": "ok", "data": data}))
            return answer

        for method, name in (("POST", "post"), ("GET", "get")):
            self.stack.enter_context(patch.object(ha_call.requests, name, supervisor(method)))
        self.calls = ha_calls.chat_calls()
        tool_threads.CHATS.bind("t1", ha_calls.THREAD)
        self.addCleanup(tool_threads.CHATS.release, "t1")
        self.key = self.calls.begin("t1")
        self.assertIn('mcp_servers.home_assistant_call.tools.app.approval_mode="prompt"', server.call_mcp_args())

    def codex(self, mode):
        """The stand-in Codex of the device-call tests, asking about and running the app tool."""
        codex = self.start_codex(mode)
        codex.tool = "app"
        return codex

    def test_the_owner_is_asked_and_nothing_is_sent_before_a_yes(self):
        for mode in ("default", "read-only"):
            with self.subTest(mode=mode):
                self.sent.clear()
                codex = self.codex(mode)
                self.assertIsNone(codex.call(self.REQUEST))
                self.assertEqual((self.card()["status"], self.card()["tool"]), ("pending", "home_assistant_call.app"))
                self.assertEqual(self.sent, [])
                self.session.decide(self.card()["approval_id"], "allow")
                self.assertEqual(codex.answered()["status"], "ok")
                self.assertEqual(self.sent, self.SENT)

    def test_nothing_is_sent_after_a_denial_or_when_the_exchange_ends_unanswered(self):
        for ending in ("deny", "close"):
            with self.subTest(ending=ending):
                codex = self.codex("default")
                codex.call(self.REQUEST)
                if ending == "deny":
                    self.session.decide(self.card()["approval_id"], "deny")
                else:
                    self.session.close()
                self.assertIsNone(codex.answered())
                self.assertEqual(self.sent, [])

    def test_full_access_sends_the_request_with_no_question(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        codex = self.codex("full-access")
        self.assertEqual(codex.call(self.REQUEST)["status"], "ok")
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent, self.SENT)

    def test_the_owner_is_asked_for_every_action_and_the_other_two_modes_run_it_at_once(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        for mode in ("default", "read-only", "auto-review", "full-access"):
            for action in ("install", "update", "start", "stop", "restart", "uninstall"):
                with self.subTest(mode=mode, action=action):
                    self.sent.clear()
                    codex = self.codex(mode)
                    answer = codex.call({"action": action, "slug": "example_app"}, review_status="approved")
                    if answer is None:  # Ask for approval and Read only: one card, nothing sent before the yes.
                        self.assertEqual((self.card()["status"], self.card()["tool"], self.sent),
                                         ("pending", "home_assistant_call.app", []))
                        self.session.decide(self.card()["approval_id"], "allow")
                        answer = codex.answered()
                    else:  # Approve for me with an approved review, and Full access: the tool runs at once.
                        self.assertEqual(self.records, [])  # No card at all.
                    self.assertEqual(answer["status"], "ok")

    def test_auto_review_sends_nothing_after_a_denied_review_and_makes_no_card(self):
        codex = self.codex("auto-review")
        self.assertIsNone(codex.call(self.REQUEST, review_status="denied"))
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent, [])


class GitHubPushContractTests(unittest.TestCase):
    """The same contract for a push and a text for GitHub: what reaches the worker's GitHub service, and when."""

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = four_modes.LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = four_modes.LaunchTests.switch
    choose = four_modes.LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    start_codex = DeviceCallContractTests.codex
    card = DeviceCallContractTests.card
    # The tool, its arguments, and what its card names.
    REQUESTS = (
        ("github_push", {"path": "/share/house", "repository": "example-owner/house", "branch": "porch"},
         ("Push", "example-owner/house", "porch")),
        ("github_write", {"operation": "pr_open", "repository": "example-owner/house", "head": "porch", "base": "main",
                          "title": "Porch", "body": "A lamp."},
         ("Open a pull request", "example-owner/house", "porch", "main")),
    )

    def setUp(self):
        self.setUp_launch()
        self.calls = self.key = None
        self.sent = []

        def worker(request, seconds):
            self.sent.append(request["operation"])
            return {"ok": True, "text": "done"}

        self.stack.enter_context(patch.object(github_mcp, "ask", worker))

    def codex(self, mode, tool):
        """The stand-in Codex, asking about a GitHub tool in the launch's own approval mode."""
        prefix = f"mcp_servers.codex_github.tools.{tool}.approval_mode="
        modes = [value.removeprefix(prefix) for value in server.build_app_server_args() if value.startswith(prefix)]
        self.assertEqual(modes, ['"auto"'])
        self.sent.clear()
        codex = self.start_codex(mode)
        codex.server_name, codex.tool, codex.auto = "codex_github", tool, True
        codex.run = lambda arguments: github_mcp.fetch(tool, arguments, ha_calls.THREAD)
        return codex

    def test_ask_for_approval_shows_a_card_first_and_one_answer_can_hold_for_the_chat(self):
        for tool, arguments, named in self.REQUESTS:
            for decision, asked_again in (("allow", True), ("allow_chat", False), ("deny", True)):
                with self.subTest(tool=tool, decision=decision):
                    codex = self.codex("default", tool)
                    self.assertIsNone(codex.call(arguments))
                    self.assertEqual((self.card()["status"], self.card()["can_allow_chat"], self.sent), ("pending", True, []))
                    for text in named:
                        self.assertIn(text, self.card()["confirmation"]["what"])
                    self.session.decide(self.card()["approval_id"], decision)
                    codex.answered()
                    self.assertEqual(len(self.sent), 0 if decision == "deny" else 1)
                    self.assertEqual(codex.call(arguments) is None, asked_again)

    def test_the_other_modes_show_no_card(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        cases = (("auto-review", "approved", 1), ("auto-review", "denied", 0), ("full-access", None, 1),
                 ("read-only", None, 0))
        for tool, arguments, _ in self.REQUESTS:
            for mode, review, sent in cases:
                with self.subTest(tool=tool, mode=mode, review=review):
                    codex = self.codex(mode, tool)
                    codex.call(arguments, review_status=review)
                    self.assertIsNone(codex.answered())
                    self.assertEqual((self.records, len(self.sent)), ([], sent))
                    if mode == "read-only":
                        self.assertEqual(self.transport.messages()[-1]["result"]["action"], "decline")

    def test_the_tool_that_never_asks_takes_no_push_and_no_text(self):
        for operation in ("push", *github_mcp.WRITING):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                github_mcp.fetch("github_git", {"operation": operation}, ha_calls.THREAD)
        github_mcp.fetch("github_git", {"operation": "fetch", "path": "/share/house"}, ha_calls.THREAD)
        self.assertEqual(self.sent, ["fetch"])


class ReviewEventTypeTests(unittest.TestCase):
    """A review event whose status or risk is not text reads as unknown and does not stop the turn."""

    def test_a_list_or_an_object_reads_as_unknown(self):
        for value in (["approved"], {"status": "approved"}):
            with self.subTest(value=value):
                event = approvals.auto_review_event("item/autoApprovalReview/completed", {
                    "reviewId": "r", "review": {"status": value, "riskLevel": value}, "action": {}}, lambda text: text)
                self.assertEqual((event["status"], event["risk_level"]), ("unknown", ""))
                self.assertEqual(server.auto_review_step(event)["status"], "failed")


class PageTests(unittest.TestCase):
    """The Permissions button offers the four modes, in the app's order and with its names."""

    def test_the_dialog_lists_the_four_modes(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        start = html.index('id="permissions-dialog"')
        dialog = html[start:html.index("</dialog>", start)]
        modes = [part.split('"', 1)[0] for part in dialog.split('data-mode="')[1:]]
        self.assertEqual(modes, ["default", "auto-review", "read-only", "full-access"])
        self.assertNotIn("Coming", dialog)
        self.assertIn("It does not ask you.", dialog)
        self.assertNotIn("Administrators only", dialog)

    def test_the_guide_and_the_page_say_what_the_sandbox_hides_and_what_not(self):
        """Each text names the hidden files first, then the ones that codex-bwrap leaves readable."""
        wrapper = (ROOT / "codex-bwrap").read_text(encoding="utf-8")
        hidden = [path for name in ("DIRS", "FILES") for path in wrapper.split(f'HIDDEN_{name}="', 1)[1].split('"', 1)[0].split()]
        for path in ("/data/github", "/data/options.json", "/data/codex-home/app-server-control"):
            self.assertIn(path, hidden)
        for path in ("/data", "/data/codex-home", "/data/codex-home/auth.json", "/data/remote_control.json"):
            self.assertNotIn(path, hidden)
        guide = (ROOT / "DOCS.md").read_text(encoding="utf-8").split("## What the sandbox still keeps back", 1)[1]
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8").split('id="remote-control-note"', 1)[1]
        for name, text in (("guide", guide.split("\n## ", 1)[0]), ("page", page.split("</p>", 1)[0])):
            with self.subTest(text=name):
                before, marker, after = " ".join(text.split()).partition("not hidden")
                self.assertTrue(marker)
                for words in ("GitHub sign-in", "API token", "schedule database"):
                    self.assertIn(words, before)
                for words in ("ChatGPT sign-in", "saved state of remote control"):
                    self.assertNotIn(words, before)
                    self.assertIn(words, after)

    def test_the_button_names_each_mode(self):
        script = (ROOT / "web" / "assets" / "studio.js").read_text(encoding="utf-8")
        for name in ('"auto-review": "Approve for me"', '"full-access": "Full access"'):
            self.assertIn(name, script)


if __name__ == "__main__":
    unittest.main()
