"""A chat load that the shared connection does not answer, while that connection answers the read-only check.

The check tells the worker whether the connection still answers: one that does is replaced when it is idle, and kept
when another chat works on it. One table, one host per case. Every case here holds back the load of the chat and
answers the check, so the message is repaired and its turn goes out at most once, on the thread of the load that
answered.

The last case is the one that carries the repair: a connection that is kept cannot be joined again, so a message that
looked for a new one anyway fails instead of loading the chat once more on it. The first three say the same for a
connection that is given up: the message runs on a second connection, and its one turn goes out there.

The second test is the other half of that rule: a connection that answers the load is healthy, so a load it refuses
ends the message and leaves the connection to the chats on it.
"""
from __future__ import annotations

import json
import threading
import unittest
import uuid
from unittest.mock import patch

from test_live_exchange import LiveExchangeCase, server
from test_codex_host import FakeSession
from test_shared_host import PAGE_TURN, THREAD, LockedConnection, SocketPeer, build_host

import remote_host_parts

# The two lines the task log writes about the repair, and which of the two connections the chat was loaded on:
# message_session.load_live_chat.
ON_THE_SAME_LINE = ("The shared connection did not answer the load of the chat, and it stays: another chat is using "
                    "it, or a wake or a pause runs on it. Loading the chat once more on the same connection.")
ON_A_NEW_LINE = ("The shared connection was lost before the message was sent; loading the chat once more on a "
                 "new connection.")


class LoadSilentTests(LiveExchangeCase, unittest.TestCase):
    """What the shared host does with a load of a chat it does not answer, and with one it answers and refuses."""

    def test_a_load_with_no_reply_on_a_line_that_answers_the_check_is_repaired(self) -> None:
        def join_shared_threads():
            for thread in threading.enumerate():
                if thread.name.startswith("shared-host-"):
                    thread.join(5)

        self.addCleanup(join_shared_threads)  # Last of all: the threads end after their host and their peers.
        self.stack.enter_context(patch.object(remote_host_parts, "CLOSE_SECONDS", 0.2))
        self.stack.enter_context(patch.object(server, "live_tool_programs", return_value=[]))
        # label, the saved chat, another chat works on the line, scheduled, the connections of the message,
        # the loads of the message, the status
        cases = (
            ("a new chat on an idle line", None, False, False, 2, 2, "completed"),
            ("a saved chat on an idle line", THREAD, False, False, 2, 2, "completed"),
            ("a scheduled run on an idle line", THREAD, False, True, 2, 2, "completed"),
            ("a saved chat on a line another chat works", THREAD, True, False, 1, 2, "completed"),
        )
        for label, saved, sibling, scheduled, lines, loads, status in cases:
            with self.subTest(label=label), patch.dict(server.state.tasks, clear=True):
                peers: list[SocketPeer] = []
                hold = [False]  # One load of the message gets no answer; the check and every other load does.

                def end_peers(peers=peers):
                    for peer in peers:
                        peer.stop()
                        peer.connection.shutdown(0)

                def connector(_path, peers=peers, saved=saved):
                    peer = SocketPeer(LockedConnection())
                    peer.thread_id = saved or str(uuid.uuid4())
                    answer = peer._answer

                    def serve(message):
                        method = message.get("method")
                        if hold[0] and method in ("thread/start", "thread/resume"):
                            hold[0] = False
                            peer.served.append(message)
                            return  # The request went out and its answer never comes.
                        answer(message)
                        if method == "turn/start":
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
                other = FakeSession("busy")
                earlier = 0  # The requests of the other chat, which are not of this message.
                if sibling:
                    self.assertTrue(host.join())
                    peers[0].thread_id = str(uuid.uuid4())
                    host.wake("busy", {}, [])
                    host.attach("busy", other)
                    peers[0].thread_id = saved
                    earlier = len(peers[0].served)
                if scheduled:
                    server.state.tasks["task"] = {"task_id": "task", "turns": [], "task_source": "Daily check"}
                (server.get_task_dir("task") / "codex.log").unlink(missing_ok=True)  # Only this case's log.
                hold[0] = True  # Armed only for the message, so the load of the other chat is answered.
                ended: list[dict] = []
                with patch.object(server.state, "live_codex", host):
                    runner = threading.Thread(target=lambda: ended.append(self.message(saved)), daemon=True)
                    runner.start()
                    runner.join(30)
                    self.assertFalse(runner.is_alive(), "the message ended without an answer of the line")
                task = ended[0]
                self.assertEqual(task["status"], status, task.get("error"))
                self.assertFalse(other.failed, "the exchange of another chat on the line goes on")
                self.assertEqual(len(peers), lines, "the message ran on the line it had, or on a new one")
                served = [message for peer in peers for message in peer.served][earlier:]
                asked = [message for message in served if message.get("method") in ("thread/start", "thread/resume")]
                self.assertEqual(len(asked), loads, "the load was sent once on each connection")
                self.assertEqual([message["params"].get("threadId") for message in asked], [saved] * loads)
                turns = [message["params"]["threadId"] for message in served if message.get("method") == "turn/start"]
                answering = peers[0] if sibling else peers[1]
                self.assertEqual(turns, [answering.thread_id],
                                 "one turn at most, on the chat the load that answered returned")
                log = self.log()
                self.assertIn(ON_THE_SAME_LINE if sibling else ON_A_NEW_LINE, log,
                              "the log says which of the two connections the chat was loaded on")
                self.assertNotIn(ON_A_NEW_LINE if sibling else ON_THE_SAME_LINE, log)
                self.assertEqual(self.started_alone, [], "no process beside the host")

    def test_a_load_the_shared_connection_answers_with_an_error_leaves_the_connection_alone(self) -> None:
        """A load that the connection answers is not a silent one, so the connection is not given up for it.

        The guard at message_session.load_live_chat keeps drop_line for a load that got no reply. Without it, a load
        the connection refuses on an idle line would tear a healthy connection down, unload the chats on it, and
        spend a second load on a new line, and the message would fail anyway.
        # label, the saved chat
        """
        self.stack.enter_context(patch.object(remote_host_parts, "CLOSE_SECONDS", 0.2))
        cases = (
            ("a new chat", None),
            ("a saved chat", THREAD),
        )
        for label, saved in cases:
            with self.subTest(label=label), patch.dict(server.state.tasks, clear=True):
                peers: list[SocketPeer] = []
                refused = "thread/resume" if saved else "thread/start"

                def end_peers(peers=peers):
                    for peer in peers:
                        peer.stop()
                        peer.connection.shutdown(0)

                def connector(_path, peers=peers, saved=saved, refused=refused):
                    peer = SocketPeer(LockedConnection())
                    peer.thread_id = saved or str(uuid.uuid4())
                    peer.error_replies.add(refused)  # The connection answers the load, and refuses it.
                    answer = peer._answer

                    def serve(message):
                        if message.get("method") == "turn/start":
                            peer.served.append(message)
                            return  # No turn goes out: the chat never loaded.
                        answer(message)

                    peer._answer = serve
                    peers.append(peer)
                    return peer.line

                host = build_host(connector, reply_timeout=0.5)
                self.addCleanup(end_peers)
                self.addCleanup(host.close)
                (server.get_task_dir("task") / "codex.log").unlink(missing_ok=True)  # Only this case's log.
                with patch.object(server.state, "live_codex", host), \
                        patch.object(server, "live_tool_programs", return_value=[]):
                    task = self.message(saved)
                self.assertEqual(task["status"], "failed")
                self.assertEqual(task["summary"], server.SHARED_NOT_READY, task.get("details"))
                self.assertEqual(len(peers), 1, "a connection that answers the load is not given up for it")
                served = [message for peer in peers for message in peer.served]
                self.assertEqual([message["method"] for message in served].count(refused), 1, "the load went once")
                self.assertNotIn("turn/start", [message.get("method") for message in served],
                                 "no turn was sent for a chat that did not load")
                log = self.log()
                self.assertNotIn(ON_THE_SAME_LINE, log, "the connection was neither kept nor replaced")
                self.assertNotIn(ON_A_NEW_LINE, log)
                self.assertEqual(self.started_alone, [], "no process beside the host")
