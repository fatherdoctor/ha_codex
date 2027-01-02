"""Chat outcomes when several messages use one app server."""

import json
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from test_live_exchange import LiveCodex, LiveExchangeCase, server
from test_codex_host import FakeSession, ReleaseHookLock
from test_shared_host import PAGE_TURN, THREAD, LockedConnection, SocketPeer, build_host
from codex_host import HostError
import remote_host
import remote_host_parts
import worker_constants


class SharedFaultTests(LiveExchangeCase, unittest.TestCase):
    def test_one_unanswered_load_fails_only_its_message(self):
        live = LiveCodex()
        self.next_live = lambda: live if not self.spawned else LiveCodex()
        self.host.reply_timeout = 0.2
        self.assertTrue(self.host.ready_for_message())
        thread = self.host.wake("busy", {}, [])
        sibling = FakeSession("busy")
        self.host.attach("busy", sibling)
        write = live.write

        for method, previous in (("thread/start", None), ("thread/resume", str(uuid.uuid4()))):
            with self.subTest(method=method):
                def send(line):
                    if json.loads(line).get("method") == method:
                        return len(line)
                    return write(line)

                with patch.object(live, "write", send):
                    task = self.message(previous)
                self.assertEqual(task["status"], "failed")
                self.assertFalse(self.started_alone)
                self.assertFalse(sibling.failed)
                live.emit(method="item/started", params={"threadId": thread, "item": {"id": method}})
                self.wait_for(lambda: any(m.get("params", {}).get("item", {}).get("id") == method
                                          for m in sibling.received))
                sibling.received.clear()
        self.host.detach("busy")

    def test_a_message_runs_on_its_own_process_when_the_shared_one_is_gone(self):
        self.host.reply_timeout = 0.5
        faults = []

        def next_live():
            live = LiveCodex()
            write = live.write
            quiet = threading.Event()

            def send(line):
                if faults and json.loads(line).get("method") == "thread/start":
                    quiet.set()
                    if faults.pop() == "ended":
                        live.emit(id="earlier-request", result={})  # It still answered another call before its end.
                        live.lines.put("")
                return len(line) if quiet.is_set() else write(line)

            live.write = send
            return live

        self.next_live = next_live
        for fault in ("silent", "ended"):
            with self.subTest(fault=fault), patch.dict(server.state.tasks, clear=True):
                before = len(self.started_alone)
                faults.append(fault)
                task = self.message()
                self.assertEqual(task["status"], "completed", task.get("error"))
                self.assertEqual(len(self.started_alone), before + 1)
                self.assertEqual(faults, [])

    def test_error_output_from_an_overlapping_chat_stays_out_of_the_log(self):
        live = LiveCodex(hold=True)
        self.next_live = lambda: live if not self.spawned else LiveCodex()
        marker = "other chat diagnostic"

        def overlap(session, *_):
            self.host.wake("other", {}, [])
            self.host.attach("other", FakeSession("other"))
            for _ in range(2):
                live.stderr.lines.put(marker + "\n")
            live.stderr.lines.join()
            self.host.detach("other")
            live.crash()
            self.assertTrue(session.finished.wait(3))
            return "finished"

        with patch.object(server, "wait_for_exchange", overlap):
            self.assertEqual(self.message()["status"], "failed")
        log = self.log()
        self.assertNotIn(marker, log)
        self.assertEqual(sum("stderr" in line for line in log.splitlines()), 1)

    def test_disconnect_guidance_is_visible_even_before_turn_confirmation(self):
        def tool_watch_ended():
            return all(thread.name != "shared-host-tools" for thread in threading.enumerate())

        self.addCleanup(self.wait_for, tool_watch_ended)  # Last of all: it ends after its host and its peer.
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                peer = SocketPeer()
                self.addCleanup(peer.stop)
                peer.tool_status = "ready"
                answer = peer._answer

                def serve(message):
                    sending = message.get("method") == "turn/start"
                    if not sending or confirmed:
                        answer(message)
                    if sending:
                        peer.end()

                peer._answer = serve
                host = build_host(lambda _: peer.line, enabled=lambda: not peer.connection.closed)
                self.addCleanup(host.close)
                with patch.object(server.state, "live_codex", host), \
                        patch.object(server, "live_tool_programs", return_value=[]):
                    task = self.message()
                self.assertEqual(task["status"], "failed")
                self.assertIn("history", task["summary"].lower())

    def test_a_failed_reconnect_refuses_the_message_without_reviving_the_host(self):
        peer = SocketPeer()
        peer.silent = {"thread/resume", "thread/loaded/list"}
        self.addCleanup(peer.stop)

        def connector(_path):
            if peer.connection.closed:
                raise OSError("the socket stopped accepting connections")
            return peer.line

        host = build_host(connector, reply_timeout=0.1)
        self.addCleanup(host.close)
        with patch.object(server.state, "live_codex", host), \
                patch.object(worker_constants, "SHARED_JOIN_SECONDS", 0), \
                patch.object(server.message_session_engine, "revive_gone_host", return_value="error") as revive:
            task = self.message(THREAD)
        self.assertEqual(task["status"], "failed")
        self.assertIn("message was not sent", task["summary"])
        self.assertFalse(self.started_alone)
        revive.assert_not_called()

    def test_a_refused_message_on_the_shared_connection_does_not_say_codex_could_not_start(self):
        """The detail of a message the shared connection did not take names the connection, never a start of Codex.

        Every refusal of the shared path carries the start of its own detail; run_task records a refusal with the
        summary and that start, so the second line of the failed turn is the connection's, not a start that never
        happened. # label, the line is up, the chat loads, the turn is sent, the summary
        """
        cases = (
            ("the line stays down", False, False, False, server.SHARED_NOT_READY),
            ("the chat does not load", True, False, False, server.SHARED_NOT_READY),
            ("the connection ends while the message is sent", True, True, True,
             "The shared connection ended while sending. Check the chat history before retrying."),
        )
        for label, up, loads, sent, summary in cases:
            with self.subTest(label=label):
                host = Mock(spec=remote_host.SharedHost)
                host.generation = 1
                host.join.return_value = up
                host.ready_for_message.return_value = up
                if not loads:
                    host.follow.side_effect = HostError("the chat did not load")
                session = Mock()
                if sent:
                    session.start.side_effect = OSError("the connection ended")
                # Remote Control off, so revive_gone_host looks at nothing and the message waits for its line only.
                # The worker's own supervisor holds the folders of the worker, not the ones a case patches.
                with patch.object(server.state, "live_codex", host), \
                        patch.object(worker_constants, "SHARED_JOIN_SECONDS", 0), \
                        patch.object(server, "checkpoint"), \
                        patch.object(server.remote_control_supervisor, "enabled", return_value=False), \
                        patch.object(server, "create_approval_session", return_value=session):
                    with self.assertRaises(server.LaunchRefused) as caught:
                        server.run_live_exchange("task", "hi", Path("final.json"), THREAD, {}, {}, [], 1, 1)
                refused = caught.exception
                self.assertEqual(refused.summary, summary)
                self.assertTrue(refused.detail_prefix, "the refusal names the step that failed")
                server.fail_task_launch("task", refused.cause, summary=refused.summary,
                                        detail_prefix=refused.detail_prefix)
                task = server.state.tasks["task"]
                self.assertEqual((task["status"], task["summary"]), ("failed", summary))
                self.assertTrue(task["details"].startswith(f"{refused.detail_prefix}: "), task["details"])
                self.assertEqual(task["error"], task["details"])
                self.assertNotIn("could not start", task["details"].lower(), "Codex was never started for it")
                log = self.log()
                self.assertIn(task["details"], log, "the task log says the same")
                self.assertNotIn("could not start", log.lower())

    def test_a_chat_that_starts_while_a_line_is_given_up_is_not_cut_off(self):
        def join_shared_threads():
            for thread in threading.enumerate():
                if thread.name.startswith("shared-host-"):
                    thread.join(5)

        self.addCleanup(join_shared_threads)  # Last of all: the threads end after their host and their peers.

        def connector(_path):
            peer = SocketPeer()
            self.addCleanup(peer.stop)
            return peer.line

        lock = ReleaseHookLock()
        host = build_host(connector, lock=lock)
        self.addCleanup(host.close)
        self.assertTrue(host.join())
        host.wake("other", {}, [])
        other = FakeSession("other")
        refused = []

        def attach_now():
            # The exchange of another chat arrives the moment the look at the working chats lets go of the lock.
            try:
                host.attach("other", other)
                refused.append(False)
            except HostError:
                refused.append(True)

        line = host.generation
        lock.after_release = attach_now
        dropped = host.drop_line(line, "no reply to the load of a chat")
        self.assertEqual(refused, [dropped], "the exchange is refused before its turn, or its line is kept")
        self.assertFalse(other.failed, "an exchange that attached is never failed by the other chat")
        if dropped:
            self.assertTrue(host.join())
            host.wake("other", {}, [])
            host.attach("other", other)
            self.assertNotEqual(host.generation, line)
        self.assertIs(host.chat("other").session, other)
        host.detach("other")

    def test_a_load_on_a_silent_line_is_tried_once_more_and_a_turn_starts_at_most_once(self):
        """Each line waits as the WebSocket library does, so a close of a silent one must not wait for the host."""
        def join_shared_threads():
            for thread in threading.enumerate():
                if thread.name.startswith("shared-host-"):
                    thread.join(5)

        self.addCleanup(join_shared_threads)  # Last of all: the threads end after their host and their peers.
        self.stack.enter_context(patch.object(remote_host_parts, "CLOSE_SECONDS", 0.2))
        self.stack.enter_context(patch.object(server, "live_tool_programs", return_value=[]))
        # label, the saved chat, the lines that answer no load, such a line answers the probe, another chat works on
        # the line, the start's reply is lost, scheduled, status, loads, starts
        cases = (
            ("a new chat, the first line is silent", None, 1, False, False, False, False, "completed", 2, 1),
            ("a saved chat, the first line is silent", THREAD, 1, False, False, False, False, "completed", 2, 1),
            ("every line is silent", THREAD, 99, False, False, False, False, "failed", 2, 0),
            ("the reply to turn/start is lost", None, 0, False, False, True, False, "failed", 1, 1),
            ("a new chat, the first line answers the probe only", None, 1, True, False, False, False, "completed", 2, 1),
            ("a saved chat, the first line answers the probe only", THREAD, 1, True, False, False, False, "completed", 2, 1),
            ("a scheduled run, the first line answers the probe only", THREAD, 1, True, False, False, True,
             "completed", 2, 1),
            ("every line answers the probe only", THREAD, 99, True, False, False, False, "failed", 2, 0),
            # The line is kept for the chat that works on it: its one load without a reply is sent on it once more.
            ("the line answers the probe only while another chat works on it", THREAD, 0, True, True, False, False,
             "completed", 2, 1),
        )
        for label, saved, silent, probe, sibling, lost, scheduled, status, loads, starts in cases:
            with self.subTest(label=label), patch.dict(server.state.tasks, clear=True):
                peers: list[SocketPeer] = []

                def end_peers(peers=peers):
                    for peer in peers:
                        peer.stop()
                        peer.connection.shutdown(0)

                def connector(_path, peers=peers, saved=saved, silent=silent, probe=probe, lost=lost):
                    peer = SocketPeer(LockedConnection())
                    peer.thread_id = saved or str(uuid.uuid4())
                    peer.held = 0  # How many loads from now on get no reply.
                    if len(peers) < silent:
                        peer.held = 99
                        peer.silent = set() if probe else {"thread/loaded/list"}
                    answer = peer._answer

                    def serve(message):
                        if message.get("method") in ("thread/start", "thread/resume") and peer.held:
                            peer.held -= 1
                            peer.served.append(message)
                        elif message.get("method") != "turn/start":
                            answer(message)
                        elif lost:
                            peer.served.append(message)
                            peer.end()
                        else:
                            answer(message)
                            thread = message["params"]["threadId"]
                            peer.notice("item/completed", {"threadId": thread, "turnId": PAGE_TURN, "item": {
                                "id": "answer", "type": "agentMessage", "phase": "final_answer",
                                "text": json.dumps({"status": "completed", "summary": "Done"})}})
                            peer.notice("turn/completed", {
                                "threadId": thread, "turn": {"id": PAGE_TURN, "status": "completed"}})

                    peer._answer = serve
                    peers.append(peer)
                    return peer.line

                host = build_host(connector, reply_timeout=0.5)
                self.addCleanup(end_peers)
                self.addCleanup(host.close)
                ended: list[dict] = []
                other = FakeSession("busy")
                earlier = 0  # The requests of the other chat, which are not of this message.
                if sibling:
                    self.assertTrue(host.join())
                    peers[0].thread_id = str(uuid.uuid4())
                    host.wake("busy", {}, [])
                    host.attach("busy", other)
                    peers[0].thread_id = saved
                    earlier = len(peers[0].served)
                    peers[0].held = 1
                if scheduled:
                    server.state.tasks["task"] = {"task_id": "task", "turns": [], "task_source": "Daily check"}
                with patch.object(server.state, "live_codex", host):
                    runner = threading.Thread(target=lambda: ended.append(self.message(saved)), daemon=True)
                    runner.start()
                    runner.join(30)
                    self.assertFalse(runner.is_alive(), "the message ended without an answer of the silent line")
                task = ended[0]
                self.assertEqual(task["status"], status, task.get("error"))
                self.assertFalse(other.failed, "the exchange of another chat on the line goes on")
                if status == "completed":
                    self.assertEqual(len(peers), 1 if sibling else 2)
                served = [message for peer in peers for message in peer.served][earlier:]
                load_requests = [m for m in served if m.get("method") in ("thread/start", "thread/resume")]
                self.assertEqual(len(load_requests), loads)
                self.assertEqual([m["params"].get("threadId") for m in load_requests], [saved] * loads)
                turns = [m["params"]["threadId"] for m in served if m.get("method") == "turn/start"]
                successful_peer = peers[silent] if starts else None
                self.assertEqual(turns, [successful_peer.thread_id] if successful_peer else [],
                                 "one turn at most, on the chat the load returned")
                self.assertEqual(self.started_alone, [], "no process beside the host")
                if not starts:
                    self.assertEqual(task["summary"], server.SHARED_NOT_READY)
                    self.assertNotIn("could not start", task["details"].lower(), "Codex was never started for it")
