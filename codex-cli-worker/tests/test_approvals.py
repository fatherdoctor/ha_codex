"""Native approval correlation, authentication, single-use decisions, and cleanup.

The session on a connection it does not own, and the text added to a running turn, moved to test_approvals_more.py,
with no test changed and none added. Every name this file hands out stays here.
"""

from __future__ import annotations

import io
import json
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_server import server  # It loads server.py, which puts the worker folder on sys.path.
import approvals
from approvals import (AppServerSession, COMMAND_APPROVAL, COMPACT_ANSWER, FILE_APPROVAL, DISPLAY_LIMIT, REQUEST_LIMIT,
                       TOOL_APPROVAL)
from codex_host_parts import HostReader
from helper_activity import DONE, RUNNING
import task_records


ADMIN_ID = "a" * 32
ANSWER_VALUE_LABEL = "value="  # What stands in front of the value that the masks hide in a streamed answer.
# Home Assistant's config/auth/list answer: one administrator, one ordinary user, one inactive administrator.
HA_USERS = [
    {"id": ADMIN_ID, "name": "Owner", "is_active": True, "system_generated": False, "group_ids": ["system-admin"]},
    {"id": "u" * 32, "name": "Guest", "is_active": True, "system_generated": False, "group_ids": ["system-users"]},
    {"id": "i" * 32, "name": "Former", "is_active": False, "system_generated": False, "group_ids": ["system-admin"]},
]


def ingress_as(user_id: str | None = ADMIN_ID) -> dict:
    """Return test-client keyword arguments for a request that Supervisor Ingress proxied for this user."""
    headers = {"X-Ingress-Path": "/api/hassio_ingress/test"}
    if user_id: headers["X-Remote-User-Id"] = user_id
    return {"headers": headers, "environ_base": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}


class Transport(io.StringIO):
    """Keep sent messages available after the adapter closes its input pipe."""

    def close(self):
        """Remember EOF without discarding the test transcript."""
        self.ended = True

    def messages(self):
        """Decode all complete messages sent to the fake server."""
        return [json.loads(line) for line in self.getvalue().splitlines()]


class ApprovalTests(unittest.TestCase):
    """Exercise protocol decisions independently from a model or Home Assistant."""

    def setUp(self):
        """Start a live, initialized turn with captured audit records and events."""
        self.start_session()

    def start_session(self, command=None, helper_chat: str = ""):
        """Start a live, initialized turn. helper_chat names the chat of the helper tracker, as the worker does."""
        self.writer = Transport()
        self.records = []
        self.events = []
        self.finals = []
        self.active = True
        self.session = AppServerSession(
            self.writer, lock=threading.RLock(),
            thread_params={"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params={"input": [{"type": "text", "text": "Check a sensor"}]}, on_event=self.events.append,
            on_approvals=lambda records: setattr(self, "records", records), on_final=self.finals.append,
            is_active=lambda: self.active, redact=lambda text: text.replace("secret-value", "[redacted]"), command=command,
            helper_chat=helper_chat)
        if helper_chat:
            self.session.helpers.begin(helper_chat, "worker-turn-1")
        self.session.start()
        self.session.receive({"id": "worker-1", "result": {}})
        self.session.receive({"id": "worker-2", "result": {
            "thread": {"id": "thread"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
        if command == "compact":
            self.session.receive({"id": "worker-3", "result": {}})
            self.session.receive({"method": "turn/started", "params": {
                "threadId": "thread", "turn": {"id": "turn"}}})
        else: self.session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})

    def request(self, *, method=COMMAND_APPROVAL, request_id=0, **fields):
        """Publish a server request using its real protocol field names."""
        self.session.receive({"id": request_id, "method": method, "params": {
            "threadId": "thread", "turnId": "turn", "itemId": "item", "startedAtMs": 1, "command": "curl http://homeassistant:8123/api/history/period",
            "cwd": "/homeassistant", "reason": "Read sensor history", **fields}})
        return self.records[-1]["approval_id"] if self.records else ""

    def test_codex_never_inherits_legacy_call_access_from_the_worker(self):
        """Older worker environments may still contain the retired server's connection settings."""
        inherited = ("HA_CALL_CAPABILITY", "HA_CALL_SOCKET")
        with patch.dict("os.environ", dict.fromkeys(inherited, "x")), \
                patch.object(server, "read_options", return_value={}):
            env = server.codex_env()
        self.assertTrue(env.keys().isdisjoint(inherited))

    def test_a_question_from_a_retired_tool_is_declined(self):
        for name, tool in (("home_assistant_call", "call"), ("home_assistant_setup", "automation")):
            with self.subTest(server=name):
                self.start_session()
                self.request(method=TOOL_APPROVAL, serverName=name, mode="form",
                             message=f'Allow the {name} MCP server to run tool "{tool}"?',
                             _meta={"codex_approval_kind": "mcp_tool_call", "tool_params": {}})
                self.assertEqual(self.writer.messages()[-1]["result"]["action"], "decline")
                self.assertFalse(self.records)
                self.assertFalse(self.session.waiting_for_user())

    def test_initialize_then_thread_then_turn(self):
        """The transport waits for replies and explicitly routes approvals to the user."""
        messages = self.writer.messages()
        self.assertEqual([item.get("method") for item in messages], ["initialize", "initialized", "thread/start", "turn/start"])
        self.assertEqual(messages[2]["params"]["approvalsReviewer"], "user")
        self.assertEqual(messages[3]["params"]["threadId"], "thread")
        self.assertEqual(self.events[0], {"type": "thread.started", "thread_id": "thread"})

    def test_allow_and_deny_each_answer_only_one_native_request(self):
        """Two requests for the same item still need two decisions, with no session grants."""
        first = self.request()
        self.assertIn("outside the configured sandbox", self.records[-1]["scope"])
        self.session.decide(first, "allow")
        self.assertEqual(self.writer.messages()[-1], {"id": 0, "result": {"decision": "accept"}})
        with self.assertRaises(LookupError): self.session.decide(first, "allow")
        second = self.request(request_id="another")
        self.assertNotEqual(first, second)
        self.session.decide(second, "deny")
        self.assertEqual(self.writer.messages()[-1], {"id": "another", "result": {"decision": "decline"}})
        self.assertEqual([item["status"] for item in self.records], ["allowed", "denied"])

    def test_home_assistant_cli_cards_describe_plain_commands(self):
        # The last row is one joined command of the built-in text: one card, shown in full, for check, reload and read-back.
        cases = (
            ("ha apps restart example_app", ("restart", "example_app"), "unavailable"), ("ha core check", ("check", "configuration"), "without applying"),
            ("ha core restart", ("restart", "home assistant"), "unavailable"), ("ha core restart && ha apps stop example_app", (), "network"),
            ("""ha-ws '{"type":"validate_config","triggers":[],"conditions":[],"actions":[]}' | jq -e '.result, (.result | all(.valid))' """
             """&& curl -s -X POST http://supervisor/core/api/services/automation/reload -d '{"id":"porch"}' """
             """&& ha-ws '{"type":"automation/config","entity_id":"automation.porch"}'""",
             ("outside the sandbox",), "network"),
        )
        for index, (command, action, effect) in enumerate(cases):
            with self.subTest(command=command):
                request_id = self.request(request_id=index, command=command)
                record = self.records[-1]
                self.assertEqual(record["command"], command)
                self.assertTrue(record["can_allow"])
                confirmation = record["confirmation"]
                for word in action: self.assertIn(word, confirmation["what"].lower())
                self.assertIn(effect, confirmation["effect"].lower())
                self.session.decide(request_id, "deny")

    def test_simultaneous_decisions_send_exactly_one_reply(self):
        """Two browser tabs racing the same request cannot both authorize it."""
        approval_id = self.request()
        results = []

        def answer():
            """Race one decision and record whether the request was still live."""
            try:
                self.session.decide(approval_id, "allow")
                results.append("sent")
            except LookupError:
                results.append("stale")

        threads = [threading.Thread(target=answer) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(2)
        self.assertCountEqual(results, ["sent", "stale"])

    def test_secrets_are_redacted_before_display_and_persistence(self):
        """The audit never contains the raw command credential or raw server request ID."""
        self.request(command="curl -H 'Authorization: Bearer secret-value' https://example.test", reason="secret-value")
        audit = json.dumps(self.records)
        self.assertNotIn("secret-value", audit)
        self.assertIn("[redacted]", audit)
        self.assertNotIn("request_id", audit)
        self.assertFalse(self.records[-1]["can_allow"])

    def test_masked_command_or_working_folder_cannot_be_allowed(self):
        """Masking any executable text or working folder leaves only Deny available."""
        for index, fields in enumerate([{"command": "echo secret-value"}, {"cwd": "/homeassistant/secret-value"}]):
            approval_id = self.request(request_id=index, **fields)
            self.assertFalse(self.records[-1]["can_allow"])
            with self.assertRaises(ValueError): self.session.decide(approval_id, "allow")
            self.session.decide(approval_id, "deny")

    def test_masked_reason_does_not_hide_the_action(self):
        """A redacted explanation does not prevent reviewing a fully visible action."""
        approval_id = self.request(reason="Inspect secret-value")
        self.assertTrue(self.records[-1]["can_allow"])
        self.session.decide(approval_id, "allow")

    def test_missing_or_truncated_actions_cannot_be_allowed(self):
        """An incomplete command or a stdin approval cannot become a blind grant."""
        for fields in [{"command": None}, {"command": "a" * (DISPLAY_LIMIT + 1)}, {"cwd": None}, {"kind": "stdin"}]:
            approval_id = self.request(request_id=str(fields)[:40], **fields)
            self.assertFalse(self.records[-1]["can_allow"])
            with self.assertRaises(ValueError): self.session.decide(approval_id, "allow")
            self.session.decide(approval_id, "deny")

    def test_terminal_input_is_shown_but_names_why_it_can_only_be_denied(self):
        """Input for a running command is fully visible, so its note must not call it hidden."""
        typed = "write_stdin --session-id 7 'echo typed-into-terminal\n'"
        approval_id = self.request(kind="writeStdin", command=typed, reason="Send input to an existing terminal.")
        record = self.records[-1]
        self.assertEqual(record["command"], typed)
        self.assertFalse(record["can_allow"])
        self.assertIn("already running outside the configured sandbox", record["scope"])
        self.assertIn("Input to a running command cannot be allowed here", record["note"])
        with self.assertRaises(ValueError) as refused:
            self.session.decide(approval_id, "allow")
        self.assertEqual(str(refused.exception), record["note"])
        self.session.decide(approval_id, "deny")
        self.assertEqual(self.writer.messages()[-1], {"id": 0, "result": {"decision": "decline"}})
        self.request(request_id=1, kind="another")
        self.assertFalse(self.records[-1]["can_allow"])
        self.assertIn("This kind of request cannot be allowed here", self.records[-1]["note"])
        self.request(request_id=2, command=None)
        self.assertIn("missing, too large, or redacted", self.records[-1]["note"])

    def test_file_change_shows_diff_and_accepts_only_this_change(self):
        """File approvals reuse the item diff and never accept a proposed session root."""
        self.session.receive({"method": "item/started", "params": {
            "threadId": "thread", "turnId": "turn", "item": {"id": "item", "type": "fileChange", "status": "inProgress", "changes": [{"path": "/other/file.yaml", "kind": {"type": "update"}, "diff": "-old\n+new value"}]}}})
        approval_id = self.request(method=FILE_APPROVAL, grantRoot="/other")
        self.assertEqual(self.records[-1]["changes"][0]["diff"], "-old\n+new value")
        self.session.decide(approval_id, "allow")
        self.assertEqual(self.writer.messages()[-1]["result"], {"decision": "accept"})


    def test_masked_file_diff_or_path_cannot_be_allowed(self):
        """A masked diff or path cannot hide an edit behind an Allow button."""
        for index, fields in enumerate([{"path": "/other/file.yaml", "diff": "+secret-value"}, {"path": "/other/secret-value", "diff": "+visible"}]):
            self.session.receive({"method": "item/started", "params": {
                "threadId": "thread", "turnId": "turn", "item": {"id": "item", "type": "fileChange", "changes": [{"kind": {"type": "update"}, **fields}]}}})
            approval_id = self.request(method=FILE_APPROVAL, request_id=index)
            self.assertNotIn("secret-value", json.dumps(self.records))
            self.assertFalse(self.records[-1]["can_allow"])
            with self.assertRaises(ValueError): self.session.decide(approval_id, "allow")
            self.session.decide(approval_id, "deny")

    def test_file_approval_without_diff_cannot_be_allowed(self):
        """An out-of-order file request stays deniable without authorizing hidden edits."""
        approval_id = self.request(method=FILE_APPROVAL)
        self.assertFalse(self.records[-1]["can_allow"])
        with self.assertRaises(ValueError): self.session.decide(approval_id, "allow")

    def test_file_move_includes_destination_and_blocks_hidden_destinations(self):
        """A rename must expose its destination in full before it can be allowed."""
        for index, destination in enumerate(["/other/renamed.yaml", "/other/secret-value", "x" * DISPLAY_LIMIT]):
            self.session.receive({"method": "item/started", "params": {
                "threadId": "thread", "turnId": "turn", "item": {"id": "item", "type": "fileChange", "changes": [
                    {"path": "/other/original.yaml", "diff": "-old\n+new", "kind": {"type": "update", "move_path": destination}}]}}})
            approval_id = self.request(method=FILE_APPROVAL, request_id=index)
            self.assertEqual(self.records[-1]["can_allow"], index == 0)
            if index == 0:
                self.assertEqual(self.records[-1]["changes"][0]["move_path"], destination)
                self.session.decide(approval_id, "allow")
            else:
                with self.assertRaises(ValueError): self.session.decide(approval_id, "allow")
                self.session.decide(approval_id, "deny")

    def test_file_patch_updates_before_approval_are_used(self):
        """A pre-request patch update supplies the exact diff later shown for approval."""
        self.session.receive({"method": "item/fileChange/patchUpdated", "params": {
            "threadId": "thread", "turnId": "turn", "itemId": "item", "changes": [
                {"path": "/other/file", "diff": "+new", "kind": {"type": "add"}}]}})
        approval_id = self.request(method=FILE_APPROVAL)
        self.assertEqual(self.records[-1]["changes"][0]["diff"], "+new")
        self.session.decide(approval_id, "allow")

    def patch_file(self, **change):
        """Report the one file change of the item that a file request names."""
        self.session.receive({"method": "item/fileChange/patchUpdated", "params": {
            "threadId": "thread", "turnId": "turn", "itemId": "item", "changes": [change]}})

    def test_direction_marks_show_as_codes_on_a_card(self):
        """Every text of an action shows each direction mark as its code, and can be allowed."""
        marks = [0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]
        raw = "a" + "".join(f"{chr(mark)}b" for mark in marks)
        shown = "a" + "".join(f"<U+{mark:04X}>b" for mark in marks)
        tool = {"method": TOOL_APPROVAL, "serverName": "home_assistant_mcp", "mode": "form",
                "message": 'Allow the home_assistant_mcp MCP server to run tool "call_service_tool"?',
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {"note": raw}}}
        file = {"path": raw, "diff": raw, "kind": {"type": "update", "move_path": raw}}
        for name, fields, read in [
            ("command", {"command": raw}, lambda record: [record["command"]]), ("folder", {"cwd": raw}, lambda record: [record["cwd"]]),
            ("arguments", tool, lambda record: [json.loads(record["arguments"])["note"]]),
            ("file", {"method": FILE_APPROVAL}, lambda record: [record["changes"][0][key] for key in ("path", "move_path", "diff")]),
        ]:
            with self.subTest(text=name):
                self.start_session()
                self.patch_file(**file)
                approval_id = self.request(**fields)
                record = self.records[-1]
                self.assertEqual(set(read(record)), {shown})
                saved = json.dumps(record, ensure_ascii=False)
                self.assertFalse([mark for mark in marks if chr(mark) in saved])
                self.session.decide(approval_id, "allow")
                self.assertEqual(self.records[-1]["status"], "allowed")

    def test_codes_count_toward_the_display_limit(self):
        """A text that fits only without its codes is cut on the card, so it cannot be allowed."""
        marks = chr(0x200F) * (DISPLAY_LIMIT // 2)
        self.patch_file(path="/other/file", diff=marks, kind={"type": "add"})
        for index, fields in enumerate([{"command": marks}, {"method": FILE_APPROVAL}]):
            self.request(request_id=index, **fields)
            self.assertFalse(self.records[-1]["can_allow"])


    def test_only_a_new_file_can_be_allowed_with_an_empty_diff(self):
        """A new file with no content says so; a missing diff, or an empty one of another change, stays denied."""
        for kind, diff, allowed in [("add", "", True), ("add", None, False), ("update", "", False), ("delete", "", False)]:
            with self.subTest(kind=kind, diff=diff):
                self.start_session()
                self.patch_file(path="/other/file", diff=diff, kind={"type": kind})
                approval_id = self.request(method=FILE_APPROVAL)
                self.assertEqual(self.records[-1]["can_allow"], allowed)
                self.assertEqual(self.records[-1]["changes"][0]["diff"], "Empty file" if allowed else "")
                if allowed:
                    self.session.decide(approval_id, "allow")
                    self.assertEqual(self.writer.messages()[-1]["result"], {"decision": "accept"})

    def test_a_pending_patch_with_the_same_shown_text_still_expires(self):
        """An update that only looks the same on the card is another change, so it ends the review."""
        for before, after in [("", "Empty file"), (chr(0x202E), "<U+202E>")]:
            with self.subTest(after=after):
                self.start_session()
                self.patch_file(path="/other/file", diff=before, kind={"type": "add"})
                self.request(method=FILE_APPROVAL)
                with self.assertRaises(ValueError): self.patch_file(path="/other/file", diff=after, kind={"type": "add"})

    def test_changing_a_pending_patch_expires_its_review(self):
        """A pending approval cannot silently authorize a different diff or destination."""
        params = {"threadId": "thread", "turnId": "turn", "itemId": "item", "changes": [{"path": "/other/file", "diff": "+first", "kind": {"type": "add"}}]}
        self.session.receive({"method": "item/fileChange/patchUpdated", "params": params})
        approval_id = self.request(method=FILE_APPROVAL)
        self.session.receive({"method": "item/fileChange/patchUpdated", "params": params})
        self.assertEqual(self.records[-1]["status"], "pending")
        params["changes"][0]["diff"] = "+different"
        self.session.read(io.StringIO(json.dumps({"method": "item/fileChange/patchUpdated", "params": params}) + "\n"))
        self.assertIn("updated while permission was pending", self.session.error)
        self.assertEqual(self.records[-1]["status"], "expired")
        with self.assertRaises(LookupError): self.session.decide(approval_id, "allow")
        self.assertFalse(any("result" in item for item in self.writer.messages()))

    def test_resolved_expired_and_cancelled_requests_reject_old_buttons(self):
        """Server resolution, cancellation, and EOF invalidate live browser request IDs."""
        approval_id = self.request()
        self.session.receive({"method": "serverRequest/resolved", "params": {"requestId": 0, "threadId": "thread"}})
        with self.assertRaises(LookupError): self.session.decide(approval_id, "allow")
        next_id = self.request(request_id=1)
        self.active = False
        with self.assertRaises(LookupError): self.session.decide(next_id, "allow")
        self.session.close()
        self.assertTrue(self.session.finished.is_set())
        self.assertEqual([r["status"] for r in self.records], ["expired", "expired"])
        self.assertFalse(any("result" in m for m in self.writer.messages()))

    def test_unknown_and_broad_permission_requests_are_never_auto_approved(self):
        """Unsupported requests get errors or an empty grant, allowing the turn to continue."""
        self.request(method="item/permissions/requestApproval", permissions={"network": {"enabled": True}})
        self.assertEqual(self.writer.messages()[-1]["result"], {"permissions": {}, "scope": "turn"})
        self.request(method="unsupported/method")
        self.assertEqual(self.writer.messages()[-1]["error"]["code"], -32601)
        self.assertFalse(self.records)

    def test_mismatched_turn_and_malformed_transport_stop_without_approval(self):
        """A request cannot cross turns; a malformed transport expires all pending grants."""
        with self.assertRaises(ValueError): self.request(turnId="old")
        self.request()
        self.session.read(io.StringIO("not json\n"))
        self.assertTrue(self.session.error)
        self.assertEqual(self.records[-1]["status"], "expired")

    def test_a_stopped_run_says_why_in_plain_words(self):
        """Each way a run breaks off gives its real reason without internal words, and a later loss does not hide it."""
        wrong_turn = {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "old"}}}
        failed_turn = {"method": "turn/completed", "params": {"threadId": "thread", "turn": {
            "id": "turn", "status": "failed", "error": {"message": "model failed"}}}}

        def own_process(*messages):
            self.session.read(io.StringIO("".join(json.dumps(message) + "\n" for message in messages)))

        def live_process(message):
            host = SimpleNamespace(lock=threading.RLock(), _generation=1, _note=lambda *_args: None,
                                   chats={"chat": SimpleNamespace(session=self.session)},
                                   chat_for_thread=lambda _thread: "chat")
            HostReader._route(host, message, 1)

        cases = (  # name, how the output reaches the session, the output, the reason that must show
            ("Codex ended", own_process, (), "Codex stopped"),
            ("error on its own process", own_process, (wrong_turn,), "completion does not belong"),
            ("error on the live process", live_process, (wrong_turn,), "completion does not belong"),
            ("Codex reported a failure", own_process, (failed_turn,), "model failed"),
        )
        for name, deliver, output, reason in cases:
            with self.subTest(name):
                self.start_session()
                deliver(*output)
                self.assertTrue(self.session.finished.is_set())
                self.session.fail("The process ended later.")
                self.assertIn(reason, self.session.error)
                self.assertNotIn("ended later", self.session.error)
                self.assertNotIn("permission connection", self.session.error)

    def collab(self, sender, receiver, tool="spawnAgent"):
        """Report a completed collab item of the sender's thread that names the receiver."""
        self.session.receive({"method": "item/completed", "params": {
            "threadId": sender, "turnId": "turn" if sender == "thread" else "other-turn",
            "item": {"id": "collab", "type": "collabAgentToolCall", "tool": tool, "status": "completed", "senderThreadId": sender, "receiverThreadIds": [receiver]}}})

    def test_a_helper_request_is_declined_and_the_turn_goes_on(self):
        """A request from a helper of this chat gets a decline and one line, no card, and the answer still arrives."""
        card = {"mode": "form", "serverName": "home_assistant_mcp", "_meta": {
            "codex_approval_kind": "mcp_tool_call", "tool_params": {}},
            "message": 'Allow the home_assistant_mcp MCP server to run tool "call_service_tool"?'}
        command, tool = {"decision": "decline"}, {"action": "decline", "content": None, "_meta": None}
        cases = (("child", COMMAND_APPROVAL, {}, command), ("child", FILE_APPROVAL, {}, command), ("child", TOOL_APPROVAL, card, tool), ("grandchild", COMMAND_APPROVAL, {}, command))
        for thread_id, method, fields, result in cases:
            with self.subTest(thread=thread_id, method=method):
                self.start_session()
                self.collab("thread", "child")
                self.collab("child", "grandchild")
                before = len(self.events)
                self.request(method=method, request_id="ask", threadId=thread_id, turnId="other-turn", **fields)
                self.assertEqual(self.writer.messages()[-1], {"id": "ask", "result": result})
                self.assertEqual([event["type"] for event in self.events[before:]], ["error"])
                self.assertFalse(self.records)
                self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": {
                    "id": "answer", "type": "agentMessage", "phase": "final_answer", "text": "Done"}}})
                self.session.receive({"method": "turn/completed", "params": {
                    "threadId": "thread", "turn": {"id": "turn", "status": "completed"}}})
                self.assertEqual((self.finals, self.session.returncode), (["Done"], 0))

    def test_the_log_line_shows_the_final_status_of_a_tool_decision(self):
        """The decide line for a tool names the owner's decision, or the expiry when the decision did not reach Codex."""
        card = {"method": TOOL_APPROVAL, "serverName": "codex_apps", "mode": "form", "message": 'Allow GitHub to run tool "create_pull_request"?',
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {}}}
        for lost in (False, True):
            with self.subTest(delivery="lost" if lost else "delivered"):
                self.start_session()
                self.request(**card)
                if lost: self.session.on_approvals = lambda records: (_ for _ in ()).throw(OSError("disk full"))
                with patch("sys.stdout", new_callable=io.StringIO) as log:
                    if lost: self.assertRaises(OSError, self.session.decide, self.records[-1]["approval_id"], "allow")
                    else: self.session.decide(self.records[-1]["approval_id"], "allow")
                outcome = "expired: the owner's decision did not reach Codex" if lost else "allowed by the owner"
                self.assertEqual(log.getvalue(), f"Tool call codex_apps.create_pull_request {outcome}.\n")

    def test_a_scheduled_push_is_refused_at_once_and_the_notice_says_that_it_waits(self):
        """Nobody attends a scheduled run: a push gets an answer at once, as a device call does."""
        push = {"path": "/share/house", "repository": "example-owner/house", "branch": "porch"}
        comment = {"operation": "issue_comment", "repository": "example-owner/house", "number": 4, "body": "Done."}
        for name, tool, arguments, notice in (
                ("codex_github", "github_push", push, "a push to GitHub waits for your answer"),
                ("codex_github", "github_write", comment, "a text for GitHub waits for your answer"),
                ("home_assistant_mcp", "call_service_tool", {"domain": "light", "service": "turn_on"}, "a step needs your yes")):
            with self.subTest(tool=tool):
                self.start_session()
                self.session.unattended = True
                self.request(method=TOOL_APPROVAL, serverName=name, mode="form",
                             message=f'Allow the {name} MCP server to run tool "{tool}"?',
                             _meta={"codex_approval_kind": "mcp_tool_call", "tool_params": arguments})
                self.assertEqual(self.writer.messages()[-1]["result"]["action"], "decline")
                self.assertFalse(self.session.waiting_for_user())
                records = [{**record, "turn_id": "run"} for record in self.records]
                task = {"task_source": "schedule", "current_turn_id": "run", "approvals": records, "turns": [{"turn_id": "run", "needs_yes": server.needs_yes_steps(records)}]}
                with patch.dict(server.state.tasks, {"t": task}, clear=True), patch.object(server, "notify") as notify, \
                        patch.object(server, "schedule_name", return_value="Evening check"), \
                        patch.object(server.notices_engine, "schedule_name", return_value="Evening check"):
                    server.notify_task_outcome("t", "completed", "")
                notify.assert_called_once()
                self.assertIn(notice, notify.call_args.args[1])

    def shared_session(self) -> AppServerSession:
        """A session on the shared connection: the host owns the reader, names the thread on attach and feeds the tracker."""
        self.writer = Transport()
        self.records = []
        self.events = []
        self.finals = []
        self.active = True
        self.session = AppServerSession(
            self.writer, lock=threading.RLock(),
            thread_params={"threadId": "thread", "sandbox": "workspace-write", "approvalPolicy": "on-request",
                           "approvalsReviewer": "user"},
            turn_params={"input": [{"type": "text", "text": "Check a sensor"}]}, on_event=self.events.append,
            on_approvals=lambda records: setattr(self, "records", records), on_final=self.finals.append,
            is_active=lambda: self.active, redact=lambda text: text, helper_chat="task", owns_connection=False)
        self.session.start()
        return self.session

    def test_the_dedicated_connection_feeds_the_tracker_and_the_shared_one_leaves_it_to_the_host(self):
        """A session on a connection it owns feeds the tracker, registers its helpers and keeps its parent-only guards;
        on the shared connection it feeds nothing and leaves the host's child_threads set untouched."""
        self.start_session(helper_chat="task")
        self.collab("thread", "child-1")
        self.session.receive({"method": "turn/started", "params": {"threadId": "child-1", "turn": {"id": "turn-c"}}})
        self.assertEqual(self.session.child_threads, {"child-1"})
        (row,) = self.session.helpers.snapshot("task")["turns"]["worker-turn-1"]
        self.assertEqual((row["child_id"], row["status"], row["addressable"]), ("child-1", RUNNING, True))
        # Parent-only guards stay intact: helper approval is declined, and helper usage / auto-review are ignored.
        self.request(request_id="ask", threadId="child-1", turnId="turn-c")
        self.assertEqual(self.writer.messages()[-1], {"id": "ask", "result": {"decision": "decline"}})
        self.assertFalse(self.records)
        before_events = len(self.events)
        self.session.receive({"method": "thread/tokenUsage/updated", "params": {
            "threadId": "child-1", "turnId": "turn-c",
            "tokenUsage": {"last": {"totalTokens": 5}, "total": {"totalTokens": 5}, "modelContextWindow": 100}}})
        self.session.receive({"method": "item/autoApprovalReview/started", "params": {
            "threadId": "child-1", "turnId": "turn-c", "reviewId": "r1"}})
        self.assertEqual(len(self.events), before_events)
        self.session.receive({"method": "turn/completed", "params": {
            "threadId": "child-1", "turn": {"id": "turn-c", "status": "completed"}}})
        (settled,) = self.session.helpers.snapshot("task")["turns"]["worker-turn-1"]
        self.assertEqual((settled["status"], settled["addressable"]), (DONE, False))

        # A foreign-owned thread in a spawn is rejected on a dedicated connection and never added to child_threads.
        self.session.helpers.begin("other-chat", "worker-turn-other", "foreign-thread")
        self.collab("thread", "foreign-thread")
        self.assertNotIn("foreign-thread", self.session.child_threads)
        with self.assertRaises(ValueError):
            self.request(request_id="foreign-ask", threadId="foreign-thread", turnId="turn-f")

        # On the shared connection, attach gives the session the host's child_threads set by reference: the session
        # must neither mutate it nor feed the tracker, so it cannot undo the host's ownership checks.
        dedicated = self.session
        shared = self.shared_session()
        shared.helpers.begin("task", "worker-turn-shared", "thread")
        host_children: set[str] = set()
        shared.child_threads = host_children
        shared.receive({"id": self.writer.messages()[-1]["id"], "result": {"turn": {"id": "shared-app-turn"}}})
        shared.helpers.begin("task", "worker-turn-next", "thread")
        self.collab("thread", "child-1")
        self.assertEqual((host_children, shared.helpers.snapshot("task")), (set(), {"revision": 0, "turns": {}}))
        self.assertEqual(shared.helpers.origin_for_row("task", "shared-app-turn"), "worker-turn-shared")
        self.assertNotEqual(dedicated.helpers.snapshot("task"), shared.helpers.snapshot("task"))

    def test_a_request_from_any_other_thread_still_stops(self):
        """Only a spawn item of this chat makes a thread its helper; a receiver that the model wrote does not."""
        for sender, tool in (("thread", "sendInput"), ("other", "spawnAgent")):
            with self.subTest(sender=sender, tool=tool):
                self.start_session()
                self.collab(sender, "stranger", tool)
                sent = len(self.writer.messages())
                with self.assertRaises(ValueError): self.request(threadId="stranger", turnId="other-turn")
                self.assertEqual(len(self.writer.messages()), sent)
                self.assertFalse(self.records)

    def test_request_before_the_turn_starts_is_refused(self):
        """Before the turn starts, a request with an empty turn id does not match the empty active turn."""
        early = AppServerSession(
            Transport(), lock=threading.RLock(), thread_params={"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params={"input": []}, on_event=self.events.append, on_approvals=lambda records: setattr(self, "records", records),
            on_final=self.finals.append, is_active=lambda: True, redact=lambda text: text)
        early.start()
        early.receive({"id": "worker-1", "result": {}})
        early.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
        self.assertEqual(early.turn_id, "")
        for request_id, method in enumerate((COMMAND_APPROVAL, FILE_APPROVAL), 7):
            with self.subTest(method=method), self.assertRaises(ValueError):
                early.receive({"id": request_id, "method": method, "params": {"threadId": "thread", "turnId": "", "itemId": "item", "command": "ls", "cwd": "/homeassistant"}})
        self.assertFalse(self.records)
        self.assertFalse({7, 8} & {message.get("id") for message in early.writer.messages()})

    def test_repeated_request_id_is_an_error_also_at_the_request_limit(self):
        """At the limit a new request is declined, but a repeated live request id still stops the exchange."""
        for request_id in range(REQUEST_LIMIT): self.request(request_id=request_id)
        self.assertEqual(len(self.records), REQUEST_LIMIT)
        sent = len(self.writer.messages())
        with self.assertRaises(ValueError): self.request(request_id=0)
        self.assertEqual(len(self.writer.messages()), sent)
        self.request(request_id=REQUEST_LIMIT)
        self.assertEqual(self.writer.messages()[-1], {"id": REQUEST_LIMIT, "result": {"decision": "decline"}})
        self.assertEqual(len(self.records), REQUEST_LIMIT)

    def test_plan_update_becomes_one_to_do_step_and_a_malformed_one_is_ignored(self):
        """Codex's plan is shown as a to-do step; an update of the wrong shape or turn changes nothing."""
        def plan(entries, *, turn="turn", thread="thread"):
            self.session.receive({"method": "turn/plan/updated", "params": {"threadId": thread, "turnId": turn, "plan": entries}})

        plan([{"step": "Read the automation", "status": "completed"}, {"step": "Fix the trigger", "status": "inProgress"}])
        self.assertEqual(self.events[-1], {"type": "item.updated", "item": {"id": "app-server:plan", "type": "todo_list",
                         "items": [{"text": "Read the automation", "completed": True}, {"text": "Fix the trigger", "completed": False}]}})
        seen = len(self.events)
        malformed = (
            None, "Read the automation", {"step": "Read", "status": "pending"}, [None], [["Read", "pending"]],
            [{"status": "pending"}], [{"step": "Read"}], [{"step": 1, "status": "pending"}],
            [{"step": "Read", "status": None}], [{"step": "Read", "status": "pending"}, "Fix"], [{"step": "Read", "status": "pending"}] * 51,
        )
        for entries in malformed:
            with self.subTest(entries=entries):
                plan(entries)
        plan([{"step": "Other turn", "status": "pending"}], turn="old")
        plan([{"step": "Other thread", "status": "pending"}], thread="other")
        self.assertEqual(len(self.events), seen)
        self.assertIsNone(self.session.error or None)

    def test_final_answer_uses_completed_item_and_expires_pending_requests(self):
        """Only a completed assistant message becomes the structured final output."""
        self.request()
        self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": {
            "id": "answer", "type": "agentMessage", "phase": "final_answer", "text": '{"status":"completed","summary":"Done"}'}}})
        self.session.receive({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn", "status": "completed"}}})
        self.assertEqual(self.session.returncode, 0)
        self.assertEqual(len(self.finals), 1)
        self.assertEqual(self.records[0]["status"], "expired")

    def test_failed_turn_does_not_publish_partial_answer(self):
        """A final-looking message cannot turn a failed turn into success."""
        self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": {
            "id": "answer", "type": "agentMessage", "text": "partial"}}})
        self.session.receive({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn", "status": "failed", "error": {"message": "model failed"}}}})
        self.assertEqual(self.session.returncode, 1)
        self.assertFalse(self.finals)
        self.assertEqual(self.session.error, "model failed")

    def test_activity_omits_image_bytes_and_unrequested_reasoning_content(self):
        """The activity log keeps requested summaries and leaves binary output in its artifact store."""
        for item in [{"id": "image", "type": "imageGeneration", "result": "image-bytes"}, {"id": "thought", "type": "reasoning", "summary": ["Checking the configuration"], "content": ["private-content"]}]:
            self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": item}})
        recorded = json.dumps(self.events)
        self.assertNotIn("image-bytes", recorded)
        self.assertNotIn("private-content", recorded)
        self.assertIn("Checking the configuration", recorded)

    def test_compaction_notices(self):
        """Compaction updates the same notice during an answer and survives saving."""
        task_id = "compaction-test"
        cases = (
            (None, "started", "first", "thread", "turn", ("running",)), (None, "completed", "first", "other", "turn", ("running",)),
            (None, "completed", "first", "thread", "other", ("running",)), (None, "completed", "first", "thread", "turn", ("done",)),
            (None, "completed", "second", "thread", "turn", ("done", "done")), (None, "started", "third", "thread", "turn", ("done", "done", "running")),
            ("compact", "started", "first", "thread", "turn", ()), ("compact", "completed", "first", "thread", "turn", ()),
            ("review", "completed", "first", "thread", "turn", ("done",)),
        )
        for command in (None, "compact", "review"):
            self.start_session(command)
            server.start_activity(task_id, "turn")
            self.addCleanup(server.state.task_activity.pop, task_id, None)

            def record(event):
                self.events.append(event)
                server.record_activity_event(task_id, event)

            self.session.on_event = record
            for mode, method, item_id, thread_id, turn_id, statuses in cases:
                if mode != command: continue
                with self.subTest(command=command, method=method, item=item_id, thread=thread_id, turn=turn_id):
                    before = len(self.events)
                    self.session.receive({"method": f"item/{method}", "params": {"threadId": thread_id, "turnId": turn_id, "item": {
                        "id": item_id, "type": "contextCompaction", "status": "failed", "text": "Invented discarded context"}}})
                    if command == "compact" or (thread_id, turn_id) != ("thread", "turn"):
                        self.assertEqual(len(self.events), before)
                    with server.state.lock:
                        live = server.activity_payload_locked(server.state.task_activity[task_id])
                    self.assertEqual(
                        [(step["id"], step["kind"], step["status"]) for step in live["steps"]],
                        [(name, "notice", status) for name, status in zip(("first", "second", "third"), statuses)])
                    for step in live["steps"]: self.assertIn("shortening" if step["status"] == "running" else "shortened", step["text"])
                    self.assertNotIn("Invented discarded context", json.dumps([self.events, live]))
            if command != "compact":
                item = ({"type": "exitedReviewMode", "review": "Review result"} if command == "review" else {"type": "agentMessage", "phase": "final_answer", "text": "Answer"})
                self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": {"id": "answer", **item}}})
            self.session.receive({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn", "status": "completed"}}})
            self.assertEqual(self.finals, [{None: "Answer", "compact": COMPACT_ANSWER, "review": "Review result"}[command]])
            with tempfile.TemporaryDirectory(dir=".") as directory:
                with patch.object(server.activity_events_engine, "activity_file", return_value=Path(directory) / "activity.json"), \
                        patch.object(task_records, "write_task_log"):
                    server.finish_activity(task_id)
                    stored = server.load_stored_activity(task_id, "turn")
            self.assertEqual(stored["steps"], live["steps"])

    def test_reasoning_summary_stream_updates_one_activity_step_until_completion(self):
        """Summary deltas reach the live activity, while other turns and raw content do not."""
        server.start_activity("stream-test", "turn")
        self.addCleanup(self.drop_stream_activity)
        self.session.on_event = lambda event: server.record_activity_event("stream-test", event)
        def receive(method, **fields):
            self.session.receive({"method": method, "params": {"threadId": "thread", "turnId": "turn", **fields}})
        receive("item/started", item={"id": "thought", "type": "reasoning", "summary": [], "content": ["private-content"]})
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="Checking ")
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="settings")
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=1, delta="Next step")
        with server.state.lock:
            payload = server.activity_payload_locked(server.state.task_activity["stream-test"])
        self.assertEqual(len(payload["steps"]), 1)
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        self.assertEqual(payload["steps"][0]["status"], "running")
        for thread, turn in [("other", "turn"), ("thread", "other")]:
            self.session.receive({"method": "item/reasoning/summaryTextDelta", "params": {"threadId": thread, "turnId": turn, "itemId": "thought", "summaryIndex": 0, "delta": "wrong"}})
        with server.state.lock:
            payload = server.activity_payload_locked(server.state.task_activity["stream-test"])
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        receive("item/completed", item={"id": "thought", "type": "reasoning", "summary": ["Checking settings", "Next step"], "content": ["private-content"]})
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="late")
        with server.state.lock:
            payload = server.activity_payload_locked(server.state.task_activity["stream-test"])
        self.assertEqual(len(payload["steps"]), 1)
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        self.assertEqual(payload["steps"][0]["status"], "done")
        self.assertNotIn("private-content", json.dumps(payload))

    def send_answer_step(self, kind, *fields):
        """Send one row entry of the answer table as the notification Codex makes of it."""
        if kind in {"turn", "end"}:
            turn_id, status = (fields[0], "inProgress") if kind == "turn" else ("turn", fields[0])
            self.session.receive({"method": "turn/started" if kind == "turn" else "turn/completed", "params": {
                "threadId": "thread", "turn": {"id": turn_id, "status": status}}})
            return
        item_id, value, *rest = fields
        params = {"threadId": "thread", "turnId": rest.pop() if len(rest) > (kind == "done") else "turn"}
        if kind == "piece":
            self.session.receive({"method": "item/agentMessage/delta", "params": {**params, "itemId": item_id, "delta": value}})
            return
        item = {"id": item_id, "type": "agentMessage", "phase": value, "text": rest[0] if rest else ""}
        self.session.receive({"method": "item/started" if kind == "start" else "item/completed", "params": {**params, "item": item}})

    def test_the_answer_that_is_being_written(self):
        """What Codex sent, the answer so far that the read carries, and what stands after the turn has ended."""
        final, limit = "final_answer", approvals.ANSWER_MAX_LENGTH
        value, label = secrets.token_hex(16), ANSWER_VALUE_LABEL
        full, long = "The porch light is on.", "word " * (limit // 5)
        porch = [("start", "a", final), ("piece", "a", "The porch "), ("piece", "a", "light is on. ")]
        whole = [("done", "a", final, full), ("end", "completed")]
        stop = [("end", "interrupted")]
        rows = (  # name, what Codex sent, the partial, the message steps, how the turn ends, the saved partial, the answers
            ("a piece of the answer", porch, "The porch light is on. ", [], stop, "The porch light is on. ", []),
            ("a piece of a message without a phase", [("start", "a", None), *porch[1:]], "The porch light is on. ", [],
             stop, "The porch light is on. ", []),
            ("a word that is not complete", [*porch[:2], ("piece", "a", "lig")], "The porch ", [], stop, "The porch ", []),
            ("a piece of commentary", [("start", "c", "commentary"), ("piece", "c", "Reading "),
                                       ("done", "c", "commentary", "Reading the file.")],
             None, ["Reading the file."], stop, None, []),
            ("the turn ends", porch, "The porch light is on. ", [], whole, None, [full]),
            ("the message is complete and the turn stops", [*porch, whole[0]], full, [], stop, full, []),
            ("two messages", [("start", "a", final), ("piece", "a", "First "), ("start", "b", final),
                              ("piece", "b", "second "), ("piece", "a", "part ")],
             "First part \n\nsecond ", [], stop, "First part \n\nsecond ", []),
            ("a complete message without a phase is a step", [("start", "a", None), ("piece", "a", "First "),
                                                              ("done", "a", None, "First part."), ("start", "b", final),
                                                              ("piece", "b", "second ")],
             "second ", ["First part."], stop, "second ", []),
            ("a message that never started", [("piece", "x", "Lost words ")], None, [], stop, None, []),
            ("no open turn", [("turn", ""), ("start", "a", final, ""), ("piece", "a", "Lost words ", ""),
                              ("start", "b", final, "Early text ", "")],
             None, [], [], None, []),
            ("whitespace after password label", [("start", "a", final), ("piece", "a", "password" + " " * (limit - 8))],
             "password" + " " * (limit - 8), [], stop, "password" + " " * (limit - 8), []),
            ("a late piece of the old turn", [*porch, ("turn", "next"), ("piece", "a", "Lost words ", "turn")],
             None, [], [], None, []),
            ("a masked value in two pieces", [("start", "a", final), ("piece", "a", f"Use {label}{value[:16]}"),
                                              ("piece", "a", f"{value[16:]} now. ")],
             f"Use {label}[redacted] now. ", [], stop, f"Use {label}[redacted] now. ", []),
            ("a part of a masked value", [("start", "a", final), ("piece", "a", f"Use {label}{value[:16]}")],
             "Use ", [], stop, "Use ", []),
            ("a piece past the limit", [("start", "a", final), ("piece", "a", long), ("piece", "a", "more ")],
             long, [], [("done", "a", final, long + "more"), ("end", "completed")], None, [long + "more"]),
            ("no piece", [("start", "a", final)], None, [], whole, None, [full]),
        )
        self.addCleanup(self.drop_stream_activity)
        for name, sent, partial, messages, ending, saved, finals in rows:
            with self.subTest(name), tempfile.TemporaryDirectory() as directory, \
                    patch.object(server, "api_token", return_value=value), \
                    patch.object(server.activity_events_engine, "activity_file", return_value=Path(directory) / "activity.json"), \
                    patch.object(task_records, "write_task_log"):
                self.start_session()
                server.start_activity("stream-test", "turn")
                self.session.on_event = lambda event: server.record_activity_event("stream-test", event)

                def read(after=0):
                    with server.state.lock:
                        payload = server.activity_payload_locked(server.state.task_activity["stream-test"], after)
                    for part in (value[:16], value[16:]): self.assertNotIn(part, json.dumps(payload))
                    return payload

                for step in sent:
                    self.send_answer_step(*step)
                    read()
                live = read()
                self.assertEqual(live.get("partial"), partial)
                self.assertEqual([step["text"] for step in live["steps"] if step["kind"] == "message"], messages)
                newer = read(after=live["seq"])  # A poll for newer steps only still gets the words.
                self.assertEqual((newer["turn_id"], newer["steps"], newer.get("partial")), ("turn", [], partial))
                for step in ending: self.send_answer_step(*step)
                self.assertEqual(read().get("partial"), saved)
                self.assertEqual(self.finals, finals)
                server.finish_activity("stream-test")
                self.assertNotIn("stream-test", server.state.task_activity)
                stored = server.stored_activity_payload("stream-test", "turn", live["seq"])
                self.assertEqual((stored["turn_id"], stored["running"], stored.get("partial")), ("turn", False, saved))
                self.assertNotIn(value[:16], json.dumps(stored))

    def drop_stream_activity(self):
        with server.state.lock:
            server.state.task_activity.pop("stream-test", None)

    def test_reasoning_summary_ignores_bad_and_unbounded_deltas(self):
        """Invalid or late updates cannot create a step or grow the session without bound."""
        def send(index, delta, item="thought"):
            self.session.receive({"method": "item/reasoning/summaryTextDelta", "params": {"threadId": "thread", "turnId": "turn", "itemId": item, "summaryIndex": index, "delta": delta}})
        before = len(self.events)
        send(0, "no start")
        self.assertEqual(len(self.events), before)
        self.session.receive({"method": "item/started", "params": {"threadId": "thread", "turnId": "turn", "item": {"id": "thought", "type": "reasoning", "summary": []}}})
        before = len(self.events)
        for index, delta in [(-1, "x"), (50, "x"), (True, "x"), (0, None)]:
            send(index, delta)
        self.assertEqual(len(self.events), before)
        send(0, "x" * (DISPLAY_LIMIT + 100))
        self.assertEqual(len(self.events[-1]["item"]["text"]), DISPLAY_LIMIT)
        before = len(self.events)
        send(0, "extra")
        self.assertEqual(len(self.events), before)
        self.session.close()
        self.assertEqual(self.session._reasoning_summaries, {})

    def test_write_failure_stops_transport_and_refuses_retry(self):
        """A broken stdin cannot leave a decision available for a later retry."""
        approval_id = self.request()
        with patch.object(self.writer, "write", side_effect=BrokenPipeError("closed")):
            with self.assertRaises(OSError): self.session.decide(approval_id, "allow")
        self.assertTrue(self.session.finished.is_set())
        self.assertEqual(self.records[-1]["status"], "expired")
        with self.assertRaises(LookupError): self.session.decide(approval_id, "allow")

    def test_question_fields_rejects_falsy_non_list_required(self):
        for bad_required in (False, 0, ""):
            with self.subTest(required=bad_required), self.assertRaises(ValueError):
                approvals._question_fields({
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": bad_required,
                })
