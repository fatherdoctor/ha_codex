"""A session on a connection it does not own, and the text added to a running turn.

Both classes moved here from test_approvals.py, with no test changed and none added. That file keeps every name it
hands out, and the transport both files use stays there, imported here rather than copied.
"""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import patch

from test_approvals import Transport  # first: it sets the import path, and brings the transport of both files
import approvals
from approvals import AppServerSession, COMMAND_APPROVAL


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

    def test_question_fields_rejects_falsy_non_list_required(self):
        for bad_required in (False, 0, ""):
            with self.subTest(required=bad_required), self.assertRaises(ValueError):
                approvals._question_fields({
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": bad_required,
                })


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
