"""Reading, exchange and failure tests of codex_host.CodexHost against the fake app-server process.

Cut from test_codex_host.py, which keeps the fake process, the base class HostTest and the process, wake, pause and
cap tests. This file takes what it needs from there, so that no test runs twice; no moved test changes.
"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import codex_host  # noqa: E402
from approvals import AppServerSession, COMMAND_APPROVAL  # noqa: E402
from codex_host import HostError  # noqa: E402
from test_codex_host import (FakeCodex, FakeSession, HostTest, ReleaseHookLock, TOOLS, WAIT, spawn_item,  # noqa: E402
                             wait_until)


class ReaderTests(HostTest):
    def test_a_line_of_one_chat_never_reaches_the_session_of_another(self) -> None:
        self.start()
        first, second = self.begin("chat-a"), self.begin("chat-b")
        thread_a, thread_b = self.host.chat("chat-a").thread_id, self.host.chat("chat-b").thread_id
        for number in range(20):
            thread_id = thread_a if number % 2 else thread_b
            self.codex.emit({"method": "item/completed", "params": {"threadId": thread_id, "n": number}})
        self.assertTrue(wait_until(lambda: len(first.received) + len(second.received) == 20))
        self.assertEqual({m["params"]["threadId"] for m in first.received}, {thread_a})
        self.assertEqual({m["params"]["threadId"] for m in second.received}, {thread_b})
        self.assertEqual([m["params"]["n"] for m in first.received], list(range(1, 20, 2)))

    def test_a_reply_goes_to_the_session_that_sent_the_request(self) -> None:
        self.start()
        first, second = self.begin("chat-a"), self.begin("chat-b")
        self.codex.emit({"id": "worker-chat-b-1", "result": {"turn": {"id": "turn-b"}}})
        self.codex.emit({"id": "worker-chat-a-1", "result": {"turn": {"id": "turn-a"}}})
        self.codex.emit({"id": "worker-gone-1", "result": {}})  # Nobody sent it: dropped.
        self.assertTrue(wait_until(lambda: first.received and second.received))
        time.sleep(0.05)
        self.assertEqual([m["id"] for m in first.received], ["worker-chat-a-1"])
        self.assertEqual([m["id"] for m in second.received], ["worker-chat-b-1"])

    def test_a_question_for_a_chat_with_no_running_exchange_gets_an_error(self) -> None:
        self.start()
        thread_id = self.wake("chat-a")  # Live, but no exchange.
        for params in ({"threadId": thread_id}, {"threadId": "unknown-thread"}, {}):
            with self.subTest(params=params):
                request_id = f"codex-{len(self.codex.sent)}"
                self.codex.emit({"id": request_id, "method": "item/commandExecution/requestApproval", "params": params})
                self.assertTrue(wait_until(lambda request_id=request_id: any(m.get("id") == request_id for m in self.codex.sent)))
                answer = next(m for m in self.codex.sent if m.get("id") == request_id)
                self.assertEqual(answer["error"], codex_host.UNSUPPORTED)

    def test_a_question_after_the_exchange_ended_gets_an_error(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.host.detach("chat-a")
        thread_id = self.host.chat("chat-a").thread_id
        self.codex.emit({"id": "codex-late", "method": "item/fileChange/requestApproval", "params": {"threadId": thread_id}})
        self.assertTrue(wait_until(lambda: any(m.get("id") == "codex-late" for m in self.codex.sent)))
        self.assertEqual(session.received, [])

    def test_no_line_is_lost_when_a_session_attaches_or_detaches(self) -> None:
        self.start()
        thread_id = self.wake("chat-a")
        sessions = []
        for round_number in range(5):
            session = FakeSession(f"worker-round-{round_number}")
            self.host.attach("chat-a", session)
            sessions.append(session)
            self.codex.emit({"method": "item/completed", "params": {"threadId": thread_id, "n": round_number}})
            self.assertTrue(wait_until(lambda session=session: len(session.received) == 1))
            self.host.detach("chat-a")
        self.assertEqual([s.received[0]["params"]["n"] for s in sessions], list(range(5)))

    def test_a_sub_agent_line_reaches_its_chat_session(self) -> None:
        self.start()
        session = self.begin("chat-a")
        parent = self.host.chat("chat-a").thread_id
        self.codex.emit(spawn_item(parent, "child-1"))
        self.codex.emit({"method": "item/completed", "params": {"threadId": "child-1", "n": 1}})
        self.codex.emit({"id": "codex-child", "method": "item/commandExecution/requestApproval",
                         "params": {"threadId": "child-1"}})
        self.assertTrue(wait_until(lambda: len(session.received) == 3))
        self.assertEqual(self.host.chat_for_thread("child-1"), "chat-a")
        self.assertFalse(any(m.get("id") == "codex-child" for m in self.codex.sent))

    def test_a_helper_of_an_earlier_message_is_declined_and_the_next_message_goes_on(self) -> None:
        self.start()
        self.begin("chat-a")
        parent = self.host.chat("chat-a").thread_id
        for sender, child in ((parent, "child-1"), ("child-1", "child-2")):
            line = spawn_item(sender, child)
            line["method"] = "item/completed"
            line["params"]["item"]["tool"] = "spawnAgent"
            self.codex.emit(line)
        self.assertTrue(wait_until(lambda: self.host.chat_for_thread("child-2")))
        self.host.detach("chat-a")
        events: list[dict] = []
        session = AppServerSession(
            self.host.writer, lock=self.host.lock, thread_params={"threadId": parent}, turn_params={"input": []},
            on_event=events.append, on_approvals=lambda records: None, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text, owns_connection=False)
        self.host.attach("chat-a", session)
        session.start()
        for child in ("child-1", "child-2"):
            with self.subTest(child=child):
                request_id = f"codex-{child}"
                self.codex.emit({"id": request_id, "method": COMMAND_APPROVAL, "params": {
                    "threadId": child, "turnId": "turn-c", "itemId": "item", "command": "ls", "cwd": "/homeassistant"}})
                self.assertTrue(wait_until(lambda request_id=request_id: any(
                    m.get("id") == request_id for m in self.codex.sent)), session.error)
                answer = next(m for m in self.codex.sent if m.get("id") == request_id)
                self.assertEqual(answer.get("result"), {"decision": "decline"})
        self.assertFalse(session.finished.is_set())
        # Stop reaches them too, although this message did not start them.
        for child in ("child-1", "child-2"):
            self.codex.emit({"method": "turn/started", "params": {"threadId": child, "turn": {"id": f"turn-{child}"}}})
        self.assertTrue(wait_until(lambda: len(self.host.chat("chat-a").child_turns) == 2))
        self.codex.emit({"id": self.codex.methods("turn/start")[-1]["id"], "result": {"turn": {"id": "turn-2"}}})
        self.assertTrue(wait_until(lambda: session.turn_id == "turn-2"))
        session.close()
        self.assertEqual({m["params"]["threadId"] for m in self.codex.methods("turn/interrupt")},
                         {parent, "child-1", "child-2"})

    def test_a_sub_agent_cannot_take_over_a_thread_of_another_chat(self) -> None:
        self.start()
        session_a = self.begin("chat-a")
        thread_b = self.wake("chat-b")
        marker = {"method": "item/completed", "params": {"threadId": self.host.chat("chat-a").thread_id,
                                                        "item": {"id": "marker"}}}
        self.codex.emit(spawn_item(self.host.chat("chat-a").thread_id, thread_b))
        self.codex.emit(marker)
        self.assertTrue(wait_until(lambda: marker in session_a.received))
        self.assertEqual(self.host.chat_for_thread(thread_b), "chat-b")

    def test_a_pause_forgets_the_chat_sub_agents(self) -> None:
        self.start()
        self.begin("chat-a")
        self.codex.emit(spawn_item(self.host.chat("chat-a").thread_id, "child-1"))
        self.assertTrue(wait_until(lambda: self.host.chat_for_thread("child-1")))
        self.host.detach("chat-a")
        self.host.pause("chat-a")
        self.assertEqual(self.host.chat_for_thread("child-1"), "")

    def test_a_session_error_ends_that_exchange_only(self) -> None:
        self.start()
        first, second = self.begin("chat-a"), self.begin("chat-b")
        first.raise_on = "item/permissions/bad"
        self.codex.emit({"method": "item/permissions/bad", "params": {"threadId": self.host.chat("chat-a").thread_id}})
        self.codex.emit({"method": "item/completed", "params": {"threadId": self.host.chat("chat-b").thread_id}})
        self.assertTrue(wait_until(lambda: first.failed and second.received))
        self.assertEqual(second.failed, "")
        self.assertTrue(self.host.running())

    def test_lines_that_are_not_json_objects_are_skipped(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.codex.emit("not json\n")
        self.codex.emit("[1, 2]\n")
        self.codex.emit({"method": "item/completed", "params": {"threadId": self.host.chat("chat-a").thread_id}})
        self.assertTrue(wait_until(lambda: len(session.received) == 1))
        self.assertTrue(self.host.running())


class ExchangeTests(HostTest):
    def test_a_changed_session_file_pauses_and_wakes_the_chat_before_the_turn(self) -> None:
        self.start()
        self.begin("chat-a")
        self.host.detach("chat-a")
        thread_id = self.host.chat("chat-a").thread_id
        Path(self.tmp.name, f"{thread_id}.jsonl").write_text("a turn from another process\n")
        self.host.attach("chat-a", FakeSession("worker-next"))
        self.assertEqual([m["params"]["threadId"] for m in self.codex.methods("thread/unsubscribe")], [thread_id])
        self.assertEqual([m["params"]["threadId"] for m in self.codex.methods("thread/resume")], [thread_id])
        self.assertIn("session file changed", " ".join(self.logs))

    def test_an_unchanged_session_file_wakes_nothing(self) -> None:
        self.start()
        self.begin("chat-a")
        Path(self.tmp.name, f"{self.host.chat('chat-a').thread_id}.jsonl").write_text("this exchange's own turn\n")
        self.host.detach("chat-a")
        self.host.attach("chat-a", FakeSession("worker-next"))
        self.assertEqual(self.codex.methods("thread/unsubscribe"), [])

    def test_attach_to_a_paused_chat_or_a_chat_that_works_is_refused(self) -> None:
        self.start()
        with self.assertRaises(HostError):
            self.host.attach("chat-a", FakeSession("worker-x"))
        self.begin("chat-b")
        with self.assertRaises(HostError):
            self.host.attach("chat-b", FakeSession("worker-y"))

    def test_a_cancel_stops_one_chat_and_the_other_goes_on(self) -> None:
        self.start()
        first, second = self.begin("chat-a"), self.begin("chat-b")
        thread_a = self.host.chat("chat-a").thread_id
        self.codex.emit({"method": "turn/started", "params": {"threadId": thread_a, "turn": {"id": "turn-a"}}})
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").turn_running))
        threading.Timer(0.1, self.codex.emit, [{"method": "turn/completed", "params": {
            "threadId": thread_a, "turn": {"id": "turn-a", "status": "interrupted"}}}]).start()
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertTrue(first.closed)
        self.assertFalse(second.closed)
        self.assertFalse(self.host.restart_due)
        self.assertFalse(self.host.chat("chat-a").working)

    def test_a_canceled_turn_that_does_not_end_makes_a_restart_due(self) -> None:
        self.start()
        self.begin("chat-a")
        thread_a = self.host.chat("chat-a").thread_id
        self.codex.emit({"method": "turn/started", "params": {"threadId": thread_a, "turn": {"id": "turn-a"}}})
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").turn_running))
        self.assertFalse(self.host.cancel("chat-a", timeout=0.1))
        self.assertTrue(self.host.restart_due)

    def test_a_canceled_turn_that_was_asked_for_but_not_started_is_waited_for(self) -> None:
        self.start()
        session = self.begin("chat-a")
        session.turn_running = True  # turn/start was sent; turn/started has not arrived.
        self.assertFalse(self.host.cancel("chat-a", timeout=0.1))
        self.assertTrue(self.host.restart_due)

    def test_the_late_reply_to_turn_start_reaches_a_canceled_session(self) -> None:
        self.start()
        for chat_id, ends, timeout in (("chat-a", True, WAIT), ("chat-b", False, 0.5)):
            with self.subTest(ends=ends):
                session = self.begin(chat_id)
                session.turn_running = True  # turn/start was sent; its reply has not arrived.
                reply = {"id": f"worker-{chat_id}-1", "result": {"turn": {"id": "turn-1"}}}
                lines = [reply]
                if ends:
                    lines.append({"method": "turn/completed", "params": {
                        "threadId": self.host.chat(chat_id).thread_id, "turn": {"id": "turn-1", "status": "interrupted"}}})
                threading.Timer(0.1, lambda lines=lines: [self.codex.emit(line) for line in lines]).start()
                self.assertEqual(self.host.cancel(chat_id, timeout=timeout), ends)
                self.assertIn(reply, session.received)
                self.assertEqual(self.host.restart_due, not ends)
                # A turn that did not end keeps its chat at work, with the session that can still interrupt it.
                self.assertIs(self.host.chat(chat_id).session, None if ends else session)
                self.assertEqual(self.host.chat(chat_id).working, not ends)

    def test_a_sub_agent_turn_does_not_end_its_chat_turn(self) -> None:
        self.start()
        session_a = self.begin("chat-a")
        parent = self.host.chat("chat-a").thread_id
        marker = {"method": "item/completed", "params": {"threadId": parent, "item": {"id": "marker"}}}
        self.codex.emit({"method": "turn/started", "params": {"threadId": parent, "turn": {"id": "turn-a"}}})
        self.codex.emit(spawn_item(parent, "child-1"))
        self.codex.emit({"method": "turn/completed", "params": {"threadId": "child-1", "turn": {"id": "turn-c"}}})
        self.codex.emit(marker)
        self.assertTrue(wait_until(lambda: marker in session_a.received))
        self.assertTrue(self.host.chat("chat-a").turn_running)


class FailurePathTests(HostTest):
    """What the host does when a wake, a stop or a start goes wrong part of the way."""

    def test_a_crash_while_the_tools_start_fails_the_wake(self) -> None:
        self.start()
        self.codex.crash_after_thread = True
        with self.assertRaisesRegex(HostError, "stopped while the chat woke"):
            self.wake("chat-a")
        self.assertEqual(self.host.live_chats(), [])
        with self.assertRaises(HostError):
            self.host.attach("chat-a", FakeSession("worker-a"))
        self.assertTrue(wait_until(lambda: len(self.processes) == 2 and self.host.running()))
        self.assertEqual(self.codex.methods("thread/resume"), [])

    def test_a_chat_whose_tools_fail_is_unloaded_so_the_cap_holds(self) -> None:
        self.start()
        self.codex.tool_status = "failed"
        for number in range(5):
            with self.assertRaises(HostError):
                self.wake(f"chat-{number}")
        self.assertEqual(len(self.codex.methods("thread/start")), 5)
        self.assertEqual(self.codex.loaded, set())
        self.assertFalse(self.host.restart_due)

    def test_a_chat_whose_tools_are_late_is_unloaded(self) -> None:
        self.start()
        self.codex.tool_status = "starting"
        with self.assertRaisesRegex(HostError, "not ready in time"):
            self.wake("chat-a")
        self.assertEqual(self.codex.loaded, set())

    def test_a_failed_wake_that_does_not_unload_makes_a_restart_due(self) -> None:
        self.start()
        self.codex.tool_status = "failed"
        self.codex.no_closed = True
        with self.assertRaises(HostError):
            self.wake("chat-a")
        self.assertTrue(self.host.restart_due)

    def test_a_restart_never_fails_an_exchange_that_starts_during_the_check(self) -> None:
        lock = ReleaseHookLock()
        self.host = self.make_host(lock=lock)
        self.start()
        self.wake("chat-a")
        self.rows["rules"] = "edited-agents-md"
        session = FakeSession("worker-a")
        attached: list[str] = []

        def attach_now() -> None:
            # A second message thread starts an exchange the moment the restart check lets go of the lock.
            try:
                self.host.attach("chat-a", session)
                attached.append("attached")
            except HostError as exc:
                attached.append(str(exc))

        def log(line: str) -> None:
            self.logs.append(line)
            if "restart due" in line:
                lock.after_release = attach_now

        self.host.log = log
        self.host.ready_for_message()
        # The check and the stop are one step: the exchange finds the chat paused and takes the start path.
        self.assertEqual(attached, ["the chat is not live"])
        self.assertEqual(session.failed, "")
        self.assertEqual(len(self.processes), 2)

    def test_the_owner_switch_off_waits_for_the_running_exchange(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.on = False
        self.assertFalse(self.host.ready_for_message())
        self.assertEqual(session.failed, "")
        self.assertTrue(self.host.running())
        self.host.detach("chat-a")  # The exchange ends: now the process stops.
        self.assertFalse(self.host.running())
        self.assertTrue(self.processes[0].reaped)

    def test_a_sign_out_waits_for_the_running_exchange(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.rows["sign_in"] = None
        self.assertFalse(self.host.ready_for_message())
        self.assertEqual(session.failed, "")
        self.host.detach("chat-a")
        self.assertFalse(self.host.running())
        self.assertEqual(len(self.processes), 1)

    def test_a_stop_that_waits_is_dropped_when_the_switch_is_on_again(self) -> None:
        self.start()
        self.begin("chat-a")
        self.on = False
        self.assertFalse(self.host.ready_for_message())
        self.on = True
        self.assertTrue(self.host.ready_for_message())
        self.host.detach("chat-a")
        self.assertTrue(self.host.running())
        self.assertFalse(self.processes[0].reaped)

    def test_a_failed_initialize_never_stops_the_next_process(self) -> None:
        first_failed = threading.Event()
        finish_first = threading.Event()
        call = self.host._call

        def delayed_call(method, params):
            try:
                return call(method, params)
            except HostError:
                if method == "initialize" and threading.current_thread() is starter:
                    first_failed.set()
                    finish_first.wait(WAIT)
                raise

        self.host._call = delayed_call
        self.on_spawn = lambda process: process.silent.add("initialize") if process.number == 1 else None
        results = []
        starter = threading.Thread(target=lambda: results.append(self.host.ready_for_message()))
        starter.start()
        try:
            self.assertTrue(wait_until(lambda: self.processes and self.processes[0].methods("initialize")))
            self.processes[0].crash()
            self.assertTrue(first_failed.wait(WAIT))
            self.assertTrue(wait_until(lambda: self.processes[0].reaped))
            self.clock.now += codex_host.START_PAUSE
            self.assertTrue(self.host.ready_for_message())
            self.assertEqual(len(self.processes), 2)
        finally:
            finish_first.set()
            starter.join(WAIT)
        self.assertEqual(results, [False])
        self.assertTrue(self.host.running())
        self.assertFalse(self.processes[1].reaped)

    def test_a_broken_pipe_at_the_start_is_a_failed_start(self) -> None:
        self.on_spawn = lambda process: process.broken.add("initialized")
        self.assertFalse(self.host.ready_for_message())
        self.assertFalse(self.host.running())
        self.assertTrue(self.processes[0].reaped)

    def test_a_stop_of_an_old_process_leaves_the_new_one(self) -> None:
        self.start()
        self.host.stop("an old caller", generation=0)
        self.assertTrue(self.host.running())

    def test_a_tool_notice_of_an_unknown_thread_does_not_count(self) -> None:
        self.start()
        self.codex.tool_status = "starting"
        self.codex.after_thread = [{"method": "mcpServer/startupStatus/updated",
                                    "params": {"name": name, "status": "ready", "threadId": "unknown-thread"}}
                                   for name in TOOLS]
        with self.assertRaisesRegex(HostError, "not ready in time"):
            self.wake("chat-a")
        self.assertEqual(self.host.live_chats(), [])

    def test_a_tool_notice_of_the_chat_own_thread_counts(self) -> None:
        self.start()
        self.codex.notice_thread = True
        self.wake("chat-a")
        self.assertEqual(self.host.live_chats(), ["chat-a"])

    def test_a_stop_waits_for_the_reader_threads(self) -> None:
        self.start()
        readers = list(self.host._readers)
        self.host.stop("test")
        self.assertFalse(any(reader.is_alive() for reader in readers))


if __name__ == "__main__":
    unittest.main()
