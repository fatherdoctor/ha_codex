"""The page on the shared host's live line, part three: the join path and its retries, a wake that waits for the
named tool programs, ownership of the page's own requests and the notices that join its turn, a broken line that
fails only the page's exchanges and joins again, and a due restart that waits for the work the host reports.
No Codex runs. The helpers and the stand-ins stay in test_shared_host.py, which keeps the names other files use.
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import approvals
import codex_host
import remote_host
import test_shared_host as shared  # As a module: its own tests do not run a second time here.
import websocket


class SharedHostJoinTests(shared.SharedHostBase):
    """The join path and the live line: joins once, retries once, and acknowledges the mode update while up."""

    def test_joining_initializes_on_the_line(self) -> None:
        peer = self.connect()
        methods = [message.get("method") for message in peer.served]
        self.assertIn("initialize", methods)
        self.assertTrue(self.host.running())
        # A second call does not initialize again: the line is already up.
        self.assertTrue(self.host.ready_for_message())
        self.assertEqual([message.get("method") for message in peer.served].count("initialize"), 1)

    def test_a_failed_join_is_retried_once_before_the_turn_takes_another_path(self) -> None:
        for failure in (OSError("the socket is not there yet"),
                        websocket.WebSocketException("the handshake failed on a stale socket link")):
            with self.subTest(failure=type(failure).__name__):
                attempts: list[Path] = []

                def connector(path: Path) -> remote_host.HostLine:
                    attempts.append(path)
                    if len(attempts) == 1:
                        raise failure
                    peer = shared.SocketPeer()
                    self.peers.append(peer)
                    return peer.line

                host = shared.build_host(connector)
                self.hosts.append(host)
                self.assertTrue(host.ready_for_message(), "the join is retried once, like a dead socket")
                self.assertEqual(len(attempts), 2)

    def test_a_join_that_fails_twice_leaves_the_host_down(self) -> None:
        def connector(_path: Path) -> remote_host.HostLine:
            raise OSError("no socket")

        host = shared.build_host(connector)
        self.hosts.append(host)
        self.assertFalse(host.ready_for_message())
        self.assertFalse(host.running())

    def test_a_wake_uses_the_line_and_keeps_the_chat_live(self) -> None:
        peer = self.connect()
        thread_id = self.host.wake("task", {"cwd": "/share"}, [])
        self.assertEqual(thread_id, shared.THREAD)
        chat = self.host.chat("task")
        self.assertTrue(chat.live)
        self.assertEqual(chat.thread_id, shared.THREAD)
        self.assertIn("thread/start", [message.get("method") for message in peer.served])

    def test_the_mode_update_is_acknowledged_only_when_the_host_agrees(self) -> None:
        peer = self.connect()
        self.assertTrue(self.host.apply_settings(shared.THREAD, shared.READ_ONLY, {}))
        update = [message for message in peer.served if message.get("method") == "thread/settings/update"]
        self.assertEqual(update[-1]["params"], {"threadId": shared.THREAD, **shared.READ_ONLY})
        # The host answers an error: the update is not acknowledged.
        peer.error_replies.add("thread/settings/update")
        self.assertFalse(self.host.apply_settings(shared.THREAD, shared.READ_ONLY, {}))
        # A closed line cannot acknowledge either.
        self.host.close_line()
        self.assertFalse(self.host.apply_settings(shared.THREAD, shared.READ_ONLY, {}))


class SharedHostToolReadinessTests(shared.SharedHostBase):
    """Tool readiness on the shared line: a wake waits for the named tool programs, and a failed one unloads."""

    def wake_with_tools(self, peer, names, status):
        result: dict[str, object] = {}

        def wake():
            try:
                result["thread_id"] = self.host.wake("task", {"cwd": "/share"}, names)
            except codex_host.HostError as exc:
                result["error"] = str(exc)

        thread = threading.Thread(target=wake, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while not peer.served and time.monotonic() < deadline:
            time.sleep(0.01)
        peer.notice("mcpServer/startupStatus/updated", {"name": names[0], "status": status, "threadId": shared.THREAD})
        thread.join(5)
        return result

    def test_a_ready_tool_program_lets_the_wake_finish(self) -> None:
        peer = self.connect()
        result = self.wake_with_tools(peer, ["codex_scheduling"], "ready")
        self.assertEqual(result.get("thread_id"), shared.THREAD)
        self.assertTrue(self.host.chat("task").live)

    def test_a_failed_tool_program_ends_the_wake_and_unloads(self) -> None:
        peer = self.connect()
        result = self.wake_with_tools(peer, ["codex_scheduling"], "failed")
        self.assertIn("tool programs failed", result.get("error", ""))
        self.assertFalse(self.host.chat("task").live)
        self.assertIn("thread/unsubscribe", [message.get("method") for message in peer.served])


class SharedHostRoutingTests(shared.SharedHostBase):
    """Ownership and the join: the page's own requests and the other side's message joined into its turn are answered."""

    def test_only_the_pages_own_requests_are_answered(self) -> None:
        cases = (  # label, params, the request's id, session, answered
            ("the page's own turn", {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN}, 7,
             shared.RecordingSession(), True),
            ("the page's own turn, a text id", {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN}, "r-7",
             shared.RecordingSession(), True),
            ("another side's turn", {"threadId": shared.THREAD, "turnId": shared.OTHER_TURN}, 7,
             shared.RecordingSession(), False),
            ("another side's turn, a text id", {"threadId": shared.THREAD, "turnId": shared.OTHER_TURN}, "r-7",
             shared.RecordingSession(), False),
            ("no turn, a text id", {"threadId": shared.THREAD}, "r-7", shared.RecordingSession(), False),
            ("a helper's thread", {"threadId": shared.CHILD}, 7, shared.RecordingSession(children=[shared.CHILD]), True),
            ("a thread no chat holds", {"threadId": shared.FOREIGN, "turnId": shared.PAGE_TURN}, 7,
             shared.RecordingSession(), False),
            ("no session on the chat", {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN}, 7, None, False),
        )
        for label, params, request_id, session, answered in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                if session is not None:
                    self.attach(session)
                peer.request("item/commandExecution/requestApproval", params, request_id=request_id)
                time.sleep(0.2)  # The peer's serve thread polls every few milliseconds.
                if answered:
                    self.assertEqual([message["params"] for message in session.received], [params])
                elif session is not None:
                    self.assertEqual(session.received, [])

    def test_a_resolved_notice_reaches_the_session_that_waits(self) -> None:
        peer = self.connect()
        session = shared.RecordingSession()
        self.attach(session)
        peer.notice("serverRequest/resolved", {"threadId": shared.THREAD, "requestId": 7})
        deadline = time.monotonic() + 2
        while not session.received and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(session.received, [{"method": "serverRequest/resolved",
                                             "params": {"threadId": shared.THREAD, "requestId": 7}}])

    def test_notices_before_the_start_reply_wait_for_it(self) -> None:
        peer = self.connect()
        writer = Mock()
        session = approvals.AppServerSession(
            writer, lock=threading.RLock(), thread_params={"threadId": shared.THREAD},
            turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=Mock(),
            on_approvals=lambda records: None, on_final=lambda text: None, is_active=lambda: True,
            redact=lambda text: text, owns_connection=False)
        session.start()  # Sends turn/start and remembers its request id; the turn is not identified yet.
        self.assertEqual(session.turn_id, "")
        request_id = json.loads(writer.write.call_args.args[0])["id"]
        self.attach(session)
        peer.notice("item/started", {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN,
                                     "item": {"type": "agentMessage", "id": "i1"}})
        time.sleep(0.2)
        self.assertEqual(session.turn_id, "", "the notice waited for the reply that identifies the turn")
        peer.reply(request_id, {"turn": {"id": shared.PAGE_TURN}})
        deadline = time.monotonic() + 5
        while not session.turn_id and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(session.turn_id, shared.PAGE_TURN)
        # The kept notice reached the session once the reply named its turn, translated to its item.
        events = [call.args[0] for call in session.on_event.call_args_list]
        self.assertIn({"type": "item.started", "item": {"type": "agent_message", "id": "i1"}}, events)

    def test_the_saved_card_closes_and_a_late_click_gives_a_conflict(self) -> None:
        peer = self.connect()
        saved: list[list[dict]] = []
        session = approvals.AppServerSession(
            Mock(), lock=threading.RLock(), thread_params={"threadId": shared.THREAD},
            turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=lambda event: None,
            on_approvals=saved.append, on_final=lambda text: None, is_active=lambda: True,
            redact=lambda text: text, owns_connection=False)
        session.thread_id, session.turn_id = shared.THREAD, shared.PAGE_TURN
        session.receive({"id": 7, "method": approvals.COMMAND_APPROVAL, "params": {
            "threadId": shared.THREAD, "turnId": shared.PAGE_TURN, "itemId": "item", "command": "ls",
            "cwd": "/homeassistant"}})
        self.assertEqual(saved[-1][-1]["status"], "pending")
        approval_id = saved[-1][-1]["approval_id"]
        # The phone settles the page's request: the notice goes through the host to the session.
        self.attach(session)
        peer.notice("serverRequest/resolved", {"threadId": shared.THREAD, "requestId": 7})
        deadline = time.monotonic() + 5
        while saved[-1][-1]["status"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(saved[-1][-1]["status"], "expired", "the card closed once the request settled")
        # A late click on the settled card is a conflict; it does not answer again.
        with self.assertRaises(LookupError) as caught:
            session.decide(approval_id, "allow")
        self.assertEqual(str(caught.exception), approvals.APPROVAL_GONE)

    def test_a_message_that_joins_the_pages_turn_appears_inside_it(self) -> None:
        cases = (  # label, params, the step reaches the page's session
            ("joins the page's turn", {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN,
                                       "item": {"type": "agentMessage", "id": "a1"}}, True),
            ("the other side's own turn", {"threadId": shared.THREAD, "turnId": shared.OTHER_TURN,
                                           "item": {"type": "agentMessage", "id": "b1"}}, False),
        )
        for label, params, appears in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                session = approvals.AppServerSession(
                    Mock(), lock=threading.RLock(), thread_params={"threadId": shared.THREAD},
                    turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=Mock(),
                    on_approvals=lambda records: None, on_final=lambda text: None, is_active=lambda: True,
                    redact=lambda text: text, owns_connection=False)
                # The page's turn runs; the other side's message can join it.
                session.thread_id, session.turn_id = shared.THREAD, shared.PAGE_TURN
                self.attach(session)
                peer.notice("item/started", params)
                time.sleep(0.2)
                step = {"type": "item.started", "item": {"type": "agent_message", "id": params["item"]["id"]}}
                events = [call.args[0] for call in session.on_event.call_args_list]
                self.assertEqual(step in events, appears)


class SharedHostDisconnectTests(shared.SharedHostBase):
    """The disconnect and stop paths: a broken line fails the page's exchanges and joins again; a closed line stays closed."""

    def test_a_broken_line_fails_the_exchange_and_joins_again(self) -> None:
        self.connect()
        session = shared.RecordingSession()
        self.attach(session)
        self.peers[-1].end()
        deadline = time.monotonic() + 5
        while len(self.peers) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.peers), 2, "the page joined the socket again")
        self.assertEqual(session.failures, ["The shared connection ended before the exchange finished; the "
                                            "message may have run, so check the chat's history before sending it again."])
        self.assertEqual(self.host._crashes, [], "a broken shared line does not charge the crash budget")
        self.assertTrue(self.host.running())

    def test_a_closed_line_stays_closed_and_leaves_no_process(self) -> None:
        peer = self.connect()
        self.attach(shared.RecordingSession())
        self.host.close_line()
        peer.end()
        time.sleep(0.2)
        self.assertEqual(len(self.peers), 1, "a line the page closed on purpose does not join again")
        self.host.leave()
        self.assertFalse(self.host.running())
        self.assertTrue(all(not chat.live for chat in self.host.chats.values()), "every chat was paused")

    def test_late_traffic_on_a_closed_line_uses_shared_rules(self) -> None:
        """Late traffic on a closed line uses shared rules: the chat is gone, so nothing reaches a session."""
        peer = self.connect()
        session = shared.RecordingSession()
        self.attach(session)
        self.host.close_line()
        peer.end()
        self.host.leave()
        generation = self.host._generation
        # A late request of the page's own turn: the chat's session is gone, so it reaches no session.
        self.host._route({"id": 7, "method": "item/commandExecution/requestApproval",
                          "params": {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN}}, generation)
        # A late request of the other side's turn: the shared rules leave it alone.
        self.host._route({"id": 8, "method": "item/commandExecution/requestApproval",
                          "params": {"threadId": shared.FOREIGN, "turnId": shared.OTHER_TURN}}, generation)
        # A late notice of the page's thread: it reaches no session either.
        self.host._route({"method": "item/started",
                          "params": {"threadId": shared.THREAD, "turnId": shared.PAGE_TURN}}, generation)
        self.assertEqual(session.received, [])


class SharedHostRestartTests(shared.SharedHostBase):
    """A due restart waits for the work the host reports, in every kind of chat, before it stops gracefully."""

    def test_a_due_restart_waits_for_the_work_the_host_reports(self) -> None:
        cases = (  # label, page work, foreign work in a chat the page never opened, status, query error, restarts
            ("no work anywhere", False, False, False, "idle", False, True),
            ("the page works", True, False, False, "idle", False, False),
            ("foreign work in a subscribed chat", False, True, False, "active", False, False),
            ("foreign work in an unsubscribed chat", False, True, True, "idle", False, False),
            ("an unknown status keeps it pending", False, True, False, "something-else", False, False),
            ("a failed query keeps it pending", False, False, False, "idle", True, False),
        )
        for label, page_work, foreign_work, never_opened, status, query_error, restarts in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                peer.thread_status = status
                if never_opened:
                    # The page's own thread is idle; only the report of the chat the page never opened holds it.
                    peer.thread_statuses = {shared.FOREIGN: "active"}
                peer.loaded = [shared.FOREIGN, shared.THREAD] if foreign_work else [shared.FOREIGN]
                if query_error:
                    peer.error_replies.add("thread/loaded/list")
                if page_work:
                    self.attach(shared.RecordingSession())
                elif foreign_work:
                    # The page's chat is subscribed but its session is not working.
                    self.host.chats["task"] = codex_host.Chat("task", thread_id=shared.THREAD)
                    self.host._threads[shared.THREAD] = "task"
                self.host.request_restart("fixture")
                self.assertFalse(self.host.ready_for_message(), "a new message waits for the restart")
                runners = {"task"} if page_work else set()
                with patch.object(server.state, "shared_handoff_error", ""), \
                        patch.object(server.state, "shared_handoff", "restarting"), \
                        patch.object(server.state, "live_codex", self.host), \
                        patch.multiple(server.state, active_task_runners=runners, running_processes={}), \
                        patch.object(server, "remote_control_supervisor") as supervisor, \
                        patch.object(server, "write_host_inputs") as written, \
                        patch.object(server, "begin_shared_handoff") as handoff:
                    supervisor.stop_keeping_choice.return_value = {"state": "off"}
                    done = server.restart_host_when_idle()
                    self.assertTrue(server.state.shared_handoff, "the page's messages stay in the queue")
                steps = [supervisor.stop_keeping_choice, written, supervisor.resume, handoff]
                self.assertEqual([done, *(step.called for step in steps)], [restarts] * 5, "the host itself restarts")
                self.assertEqual(self.host.running(), not restarts, "the page's line goes with the old host")

    def test_the_restart_check_reads_every_loaded_thread(self) -> None:
        peer = self.connect()
        peer.loaded = [shared.THREAD, shared.FOREIGN]
        peer.thread_status = "idle"
        self.assertFalse(self.host.host_reports_work())
        peer.thread_status = "active"
        self.assertTrue(self.host.host_reports_work())


if __name__ == "__main__":
    unittest.main()