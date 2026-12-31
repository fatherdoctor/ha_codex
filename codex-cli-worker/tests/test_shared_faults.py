"""Chat outcomes when several messages use one app server."""

import json
import threading
import unittest
import uuid
from unittest.mock import patch

from test_live_exchange import LiveCodex, LiveExchangeCase, server
from test_codex_host import FakeSession
from test_shared_host import SocketPeer, build_host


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
