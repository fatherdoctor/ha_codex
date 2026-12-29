"""Native approval correlation, authentication, single-use decisions, and cleanup."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server
from approvals import (AppServerSession, COMMAND_APPROVAL, COMPACT_ANSWER, FILE_APPROVAL, DISPLAY_LIMIT, REQUEST_LIMIT,
                       TOOL_APPROVAL)


ADMIN_ID = "a" * 32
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

    def start_session(self, command=None):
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
            is_active=lambda: self.active, redact=lambda text: text.replace("secret-value", "[redacted]"), command=command)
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
        tool = {"method": TOOL_APPROVAL, "serverName": "home_assistant_setup", "mode": "form",
                "message": 'Allow the home_assistant_setup MCP server to run tool "device"?', "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {"note": raw}}}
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

    def test_a_finished_save_has_the_arguments_of_its_card(self):
        """The worker finds the card of a finished save by its arguments, also when they hold a direction mark."""
        arguments = {"note": f"Porch{chr(0x200F)} lamp"}
        self.request(method=TOOL_APPROVAL, serverName="home_assistant_setup", mode="form",
                     message='Allow the home_assistant_setup MCP server to run tool "device"?', _meta={"codex_approval_kind": "mcp_tool_call", "tool_params": arguments})
        self.session.receive({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn", "item": {
            "id": "save", "type": "mcpToolCall", "server": "home_assistant_setup", "tool": "device", "status": "completed", "arguments": arguments}}})
        self.assertEqual(self.events[-1]["item"]["arguments"], json.loads(self.records[-1]["arguments"]))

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

    def collab(self, sender, receiver, tool="spawnAgent"):
        """Report a completed collab item of the sender's thread that names the receiver."""
        self.session.receive({"method": "item/completed", "params": {
            "threadId": sender, "turnId": "turn" if sender == "thread" else "other-turn",
            "item": {"id": "collab", "type": "collabAgentToolCall", "tool": tool, "status": "completed", "senderThreadId": sender, "receiverThreadIds": [receiver]}}})

    def test_a_helper_request_is_declined_and_the_turn_goes_on(self):
        """A request from a helper of this chat gets a decline and one line, no card, and the answer still arrives."""
        card = {"mode": "form", "serverName": "home_assistant_call", "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {}},
                "message": 'Allow the home_assistant_call MCP server to run tool "call"?'}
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
                ("codex_github", "github_push", push, "a push to GitHub waits for your answer"), ("codex_github", "github_write", comment, "a text for GitHub waits for your answer"),
                ("home_assistant_call", "call", {"service": "light.turn_on"}, "a step needs your yes")):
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
                with patch.dict(server.tasks, {"t": task}, clear=True), patch.object(server, "notify") as notify, \
                        patch.object(server, "schedule_name", return_value="Evening check"):
                    server.notify_task_outcome("t", "completed", "")
                notify.assert_called_once()
                self.assertIn(notice, notify.call_args.args[1])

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
            self.addCleanup(server.task_activity.pop, task_id, None)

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
                    with server.lock:
                        live = server.activity_payload_locked(server.task_activity[task_id])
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
                with patch.object(server, "activity_file", return_value=Path(directory) / "activity.json"), \
                        patch.object(server, "write_task_log"):
                    server.finish_activity(task_id)
                    stored = server.load_stored_activity(task_id, "turn")
            self.assertEqual(stored["steps"], live["steps"])

    def test_reasoning_summary_stream_updates_one_activity_step_until_completion(self):
        """Summary deltas reach the live activity, while other turns and raw content do not."""
        server.start_activity("stream-test", "turn")
        self.session.on_event = lambda event: server.record_activity_event("stream-test", event)
        def receive(method, **fields):
            self.session.receive({"method": method, "params": {"threadId": "thread", "turnId": "turn", **fields}})
        receive("item/started", item={"id": "thought", "type": "reasoning", "summary": [], "content": ["private-content"]})
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="Checking ")
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="settings")
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=1, delta="Next step")
        with server.lock:
            payload = server.activity_payload_locked(server.task_activity["stream-test"])
        self.assertEqual(len(payload["steps"]), 1)
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        self.assertEqual(payload["steps"][0]["status"], "running")
        for thread, turn in [("other", "turn"), ("thread", "other")]:
            self.session.receive({"method": "item/reasoning/summaryTextDelta", "params": {"threadId": thread, "turnId": turn, "itemId": "thought", "summaryIndex": 0, "delta": "wrong"}})
        with server.lock:
            payload = server.activity_payload_locked(server.task_activity["stream-test"])
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        receive("item/completed", item={"id": "thought", "type": "reasoning", "summary": ["Checking settings", "Next step"], "content": ["private-content"]})
        receive("item/reasoning/summaryTextDelta", itemId="thought", summaryIndex=0, delta="late")
        with server.lock:
            payload = server.activity_payload_locked(server.task_activity["stream-test"])
        self.assertEqual(len(payload["steps"]), 1)
        self.assertEqual(payload["steps"][0]["text"], "Checking settings\nNext step")
        self.assertEqual(payload["steps"][0]["status"], "done")
        self.assertNotIn("private-content", json.dumps(payload))
        with server.lock:
            server.task_activity.pop("stream-test", None)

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


class SharedConnectionTests(unittest.TestCase):
    """A session on a connection that it does not own: the process and the thread are already live."""

    def make(self, *, thread_params=None, turn_params=None, active=True):
        """Return a session that is attached to the loaded thread "live-thread" of a shared transport."""
        return AppServerSession(
            self.writer, lock=threading.RLock(),
            thread_params=thread_params if thread_params is not None else {"threadId": "live-thread", "sandbox": "read-only", "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params=turn_params if turn_params is not None else {"input": [{"type": "text", "text": "Check a sensor"}], "approvalPolicy": "on-request", "model": "test-model"},
            on_event=self.events.append, on_approvals=lambda records: setattr(self, "records", records), on_final=self.finals.append,
            is_active=lambda: active, redact=lambda text: text, owns_connection=False)

    def setUp(self):
        """Capture what the sessions write to one shared input."""
        self.writer = Transport()
        self.writer.ended = False
        self.events = []
        self.finals = []
        self.records = []

    def test_start_sends_only_the_turn_with_the_model(self):
        """No initialize and no thread request: the first message is turn/start on the live thread."""
        session = self.make()
        session.start()
        messages = self.writer.messages()
        self.assertEqual([item.get("method") for item in messages], ["turn/start"])
        self.assertEqual(messages[0]["params"]["threadId"], "live-thread")
        self.assertEqual(messages[0]["params"]["model"], "test-model")
        self.assertEqual(messages[0]["params"]["input"], [{"type": "text", "text": "Check a sensor"}])
        self.assertEqual(self.events[0], {"type": "thread.started", "thread_id": "live-thread"})
        self.assertTrue(session.turn_running)

    def test_the_thread_model_is_not_copied_into_the_turn(self):
        """The caller names the model in the turn (server.turn_model); a turn without one stays without one."""
        session = self.make(thread_params={"threadId": "live-thread", "model": "thread-model"},
                            turn_params={"input": []})
        session.start()
        self.assertNotIn("model", self.writer.messages()[0]["params"])

    def test_a_shared_session_needs_a_thread_id(self):
        """Without a loaded thread there is nothing to attach to; the caller uses the start path."""
        for params in ({}, {"threadId": ""}, {"threadId": None}, {"threadId": ["live-thread"]}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.make(thread_params=params)

    def test_inactive_exchange_sends_nothing(self):
        """A canceled exchange does not start a turn on the shared process."""
        session = self.make(active=False)
        session.start()
        self.assertEqual(self.writer.getvalue(), "")
        self.assertTrue(session.finished.is_set())
        self.assertFalse(self.writer.ended)

    def test_request_ids_are_unique_to_each_session(self):
        """Two chats on one process never send the same request ID, so each reply finds its session."""
        first, second = self.make(), self.make()
        first.start()
        second.start()
        first_id, second_id = (item["id"] for item in self.writer.messages())
        self.assertNotEqual(first_id, second_id)
        self.assertTrue(first.owns_request(first_id))
        self.assertFalse(first.owns_request(second_id))
        self.assertFalse(second.owns_request(first_id))
        self.assertFalse(first.owns_request("worker-1"))
        self.assertFalse(first.owns_request(7))

    def test_turn_completes_without_closing_the_input(self):
        """The turn's answer is saved and the shared input stays open for the other chats."""
        session = self.make()
        session.start()
        turn_request = self.writer.messages()[0]["id"]
        session.receive({"id": turn_request, "result": {"turn": {"id": "turn-1"}}})
        session.receive({"method": "item/completed", "params": {"threadId": "live-thread", "turnId": "turn-1", "item": {
            "id": "message", "type": "agentMessage", "text": "The sensor reads 21."}}})
        session.receive({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {
            "id": "turn-1", "status": "completed"}}})
        self.assertEqual(self.finals, ["The sensor reads 21."])
        self.assertEqual(session.returncode, 0)
        self.assertTrue(session.finished.is_set())
        self.assertFalse(session.turn_running)
        self.assertFalse(self.writer.ended)
        self.assertEqual([item.get("method") for item in self.writer.messages()], ["turn/start"])

    def test_close_interrupts_the_turn_and_keeps_the_input(self):
        """A cancel stops this chat's turn only; the process input is not closed."""
        session = self.make()
        session.start()
        session.receive({"id": self.writer.messages()[0]["id"], "result": {"turn": {"id": "turn-1"}}})
        session.close()
        interrupt = self.writer.messages()[-1]
        self.assertEqual(interrupt["method"], "turn/interrupt")
        self.assertEqual(interrupt["params"], {"threadId": "live-thread", "turnId": "turn-1"})
        self.assertTrue(session.owns_request(interrupt["id"]))
        self.assertFalse(self.writer.ended)
        self.assertTrue(session.finished.is_set())
        # turn/completed has not arrived yet: the turn can still run in the process.
        self.assertTrue(session.turn_running)

    def test_close_before_the_turn_id_reports_a_turn_left_running(self):
        """Without a turn id nothing can interrupt the turn; turn_running tells the caller so."""
        session = self.make()
        session.start()
        session.close()
        self.assertEqual([item.get("method") for item in self.writer.messages()], ["turn/start"])
        self.assertTrue(session.turn_running)
        self.assertFalse(self.writer.ended)

    def test_the_turn_ends_when_turn_completed_arrives_after_close(self):
        """Case A, the normal cancel: the interrupt works, turn/completed follows, and the turn is no longer running."""
        session = self.make()
        session.start()
        session.receive({"id": self.writer.messages()[0]["id"], "result": {"turn": {"id": "turn-1"}}})
        session.close()
        session.receive({"method": "item/completed", "params": {"threadId": "live-thread", "turnId": "turn-1", "item": {
            "id": "message", "type": "agentMessage", "text": "Partial answer."}}})
        # A completion of another chat's thread, or of another turn, does not end this turn.
        session.receive({"method": "turn/completed", "params": {"threadId": "other-thread", "turn": {
            "id": "turn-1", "status": "interrupted"}}})
        session.receive({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {
            "id": "turn-0", "status": "interrupted"}}})
        self.assertTrue(session.turn_running)
        session.receive({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {
            "id": "turn-1", "status": "interrupted"}}})
        self.assertFalse(session.turn_running)
        self.assertEqual(self.finals, [])
        self.assertNotIn({"type": "turn.started"}, self.events)
        self.assertEqual([item.get("method") for item in self.writer.messages()], ["turn/start", "turn/interrupt"])
        self.assertFalse(self.writer.ended)

    def test_a_turn_id_that_arrives_after_close_gets_the_interrupt(self):
        """Case B: close came before the reply to turn/start, so the session sends turn/interrupt when the id arrives."""
        session = self.make()
        session.start()
        turn_request = self.writer.messages()[0]["id"]
        session.close()
        self.assertEqual([item.get("method") for item in self.writer.messages()], ["turn/start"])
        session.receive({"id": turn_request, "result": {"turn": {"id": "turn-1"}}})
        interrupt = self.writer.messages()[-1]
        self.assertEqual(interrupt["method"], "turn/interrupt")
        self.assertEqual(interrupt["params"], {"threadId": "live-thread", "turnId": "turn-1"})
        self.assertTrue(session.owns_request(interrupt["id"]))
        self.assertTrue(session.turn_running)
        # A second copy of the reply sends nothing more.
        session.receive({"id": turn_request, "result": {"turn": {"id": "turn-1"}}})
        self.assertEqual(len(self.writer.messages()), 2)
        session.receive({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {
            "id": "turn-1", "status": "interrupted"}}})
        self.assertFalse(session.turn_running)
        self.assertEqual(self.finals, [])
        self.assertFalse(self.writer.ended)

    def test_a_refused_turn_start_is_not_running(self):
        """Case C: Codex refuses turn/start, so no turn runs, whether the refusal comes before or after close."""
        session = self.make()
        session.start()
        with self.assertRaises(ValueError): session.receive({"id": self.writer.messages()[0]["id"], "error": {"message": "thread not loaded"}})
        session.fail("turn/start failed")
        self.assertFalse(session.turn_running)

        late = self.make()
        late.start()
        late.close()
        late.receive({"id": self.writer.messages()[-1]["id"], "error": {"message": "thread not loaded"}})
        self.assertFalse(late.turn_running)
        self.assertEqual(self.writer.messages()[-1]["method"], "turn/start")

    def test_a_closed_session_answers_no_request(self):
        """After close the session gives no decision: a request of Codex gets no reply and no card."""
        session = self.make()
        session.start()
        session.receive({"id": self.writer.messages()[0]["id"], "result": {"turn": {"id": "turn-1"}}})
        session.close()
        sent = len(self.writer.messages())
        session.receive({"id": 0, "method": COMMAND_APPROVAL, "params": {
            "threadId": "live-thread", "turnId": "turn-1", "itemId": "item", "startedAtMs": 1,
            "command": "ls /homeassistant", "cwd": "/homeassistant", "reason": "List files"}})
        self.assertEqual(len(self.writer.messages()), sent)
        self.assertEqual(self.records, [])

    def test_a_pending_approval_expires_at_close(self):
        """A permission request of the shared session cannot be answered after a cancel."""
        session = self.make()
        session.start()
        session.receive({"id": self.writer.messages()[0]["id"], "result": {"turn": {"id": "turn-1"}}})
        session.receive({"id": 0, "method": COMMAND_APPROVAL, "params": {
            "threadId": "live-thread", "turnId": "turn-1", "itemId": "item", "startedAtMs": 1,
            "command": "ls /homeassistant", "cwd": "/homeassistant", "reason": "List files"}})
        approval_id = self.records[-1]["approval_id"]
        session.close()
        self.assertEqual(self.records[-1]["status"], "expired")
        with self.assertRaises(LookupError): session.decide(approval_id, "allow")
        self.assertFalse(any("result" in item for item in self.writer.messages()))

    def test_the_owned_session_keeps_its_ids_and_closes_its_input(self):
        """The start path of today is unchanged: worker-N ids, worker-stop, and the input closes."""
        writer = Transport()
        writer.ended = False
        session = AppServerSession(
            writer, lock=threading.RLock(), thread_params={}, turn_params={"input": []}, is_active=lambda: True,
            on_event=lambda event: None, on_approvals=lambda records: None, on_final=lambda text: None, redact=lambda text: text)
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}}})
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})
        self.assertTrue(session.owns_request("worker-3"))
        session.close()
        messages = writer.messages()
        self.assertEqual([item.get("method") for item in messages],
                         ["initialize", "initialized", "thread/start", "turn/start", "turn/interrupt"])
        self.assertEqual(messages[-1]["id"], "worker-stop")
        self.assertTrue(writer.ended)

    def test_a_closed_owned_session_ignores_every_message(self):
        """On its own process a closed session reads nothing: a late turn id gets no interrupt, the state stays."""
        writer = Transport()
        writer.ended = False
        session = AppServerSession(
            writer, lock=threading.RLock(), thread_params={}, turn_params={"input": []}, is_active=lambda: True,
            on_event=lambda event: None, on_approvals=lambda records: None, on_final=lambda text: None, redact=lambda text: text)
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}}})
        session.close()
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})
        session.receive({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn", "status": "interrupted"}}})
        self.assertEqual(session.turn_id, "")
        self.assertTrue(session.turn_running)
        self.assertEqual([item.get("method") for item in writer.messages()],
                         ["initialize", "initialized", "thread/start", "turn/start"])


class SteerTests(unittest.TestCase):
    """The added text of a running turn: one reply per steer, refusals that leave the run usable, no reader block."""

    def shared(self, writer):
        """One session on the shared connection, as the host builds it for a loaded thread."""
        session = AppServerSession(
            writer, lock=threading.RLock(), thread_params={"threadId": "live-thread"}, turn_params={"input": []}, owns_connection=False,
            on_event=lambda event: None, on_approvals=lambda records: None, on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text)
        session.start()
        return session

    def start_turn(self):
        """A shared session whose turn runs; its steer replies the test delivers by hand."""
        self.writer = Transport()
        self.events, self.finals, self.records = [], [], []
        self.session = AppServerSession(
            self.writer, lock=threading.RLock(), owns_connection=False, is_active=lambda: True, redact=lambda text: text,
            thread_params={"threadId": "live-thread", "sandbox": "read-only", "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params={"input": [{"type": "text", "text": "Check a sensor"}], "approvalPolicy": "on-request", "model": "test-model"},
            on_event=self.events.append, on_approvals=lambda records: setattr(self, "records", records), on_final=self.finals.append)
        self.session.start()
        self.session.receive({"id": self.writer.messages()[0]["id"], "result": {"turn": {"id": "turn-1"}}})

    def setUp(self):
        self.start_turn()

    def steers(self):  # The turn/steer requests written so far.
        return [item for item in self.writer.messages() if item.get("method") == "turn/steer"]

    def waiting(self, count, session=None, text="One more thing"):
        """Start one steer in a thread; wait until `count` steers are written; return the thread and its answers."""
        session = session or self.session
        answers = []
        thread = threading.Thread(target=lambda: answers.append(session.steer(text)), daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while len(self.steers()) < count and time.monotonic() < deadline: time.sleep(0.01)
        self.assertEqual(len(self.steers()), count, "the steer was not written")
        return thread, answers

    def deliver(self, message, session=None):
        """Give one message to the session as the shared reader does; a raise or a hang here blocks that reader."""
        done, failures = threading.Event(), []

        def read():  # The host's reader fails that one session on an error; a steer never raises one.
            try: (session or self.session).receive(message)
            except Exception as exc: failures.append(exc)
            done.set()

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        self.assertTrue(done.wait(5), "a steer message blocked the shared reader")
        self.assertFalse(failures, failures)

    def finish(self):
        """Deliver the turn's answer and its completion, as the process would."""
        self.session.receive({"method": "item/completed", "params": {"threadId": "live-thread", "turnId": "turn-1", "item": {"id": "message", "type": "agentMessage", "text": "Done"}}})
        self.session.receive({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {"id": "turn-1", "status": "completed"}}})

    def test_each_steer_keeps_its_own_reply_and_only_the_sender_reads_it(self):
        """The steer binds the running thread, turn, model and permissions; each reply settles only the wait that sent it."""
        first, answers_a = self.waiting(1, text="First more")
        other = self.shared(self.writer)
        other.receive({"id": self.writer.messages()[-1]["id"], "result": {"turn": {"id": "turn-9"}}})
        second, answers_b = self.waiting(2, session=other, text="Second more")
        mine, theirs = self.steers()
        self.assertEqual(mine["params"], {"threadId": "live-thread", "expectedTurnId": "turn-1", "input": [{"type": "text", "text": "First more"}],
                                          "approvalPolicy": "on-request", "approvalsReviewer": "user", "model": "test-model"})
        self.assertNotEqual(mine["id"], theirs["id"])
        self.assertTrue(first.is_alive() and second.is_alive(), "a steer did not wait for its reply")
        # A reply to the other session's steer is not this session's to read, and an unknown id is dropped.
        self.deliver({"id": theirs["id"], "result": {"turn": {"id": "turn-9"}}})
        self.deliver({"id": "worker-404", "result": {"turn": {"id": "turn-1"}}})
        self.assertTrue(second.is_alive(), "another session's reply settled this wait")
        self.deliver({"id": theirs["id"], "result": {"turn": {"id": "turn-9"}}}, other)  # The host routes it to its sender.
        second.join(5)
        self.assertEqual(answers_b, [{"turn": {"id": "turn-9"}}])
        self.deliver({"id": mine["id"], "result": {"turn": {"id": "turn-1"}}})
        first.join(5)
        self.assertFalse(first.is_alive(), "the steer wait never ended")
        self.assertEqual(answers_a, [{"turn": {"id": "turn-1"}}])
        self.assertEqual((self.session.error, self.session.turn_running), ("", True))

    def test_a_refusal_or_an_answer_for_another_turn_leaves_the_run_usable(self):
        """Codex's refusal of a stale turn id, and an answer naming another turn, are answers: the turn goes on."""
        cases = (("refused", {"error": {"code": -32600, "message": "no such turn"}}, "no such turn"),
                 ("stale id", {"result": {"turn": {"id": "turn-0"}}}, "another turn"))
        for name, reply, word in cases:
            with self.subTest(case=name):
                self.start_turn()
                thread, answers = self.waiting(1)
                self.deliver({"id": self.steers()[0]["id"], **reply})
                thread.join(5)
                self.assertFalse(thread.is_alive(), "the steer still waits after its reply")
                self.assertIn(word, answers[0]["error"]["message"])
                self.assertEqual(self.session.error, "", "a steer refusal failed the exchange")
                self.assertTrue(self.session.turn_running)
                self.finish()  # The original run stays usable: the answer arrives and the turn completes.
                self.assertEqual((self.finals, self.session.returncode), (["Done"], 0))
                # The ended turn takes no more text: the next steer is a fresh choice, never a silent resend.
                with self.assertRaises(LookupError): self.session.steer("again")

    def test_no_running_turn_takes_no_added_text(self):
        """Before the turn id arrives, and after Codex refused the turn, the steer is refused before it is written."""
        writer = Transport()
        session = self.shared(writer)
        with self.assertRaises(ValueError): session.steer("early")  # The reply to turn/start has not named the turn yet.
        with self.assertRaises(ValueError):
            session.receive({"id": writer.messages()[-1]["id"], "error": {"message": "thread not loaded"}})
        self.assertFalse(session.turn_running)
        with self.assertRaises(ValueError): session.steer("late")  # Codex refused the turn, so nothing is sent silently.
        self.assertEqual([item.get("method") for item in writer.messages()], ["turn/start"])

    def test_an_empty_text_or_a_lost_write_never_reaches_the_turn(self):
        """The guard refuses an empty text before the write; a write that fails is a refusal, and the turn goes on."""
        for text in ("", "   ", "\t\n"):
            with self.subTest(text=repr(text)):
                with self.assertRaises(ValueError): self.session.steer(text)
        with patch.object(self.session, "_write", side_effect=OSError("stdin closed")):
            lost = self.session.steer("One more thing")
        self.assertEqual(lost, {"error": {"code": -32000, "message": "stdin closed"}})
        self.assertEqual(self.steers(), [], "no text may reach the turn")
        self.assertEqual((self.session.error, self.session.turn_running), ("", True))

    def test_a_late_reply_a_stop_and_a_lost_connection_never_block_the_shared_reader(self):
        """Each of the three ends the steer's wait with a refusal, and the reader carries the next message on."""
        with patch("approvals.STEER_TIMEOUT", 0.2):
            for case in ("late reply", "stop during the wait", "lost connection"):
                with self.subTest(case=case):
                    self.start_turn()
                    thread, answers = self.waiting(1)
                    if case == "stop during the wait":
                        self.session.close()
                    elif case == "lost connection":
                        self.session.fail("the connection was lost")
                    thread.join(5)
                    self.assertFalse(thread.is_alive(), "the steer wait never ended")
                    self.assertIn("error", answers[0])
                    if case == "late reply":
                        self.assertIn("No answer", answers[0]["error"]["message"])
                        self.deliver({"id": self.steers()[0]["id"], "result": {"turn": {"id": "turn-1"}}})  # Dropped.
                        self.assertEqual((self.session.error, self.session.turn_running), ("", True))  # The drop changed nothing.
                        self.finish()
                        self.assertEqual(self.finals, ["Done"])
                    else:
                        self.assertIn("stopped before", answers[0]["error"]["message"])
                        self.assertTrue(self.session.finished.is_set())
                        # The reader still carries the process's lines after the run is gone.
                        self.deliver({"method": "turn/completed", "params": {"threadId": "live-thread", "turn": {"id": "turn-1", "status": "interrupted"}}})

