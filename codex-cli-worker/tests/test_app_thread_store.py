"""What a page exchange stores in the Codex thread: the fixed rules as developer instructions, the user's words
as the message, this message's details through exchange_info, and the answer as plain text, with the page's
status, question and choices from the ask_owner and report_failure tool calls.

The app-server messages here are written by hand from the Codex 0.166.0 protocol types (thread/start and
thread/resume take developerInstructions; turn/start takes input; an mcpToolCall item carries server, tool, status
and arguments). They are not recordings of a real app server.

The tests that run a whole exchange through run_task, and the turns that send a Home Assistant notification, are
in test_app_thread_store_more.py, which builds the stand-in app server it uses itself; the helpers that file
takes from here (ASK and FAIL) stay, so that no test runs twice.
"""
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_server import server
import start_files
import tool_threads
from ha_data import DataError
import test_approvals as approvals
import test_attachments as attachments
import test_ha_data as data
import ha_data_mcp

OWNER_TEXT = "Turn the porch light on at sunset"


class ProtocolTests(unittest.TestCase):
    """The requests the worker sends to the app server for one page exchange."""

    def setUp(self):
        """A running task and a fake app-server transport that keeps what the worker writes."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.dict(server.state.tasks, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("running_processes", {}),):
            patcher = patch.object(server.state, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(server, "write_task_log")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.writer = approvals.Transport()
        self.proc = type("Process", (), {"stdin": self.writer, "poll": lambda _: None})()
        server.state.tasks["task"] = {"task_id": "task", "status": "running", "current_turn_id": "worker-turn",
                                "turns": [{"turn_id": "worker-turn", "status": "running"}]}
        server.state.running_processes["task"] = self.proc

    def requests(self, session_id):
        """Run initialize and the thread request, and return the thread and turn requests the worker sent."""
        session = server.create_approval_session("task", self.proc, OWNER_TEXT, Path(self.temp.name) / "final",
                                                 session_id, {}, server.state.default_options)
        session.start()
        initialize = self.writer.messages()[-1]
        session.receive({"id": initialize["id"], "result": {}})
        thread = self.writer.messages()[-1]
        session.receive({"id": thread["id"], "result": {
            "thread": {"id": session_id or "new-thread"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
        turn = self.writer.messages()[-1]
        return thread, turn

    def test_a_new_thread_gets_the_rules_as_developer_instructions_and_the_owner_text_as_its_message(self):
        """thread/start carries the fixed rules; turn/start input holds only the user's words, so they become the title."""
        thread, turn = self.requests(None)
        self.assertEqual(thread["method"], "thread/start")
        self.assertEqual(thread["params"]["developerInstructions"], server.PAGE_INSTRUCTIONS)
        self.assertEqual(turn["method"], "turn/start")
        self.assertEqual(turn["params"]["input"], [{"type": "text", "text": OWNER_TEXT}])

    def test_a_resumed_thread_gets_the_same_rules(self):
        """thread/resume carries them too: Codex keeps the first value, and uses this one after a compaction."""
        thread, turn = self.requests("thread")
        self.assertEqual(thread["method"], "thread/resume")
        self.assertEqual(thread["params"]["threadId"], "thread")
        self.assertIs(thread["params"]["excludeTurns"], True, "the answer leaves out the turns of a long chat")
        self.assertEqual(thread["params"]["developerInstructions"], server.PAGE_INSTRUCTIONS)
        # A chat from before 0.6 resumes in Codex's working folder and is told what its old /config/ paths mean.
        self.assertEqual(thread["params"]["cwd"], server.codex_workdir())
        self.assertIn(server.old_config_note(), thread["params"]["developerInstructions"])
        self.assertEqual(turn["params"]["input"], [{"type": "text", "text": OWNER_TEXT}])


class FixedTextTests(unittest.TestCase):
    """The fixed rules hold nothing that changes from one message to the next."""

    def test_the_rules_map_an_old_config_path_and_keep_home_assistants_own_yaml(self):
        """Since 0.6 the folder is /homeassistant; /config/ in Home Assistant's own YAML stays."""
        text = server.PAGE_INSTRUCTIONS
        self.assertIn("Home Assistant configuration: /homeassistant\n", text)
        self.assertIn("Home Assistant's configuration folder is /homeassistant. /config does not exist here; a path "
                      "in this chat or in the owner's text that starts with /config/ means the same file under "
                      "/homeassistant/. Inside Home Assistant's own YAML, /config/ is Home Assistant's own path and "
                      "stays as it is.", text)
        self.assertNotIn("@@", text)

    def test_the_rules_name_no_per_message_detail(self):
        """No task id, backup folder, attachment, token note, documentation date, GitHub note or user message."""
        text = server.PAGE_INSTRUCTIONS
        for changing in ("Task id", "codex_tasks", "copy it to", "The user attached", "$HA_URL/api", "stored locally",
                         "github_git", "Current user message"):
            self.assertNotIn(changing, text)
        self.assertIn("call the home_assistant_data exchange_info tool once", text)
        self.assertIn("If exchange_info is not available, make no backup copy, and say in your answer that this "
                      "change has no backup.", text)

    def test_a_plain_message_needs_no_tool_call(self):
        """A greeting or a one-number reply is answered directly: no forced exchange_info call, no file check.

        Codex loads the owner's AGENTS.md through the CODEX_HOME link when a chat starts, so the rules never send
        the model to the shell to look for it.
        """
        text = server.PAGE_INSTRUCTIONS
        self.assertNotIn("At the start of each message", text)
        self.assertNotIn("check for the file yourself", text)
        self.assertIn("needs no tool call and no command: answer it directly", text)
        self.assertIn("Codex has already loaded that file into this chat when the chat started, so never run a "
                      "command to look for it or to read it.", text)

    def test_any_command_file_change_or_tool_call_still_gets_this_message_details_first(self):
        """A session that acts (a Home Assistant call, a file edit, a command) still calls exchange_info once first.

        Only the two status tools are exempt; later messages in the same session reuse that answer unless changing
        configuration files, referencing an attachment, or notified of changed session details.
        """
        text = server.PAGE_INSTRUCTIONS
        self.assertIn("before your first command, file change or tool call in a session (ask_owner and "
                      "report_failure excepted), and when a message can refer to a file", text)
        self.assertIn("call the home_assistant_data exchange_info tool once.", text)
        self.assertIn("Reuse that answer on later messages in the same session;", text)
        self.assertIn("Follow its backups text before you change, move, or delete a file under /homeassistant.", text)

    def test_a_message_about_a_document_calls_exchange_info_without_the_word_attached(self):
        """Only exchange_info names an attached document (images go in the turn input), so "Summarize this" with a
        document must call it: the rule follows what the message can refer to, not the word "attached"."""
        text = server.PAGE_INSTRUCTIONS
        self.assertNotIn("when the user says they attached or uploaded a file", text)
        self.assertIn("when a message can refer to a file, a document or something that you cannot see in this "
                      "chat (only exchange_info names the documents the user attached), call the home_assistant_data "
                      "exchange_info tool once.", text)

    def test_the_exchange_info_tool_description_agrees_with_the_page_rules(self):
        """Codex reads the tool description with the page rules on every message, so both give the same order."""
        tool = next(tool for tool in ha_data_mcp.TOOLS if tool["name"] == "exchange_info")
        description = tool["description"]
        self.assertNotIn("at the start of each message", description.lower())
        self.assertIn("Call it once in a message before your first command, file change or other tool call", description)
        self.assertIn("when the message can refer to a file, a document or something you cannot see in this chat",
                      description)
        self.assertIn("A message you can answer from what you know and from the chat needs no call.", description)

    def test_the_tool_needs_no_approval(self):
        """exchange_info is approved in the worker's launch arguments, and only reads."""
        args = server.data_mcp_args()
        self.assertIn('mcp_servers.home_assistant_data.tools.exchange_info.approval_mode="approve"', args)
        tool = next(tool for tool in ha_data_mcp.TOOLS if tool["name"] == "exchange_info")
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertEqual(tool["inputSchema"]["properties"], {})


class ExchangeRecordTests(unittest.TestCase):
    """run_task records which threads have the rules and what exchange_info returns for each message."""

    setUp = attachments.AttachmentTests.setUp
    create = attachments.AttachmentTests.create
    run_codex = attachments.AttachmentTests.run_codex

    def test_a_page_thread_has_the_rules_and_its_messages_are_the_owner_text(self):
        """The first exchange records the rules it was told; a follow-up gets no pointer and exchange_info holds no rules."""
        task_id = self.create(OWNER_TEXT)
        info, message = self.run_and_record_plain(task_id)
        self.assertEqual(message, "Draw a sheep")
        self.assertEqual(server.state.tasks[task_id]["told_rules"], server.rules_stamp(server.build_page_instructions()))
        self.assertTrue(server.state.tasks[task_id]["page_instructions"])  # still written, for 0.5 after a rollback
        self.assertNotIn("rules", info)
        self.assertEqual(info["task_id"], task_id)
        info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="And now the porch")
        self.assertEqual(message, "And now the porch")
        self.assertNotIn("rules", info)

    def test_a_thread_the_page_did_not_start_gets_a_pointer_and_the_rules_through_exchange_info(self):
        """A thread from the ChatGPT app or from 0.3.2 or earlier has no record.

        The message points to exchange_info, which has the rules.
        """
        task_id = self.create(OWNER_TEXT)
        server.update_task(task_id, session_id=attachments.SESSION_ID)
        self.assertNotIn("told_rules", server.state.tasks[task_id])
        info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Check the porch light")
        # Its permissions are told once too: what the app set for the thread is not known here.
        changed = server.PERMISSIONS_CHANGED.format(note=info["permissions"])
        self.assertEqual(message, server.RULES_POINTER + "\n\n" + changed + "\n\nCheck the porch light")
        self.assertEqual(info["rules"], server.build_page_instructions())
        # Told once: the next message has no pointer and exchange_info no rules.
        info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="And the gate")
        self.assertEqual(message, "And the gate")
        self.assertNotIn("rules", info)

    def test_a_chat_from_before_an_update_gets_the_new_rules_once(self):
        """A chat whose thread was told older rules (0.5 kept only a page_instructions flag) is pointed to the new ones.

        Codex keeps a thread's first developer instructions until a compaction, so the resume alone does not reach it.
        """
        for record in ({"page_instructions": True}, {"told_rules": server.rules_stamp("rules of an older version")}):
            with self.subTest(record=record):
                task_id = self.create(OWNER_TEXT)
                server.update_task(task_id, session_id=attachments.SESSION_ID, **record)
                info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Fix it")
                self.assertTrue(message.startswith(server.RULES_POINTER + "\n\n"))
                self.assertEqual(info["rules"], server.build_page_instructions())
                self.assertIn(server.builtin_instructions(), info["rules"])
                info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Again")
                self.assertEqual(message, "Again")
                self.assertNotIn("rules", info)

    def test_a_chat_switched_to_full_access_is_told_once_on_its_next_message(self):
        """A chat that started in Read only and is switched to Full access is told so on the next message only."""
        task_id = self.create(OWNER_TEXT)
        server.update_task(task_id, permission_mode="read-only")
        info, message = self.run_and_record_plain(task_id)
        self.assertEqual(message, "Draw a sheep")
        self.assertIn("sandbox read-only", info["permissions"])
        server.update_task(task_id, permission_mode="full-access")
        with patch.object(server.full_access, "is_on", return_value=True):
            info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Fix the porch")
            full = server.permissions_note(server.protected_policy.mode_settings("full-access"))
            self.assertEqual(message, server.PERMISSIONS_CHANGED.format(note=full) + "\n\nFix the porch")
            self.assertEqual(info["permissions"], full)
            self.assertIn("sandbox danger-full-access", full)
            _, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="And the gate")
        self.assertEqual(message, "And the gate")

    def test_full_access_with_the_switch_off_tells_codex_the_mode_it_really_runs_in(self):
        """The owner's switch off makes a Full access chat run in Default; Codex is told Default, not Full access."""
        task_id = self.create(OWNER_TEXT)
        server.update_task(task_id, permission_mode="read-only")
        self.run_and_record_plain(task_id)
        server.update_task(task_id, permission_mode="full-access")
        with patch.object(server.full_access, "is_on", return_value=False):
            info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Fix it")
        self.assertIn("sandbox workspace-write, approval policy on-request", info["permissions"])
        self.assertTrue(message.startswith(server.PERMISSIONS_CHANGED.format(note=info["permissions"])))

    def test_a_resumed_thread_with_no_record_is_told_its_permissions_once(self):
        """A thread from the ChatGPT app or an earlier version has no record of what it was told."""
        task_id = self.create(OWNER_TEXT)
        server.update_task(task_id, session_id=attachments.SESSION_ID,
                           told_rules=server.rules_stamp(server.build_page_instructions()))
        info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Check the porch")
        self.assertEqual(message, server.PERMISSIONS_CHANGED.format(note=info["permissions"]) + "\n\nCheck the porch")
        _, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="And the gate")
        self.assertEqual(message, "And the gate")

    def test_a_message_whose_turn_never_started_is_told_again_on_the_next_one(self):
        """A failed start (here the process cannot start) means Codex never read the line, so the next message has it."""
        task_id = self.create(OWNER_TEXT)
        server.update_task(task_id, permission_mode="read-only")
        self.run_and_record_plain(task_id)
        server.update_task(task_id, permission_mode="full-access")
        with patch.object(server.full_access, "is_on", return_value=True):
            with patch.object(server.subprocess, "Popen", side_effect=OSError("no such file")):
                server.run_task(task_id, "Draw a sheep", attachments.SESSION_ID, "Fix the porch")
            server.state.active_task_runners.discard(task_id)
            self.assertEqual(server.state.tasks[task_id]["status"], "failed")
            info, message = self.run_and_record_plain(task_id, session_id=attachments.SESSION_ID, reply="Fix it now")
        self.assertEqual(message, server.PERMISSIONS_CHANGED.format(note=info["permissions"]) + "\n\nFix it now")
        self.assertIn("sandbox danger-full-access", info["permissions"])

    def test_with_a_read_only_sandbox_default_and_auto_review_give_different_notes(self):
        """The app's sandbox option at read-only: a change between Default and Auto-review still changes the note."""
        task_id = self.create(OWNER_TEXT)
        options = {"codex_sandbox": "read-only"}
        server.update_task(task_id, permission_mode="default")
        default = server.permissions_note(server.task_mode_settings(task_id, options))
        server.update_task(task_id, permission_mode="auto-review")
        auto = server.permissions_note(server.task_mode_settings(task_id, options))
        self.assertIn("sandbox read-only", default)
        self.assertIn("sandbox read-only", auto)
        self.assertIn("the person's approval", default)
        self.assertIn("the automatic reviewer's approval", auto)

    def test_the_rules_are_the_threads_developer_instructions(self):
        """Every thread this page starts gets the fixed rules through the app-server thread settings."""
        task_id = self.create(OWNER_TEXT)
        session = server.create_approval_session(
            task_id, attachments.StubAppServer(attachments.SESSION_ID), "Prompt", Path("final"), None, {},
            {"codex_sandbox": "workspace-write"})
        self.assertEqual(session.thread_params["developerInstructions"], server.build_page_instructions())

    def test_codex_starts_in_its_working_folder_and_keeps_config_writable(self):
        """The thread starts in its working folder; /homeassistant, /share and /media are the writable roots."""
        task_id = self.create(OWNER_TEXT)
        workdir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "codex"
        workdir.mkdir()
        with patch.object(server.paths, "codex_workdir", workdir):
            session = server.create_approval_session(
                task_id, attachments.StubAppServer(attachments.SESSION_ID), "Prompt", Path("final"), None, {},
                {"codex_sandbox": "workspace-write"})
        self.assertEqual(session.thread_params["cwd"], str(workdir))
        self.assertEqual(session.turn_params["sandboxPolicy"]["writableRoots"][:4], ["/homeassistant", "/share", "/media", "/media/.agents"])

    def run_and_record_plain(self, task_id, session_id=None, reply=None):
        """Run one exchange through run_codex's fake process and return exchange_info's details and the message."""
        recorded = []
        keep = server.ha_data.set_exchange_info
        with patch.object(server.ha_data, "set_exchange_info", side_effect=lambda *a: (recorded.append(a), keep(*a))):
            self.run_codex(task_id, session_id=session_id, reply=reply)
        self.assertEqual([item[0] for item in recorded], [task_id])
        name = "prompt-resume.txt" if reply else "prompt.txt"
        return recorded[0][1], (server.get_run_dir(task_id) / name).read_text(encoding="utf-8")


class ExchangeInfoToolTests(unittest.TestCase):
    """The worker side of exchange_info: the running exchange only, and no arguments."""

    def setUp(self):
        """Begin an isolated exchange with its own data capability and recorded details."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.engine = data.data_engine(Path(temporary.name) / "exports")
        self.addCleanup(self.engine.end, "chat")
        tool_threads.CHATS.bind("chat", data.THREAD)
        self.addCleanup(tool_threads.CHATS.release, "chat")
        self.capability = self.engine.begin("chat")
        self.engine.set_exchange_info("chat", {"task_id": "chat", "backups": "Copy files to /homeassistant/backup-a."})

    def call(self, **fields):
        """Send one exchange_info request as the MCP bridge does."""
        return self.engine.dispatch({"operation": "exchange_info", "thread_id": data.THREAD, **fields})

    def test_the_running_exchange_reads_its_own_details(self):
        """The reply holds the recorded details and reads no Home Assistant data."""
        result = self.call()
        self.assertEqual(result, {"status": "observed", "operation": "exchange_info", "task_id": "chat",
                                  "backups": "Copy files to /homeassistant/backup-a."})
        self.engine.ha_token.assert_not_called()

    def test_arguments_and_a_wrong_thread_or_ended_exchange_are_refused(self):
        """Arguments are refused; a wrong thread and an ended or released exchange get nothing."""
        with self.assertRaises(DataError):
            self.call(path="/homeassistant")
        for thread in ("not-a-thread", "", None, "99999999-2222-4333-8444-555555555555"):
            with self.assertRaises(DataError):
                self.engine.dispatch({"operation": "exchange_info", "thread_id": thread})
        with self.assertRaises(DataError):
            self.engine.dispatch({"operation": "exchange_info", "capability": self.capability})
        self.capability = self.engine.begin("chat")
        self.assertEqual(self.call(), {"status": "unavailable", "message": "No details are recorded for this exchange"})
        self.engine.end("chat")
        with self.assertRaises(DataError):
            self.call()
        self.capability = self.engine.begin("chat")
        tool_threads.CHATS.release("chat")
        with self.assertRaises(DataError):
            self.call()

    def test_the_bridge_accepts_a_reply_with_the_rules_and_refuses_one_over_the_limit(self):
        """The rules can pass 8 KiB, so exchange_info takes a reply of that size; a reply over its limit is refused."""
        long_rules = "x" * (8 * 1024 + 100)
        replies = [json.dumps({"status": "observed", "rules": rules}) + "\n"
                   for rules in (long_rules, "x" * ha_data_mcp.MAX_INFO_RESPONSE_BYTES)]
        self.assertGreater(len(server.PAGE_INSTRUCTIONS), 4 * 1024)
        self.assertLess(len(json.dumps({"rules": server.PAGE_INSTRUCTIONS}).encode()) + 4096,
                        ha_data_mcp.MAX_INFO_RESPONSE_BYTES)
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # Match the Home Assistant pytest harness: permit this Unix socket only, with every IP connection
            # still blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "data.sock")
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(path)
            listener.listen(2)
            self.addCleanup(listener.close)

            def answer_twice():
                """Answer two connections, each with its own long line."""
                for reply in replies:
                    connection, _ = listener.accept()
                    with connection:
                        connection.makefile("rb").readline()
                        connection.sendall(reply.encode())

            answering = threading.Thread(target=answer_twice, daemon=True)
            answering.start()
            with patch.dict("os.environ", {"HA_DATA_SOCKET": path}):
                self.assertEqual(ha_data_mcp.fetch("exchange_info", {}, data.THREAD)["rules"], long_rules)
                with self.assertRaises(ValueError):
                    ha_data_mcp.fetch("exchange_info", {}, data.THREAD)
            answering.join(timeout=5)
            self.assertFalse(answering.is_alive())


def tool_call(tool, arguments, *, status="completed", server_name="home_assistant_data"):
    """An item of a finished MCP tool call, as the worker's event handler receives it (written by hand)."""
    return {"id": f"call-{tool}", "type": "mcp_tool_call", "server": server_name, "tool": tool,
            "status": status, "arguments": arguments}


ASK = tool_call("ask_owner", {"question": "Remove the duplicate automation?", "choices": ["Go ahead", "Keep both"]})
FAIL = tool_call("report_failure", {"reason": "The entity light.porch does not exist."})


class StatusToolBridgeTests(unittest.TestCase):
    """ask_owner and report_failure in the MCP bridge: answered there, approved, and held to the page's limits."""

    def call(self, name, arguments):
        """Call a tool through the bridge's JSON-RPC handler, with the worker's socket out of reach."""
        with patch.object(ha_data_mcp.socket, "socket", side_effect=AssertionError("the socket must not be used")):
            return ha_data_mcp.respond({"method": "tools/call", "params": {"name": name, "arguments": arguments}})

    def test_a_good_call_is_answered_by_the_bridge_and_tells_codex_to_write_the_question_as_its_answer(self):
        """F3.2: the result tells Codex to end the turn and put the question, or the reason, in its answer."""
        result = self.call("ask_owner", ASK["arguments"])
        self.assertFalse(result["isError"])
        self.assertIn("write the question, with its choices, as your answer", result["content"][0]["text"])
        result = self.call("report_failure", FAIL["arguments"])
        self.assertFalse(result["isError"])
        self.assertIn("explain the reason in your answer", result["content"][0]["text"])

    def test_a_call_over_the_limits_is_refused_with_the_reason(self):
        """F3.4: Codex learns which limit it broke, and can call again."""
        cases = [
            ("ask_owner", {}),
            ("ask_owner", {"question": "  "}),
            ("ask_owner", {"question": "x" * (ha_data_mcp.QUESTION_MAX_LENGTH + 1)}),
            ("ask_owner", {"question": "Which?", "choices": ["a", "b", "c", "d"]}),
            ("ask_owner", {"question": "Which?", "choices": ["x" * (ha_data_mcp.CHOICE_MAX_LENGTH + 1)]}),
            ("ask_owner", {"question": "Which?", "choices": "Go ahead"}),
            ("ask_owner", {"question": "Which?", "status": "completed"}),
            ("report_failure", {"reason": 3}),
            ("report_failure", []),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                result = self.call(name, arguments)
                self.assertTrue(result["isError"])
                self.assertTrue(result["content"][0]["text"].startswith("Not recorded:"))

    def test_the_status_tools_need_no_approval(self):
        """F3.1: without an approval mode, each question would first ask the owner for permission to ask."""
        settings = server.data_mcp_args()
        for tool in ("ask_owner", "report_failure"):
            self.assertIn(f'mcp_servers.home_assistant_data.tools.{tool}.approval_mode="approve"', settings)
        for tool in ha_data_mcp.STATUS_TOOLS:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertEqual((server.CHOICES_MAX, server.CHOICE_MAX_LENGTH),
                         (ha_data_mcp.CHOICES_MAX, ha_data_mcp.CHOICE_MAX_LENGTH))

    def test_the_rules_ask_for_plain_text_and_the_tools(self):
        """The fixed rules name both tools and plain-text answers, and no longer describe the JSON object."""
        rules = server.PAGE_INSTRUCTIONS
        self.assertIn("call the home_assistant_data ask_owner tool", rules)
        self.assertIn("write the same question as your answer", rules)
        self.assertIn("call the home_assistant_data report_failure tool", rules)
        self.assertIn("Never answer with a JSON object", rules)
        self.assertNotIn('status "needs_input"', rules)


class StatusCallTests(unittest.TestCase):
    """Which tool calls the worker uses, and in which order."""

    def test_only_a_finished_good_call_to_the_worker_tools_counts(self):
        """A call in progress or failed, to another server, or over the limits is not used."""
        self.assertEqual(server.status_call(ASK), {"tool": "ask_owner", "question": "Remove the duplicate automation?",
                                                   "choices": ["Go ahead", "Keep both"]})
        self.assertEqual(server.status_call(FAIL), {"tool": "report_failure",
                                                    "reason": "The entity light.porch does not exist."})
        ignored = [
            {**ASK, "status": "in_progress"},
            {**ASK, "status": "failed"},
            {**ASK, "server": "home_assistant"},
            {**ASK, "type": "command_execution"},
            {**ASK, "tool": "exchange_info"},
            {**ASK, "arguments": {"question": "Which?", "choices": ["a", "b", "c", "d"]}},
            {**ASK, "arguments": {"question": "x" * (ha_data_mcp.QUESTION_MAX_LENGTH + 1)}},
            {**ASK, "arguments": "Which?"},
            {**FAIL, "arguments": {"reason": ""}},
            None,
        ]
        for item in ignored:
            with self.subTest(item=item):
                self.assertIsNone(server.status_call(item))

    def test_order_of_precedence(self):
        """The worker's failure, then report_failure, then ask_owner, then completed; of one tool the last counts."""
        answer = {"status": "completed", "summary": "Plain answer text.", "details": ""}
        ask = server.status_call(ASK)
        other_ask = {**ask, "question": "Which one?", "choices": []}
        failure = server.status_call(FAIL)
        worker_failure = {"status": "failed", "summary": "Codex stopped before it answered.",
                          "details": "The last lines of the log."}

        self.assertEqual(server.apply_status_calls(worker_failure, [failure, ask]), (worker_failure, ""))
        final, reason = server.apply_status_calls(answer, [ask, failure, other_ask])
        self.assertEqual((final["status"], reason), ("failed", "The entity light.porch does not exist."))
        self.assertEqual((final["question"], final["choices"]), ("", []))
        final, reason = server.apply_status_calls(answer, [ask, other_ask])
        self.assertEqual((final["status"], final["question"], final["choices"], reason),
                         ("needs_input", "Which one?", [], ""))
        self.assertEqual(final["summary"], "Plain answer text.")
        self.assertEqual(server.apply_status_calls(answer, []), (answer, ""))

    def test_a_plain_answer_is_the_summary_and_an_old_json_answer_still_reads(self):
        """Plain text, also with a JSON example in it, is the answer.

        A JSON answer on a thread of 0.3.2 or earlier keeps its fields, also inside one code fence. On any other
        thread the same text is the answer.
        """
        with tempfile.TemporaryDirectory() as folder:
            final_file = Path(folder) / "final.json"
            plain = 'Done. The service call was:\n\n```json\n{"entity_id": "light.porch", "status": "on"}\n```'
            final_file.write_text(plain)
            self.assertEqual(server.parse_final(final_file, 0), {"status": "completed", "summary": plain, "details": ""})
            old = {"status": "needs_input", "summary": "Two automations match.", "question": "Remove one?",
                   "details": "", "choices": ["Yes", "No"]}
            for text in (json.dumps(old), "```json\n" + json.dumps(old) + "\n```"):
                with self.subTest(text=text):
                    final_file.write_text(text)
                    self.assertEqual(server.parse_final(final_file, 0, old_style=True), old)
                    self.assertEqual(server.parse_final(final_file, 0),
                                     {"status": "completed", "summary": text, "details": ""})

    def test_a_non_zero_exit_code_fails_a_written_answer(self):
        """A timeout or a broken exchange passes a non-zero code; the answer is then failed and keeps its text."""
        with tempfile.TemporaryDirectory() as folder:
            final_file = Path(folder) / "final.json"
            final_file.write_text("Partly done.")
            self.assertEqual(server.parse_final(final_file, 1),
                             {"status": "failed", "summary": "Partly done.", "details": ""})

    def test_a_missing_answer_file_is_told_in_plain_words(self):
        """The summary is one short plain sentence; details holds the end of the log, or nothing without a log."""
        long_log = "first line\n" + "x" * 3000 + "\nlast line\n"
        cases = [
            # exit code, log text (None: no log file), status, details
            (-1, None, "failed", ""),
            (1, " \n", "failed", ""),
            (1, "stderr: connection lost\n", "failed", "stderr: connection lost"),
            (1, long_log, "failed", long_log[-2000:].strip()),
            (0, None, "completed", ""),
            (0, "stderr: connection lost\n", "completed", "stderr: connection lost"),
        ]
        for returncode, log, status, details in cases:
            with self.subTest(returncode=returncode, log=log and log[:30]), tempfile.TemporaryDirectory() as folder:
                if log is not None:
                    (Path(folder) / "codex.log").write_text(log, encoding="utf-8")
                missing = server.parse_final(Path(folder) / "final.json", returncode)
                self.assertEqual((missing["status"], missing["details"]), (status, details))
                self.assertIn("Codex", missing["summary"])
                self.assertLessEqual(len(missing["summary"].split()), 12)
                self.assertNotRegex(missing["summary"], r"(?i)returncode|response file|\d")

    def test_an_example_of_the_old_answer_inside_a_plain_answer_stays_plain(self):
        """Only a whole answer is read as an old JSON answer, so an example of one does not set the status."""
        with tempfile.TemporaryDirectory() as folder:
            final_file = Path(folder) / "final.json"
            plain = 'Done. Example of the old answer:\n\n```json\n{"status": "failed", "summary": "example"}\n```'
            final_file.write_text(plain)
            self.assertEqual(server.parse_final(final_file, 0, old_style=True),
                             {"status": "completed", "summary": plain, "details": ""})


class WorkFolderStartTests(unittest.TestCase):
    """The start's folder reads: the chosen working folder and the memory move each ask the plain-folder
    predicate of start_files at the moment of the call, so the predicate they reach is the one a test replaces there."""

    def test_the_chosen_folder_wins_only_while_it_is_a_plain_folder(self):
        """working_folder() answers the chosen folder while it is a real folder, and the default CODEX_WORKDIR otherwise."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            default = root / "media" / "codex"
            default.mkdir(parents=True)
            chosen = root / "media" / "chosen"
            chosen.mkdir()
            missing = root / "media" / "gone"
            with (patch.object(server.paths, "codex_workdir", default),
                  patch.dict(server.state.working_folder_choice, {"folder": None})):
                self.assertEqual(server.working_folder(), default)
                with patch.dict(server.state.working_folder_choice, {"folder": chosen}):
                    self.assertEqual(server.working_folder(), chosen)
                with patch.dict(server.state.working_folder_choice, {"folder": missing}):
                    self.assertEqual(server.working_folder(), default)

    def test_the_memory_move_uses_the_work_folder_only_while_it_is_plain(self):
        """Old notes move and the owner is told while CODEX_WORKDIR is a plain folder; a folder that is a link is left alone."""
        for name, link in (("plain", False), ("link", True)):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                config = root / "config"
                config.mkdir()
                real = root / "elsewhere"
                (real / "memory").mkdir(parents=True)
                (real / "memory" / "MEMORY.md").write_text("notes", encoding="utf-8")
                workdir = root / "media" / "codex"
                workdir.parent.mkdir(parents=True)
                if link:
                    workdir.symlink_to(real, target_is_directory=True)
                else:
                    (workdir / "memory").mkdir(parents=True)
                    (workdir / "memory" / "MEMORY.md").write_text("notes", encoding="utf-8")
                with (patch.object(server.paths, "config_root", config),
                      patch.object(server.paths, "codex_workdir", workdir),
                      patch.object(server, "create_persistent_notification") as notify):
                    server.ensure_codex_memory()
                if link:
                    notify.assert_not_called()
                    self.assertTrue((real / "memory" / "MEMORY.md").is_file())
                    self.assertFalse((real / "memory.moved-0.6").exists())
                else:
                    notify.assert_called_once()
                    self.assertTrue((workdir / "memory").is_symlink())
                    self.assertEqual((workdir / "memory.moved-0.6" / "MEMORY.md").read_text(encoding="utf-8"), "notes")
                    self.assertTrue((config / ".codex" / "memory" / "MEMORY.md").is_file())

    def test_the_folder_reads_ask_the_module_predicate_at_the_moment_of_the_call(self):
        """working_folder and the memory move call start_files.is_plain_folder as it stands when they run:
        a replaced predicate is the one that answers, whatever the real folders would say."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            default = root / "media" / "codex"
            default.mkdir(parents=True)
            missing = root / "media" / "gone"

            def always_plain(folder):
                """Call every folder plain, so only the replaced predicate answers as it does."""
                return True

            with (patch.object(server.paths, "codex_workdir", default),
                  patch.dict(server.state.working_folder_choice, {"folder": missing}),
                  patch.object(start_files, "is_plain_folder", always_plain)):
                self.assertEqual(server.working_folder(), missing)

            config = root / "config"
            config.mkdir()
            real = root / "elsewhere"
            (real / "memory").mkdir(parents=True)
            (real / "memory" / "MEMORY.md").write_text("notes", encoding="utf-8")
            workdir = root / "media" / "linked"
            workdir.symlink_to(real, target_is_directory=True)
            with (patch.object(server.paths, "config_root", config),
                  patch.object(server.paths, "codex_workdir", workdir),
                  patch.object(server, "create_persistent_notification") as notify,
                  patch.object(start_files, "is_plain_folder", always_plain)):
                server.ensure_codex_memory()
            notify.assert_called_once()
            self.assertEqual((workdir / "memory.moved-0.6" / "MEMORY.md").read_text(encoding="utf-8"), "notes")


if __name__ == "__main__":
    unittest.main()
