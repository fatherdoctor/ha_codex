"""The ingress chat and its steps show the same shared turns live and from saved history."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_shared_host import SOCKET, THREAD, SocketPeer, server

from message_run import RETRY_WARNING, exchange_failure_summary
from message_session import AppServerSession, SharedChatHost


CHAT = "shared-chat"
PAGE_ID = "1" * 32


def user_item(identity, text):
    return {"id": identity, "type": "userMessage", "content": [{"type": "text", "text": text}]}


def answer(identity, text):
    return {"id": identity, "type": "agentMessage", "phase": "final_answer", "text": text}


def command(identity):
    return {"id": identity, "type": "commandExecution", "command": "printf check", "aggregatedOutput": "check",
            "status": "completed", "exitCode": 0}


def turn(identity, *items, status="completed"):
    return {"id": identity, "status": status, "items": list(items)}


class HistoryPeer(SocketPeer):
    def __init__(self):
        self.history = []
        self.start_reply = None
        self.failed_cursor = None
        self.paused_cursor = None
        self.reading = threading.Event()
        self.release = threading.Event()
        super().__init__()

    def stop(self):
        super().stop()
        self.release.set()
        self.line.close()  # A test in which the page never joined leaves it open.
        self._serve_thread.join(timeout=5)

    def _answer(self, message):
        if message.get("method") == "turn/start" and self.start_reply is not None:
            self.served.append(message)
            self.reply(message["id"], {"turn": self.start_reply})
            return
        if message.get("method") != "thread/turns/list":
            return super()._answer(message)
        cursor = message["params"].get("cursor", "0")
        if cursor == self.paused_cursor:
            self.reading.set()
            self.release.wait(5)
        if cursor == self.failed_cursor:
            self.reply(message["id"], error={"code": -32000, "message": "History unavailable"})
            return
        offset = int(cursor)
        history = list(reversed(self.history))
        self.reply(message["id"], {"data": history[offset:offset + 1],
                                   "nextCursor": str(offset + 1) if offset + 1 < len(history) else None})


class RemoteTurnTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # The Home Assistant test plugin blocks sockets: allow the Unix socket only, the network stays blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server.store, "task_dir", return_value=root))
        self.enterContext(patch.multiple(server.paths, data_root=root, task_state_file=root / "task_index.json"))
        page = {"turn_id": PAGE_ID, "message": "Page message", "summary": "Page answer",
                "status": "completed", "created_at": "2026-01-01T00:00:00+00:00"}
        task = {"task_id": CHAT, "session_id": THREAD, "current_turn_id": PAGE_ID,
                "status": "completed", "turns": [page], "prompt": page["message"]}
        tasks = {CHAT: task}
        active = set()
        self.enterContext(patch.multiple(server.store, tasks=tasks, active_runners=active))
        self.enterContext(patch.multiple(server.state, tasks=tasks, message_queue=[],
                                         active_task_runners=active, running_processes={}, task_activity={},
                                         shared_handoff=""))
        self.enterContext(patch.multiple(server.shared_chat_turns, observed={}, pending=set(), refresh_again=set(), retries=set()))
        self.enterContext(patch.object(server, "remote_control_allowed", return_value=True))
        self.enterContext(patch.object(server, "save_message_queue"))
        self.enterContext(patch.object(server, "save_task_index"))
        self.enterContext(patch.object(server, "session_available", return_value=True))
        self.enterContext(patch.object(server, "check_host_restart"))
        self.enterContext(patch.object(server, "store_uploads", return_value=[]))
        self.launch = self.enterContext(patch.object(server, "start_background_task"))
        self.addCleanup(self.join_threads, frozenset(threading.enumerate()))  # Runs after the peer and the host stopped.
        self.peer = HistoryPeer()
        self.addCleanup(self.peer.stop)
        self.host = SharedChatHost(
            SOCKET, connector=lambda path: self.peer.line, args=lambda: [], env=lambda: {},
            fingerprint_rows=lambda: {}, session_file=lambda thread_id: None, redact=lambda text: text,
            log=lambda line: None, enabled=lambda: True, lock=server.state.lock, reply_timeout=2,
            observe=server.shared_chat_turns.notice, identify=server.shared_chat_turns.identify,
        )
        self.addCleanup(self.host.close)
        self.enterContext(patch.object(server.state, "live_codex", self.host))
        self.enterContext(patch.object(server.shared_chat_turns, "tool_programs", return_value=[]))
        self.saved_file = root / "task.json"
        self.client = server.app.test_client()
        self.ingress = {"headers": {"X-Ingress-Path": "/preview"},
                        "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}

    @staticmethod
    def join_threads(before):
        """The test harness refuses a thread that outlives its test."""
        for thread in frozenset(threading.enumerate()) - before:
            thread.join(5)

    def get(self):
        response = self.client.get(f"/tasks/{CHAT}", **self.ingress)
        self.assertEqual(response.status_code, 200)
        return response.get_json()["task"]

    def until(self, check):
        limit = time.monotonic() + 4
        while time.monotonic() < limit:
            result = check()
            if result:
                return result
            time.sleep(0.01)
        self.fail("The shared chat did not reach the expected state")

    def notices(self, identity, method, **params):
        self.peer.notice(method, {"threadId": THREAD, "turnId": identity, **params})

    def find_shared(self, *, status=None):
        return next((record for record in self.get()["turns"] if record.get("shared_source")
                     and (status is None or record["status"] == status)), None)

    def test_live_reload_and_repeated_items(self):
        self.get()
        self.until(lambda: self.get().get("shared_live") and not self.get().get("shared_history_gap"))
        self.peer.thread_status = "active"
        self.notices("remote", "turn/started", turn=turn("remote", status="inProgress"))
        message = user_item("input", "Remote message")
        step = command("step")
        reply = answer("answer", "Remote answer")
        for method, item in (("item/completed", message), ("item/completed", message),
                             ("item/started", {**step, "status": "inProgress"})):
            self.notices("remote", method, item=item)
        live = self.until(lambda: (record if (record := self.find_shared(status="running"))
                                   and record.get("shared_steps") == 1 else None))
        self.peer.history = [turn("remote", message, step, reply)]
        self.peer.thread_status = "idle"
        self.notices("remote", "item/completed", item=step)
        self.notices("remote", "item/completed", item=reply)
        self.notices("remote", "turn/completed", turn=self.peer.history[0])
        ended = self.until(lambda: self.find_shared(status="completed"))
        self.assertEqual(ended["turn_id"], live["turn_id"])
        for source in ("open", "saved"):
            with self.subTest(source=source):
                if source == "saved":
                    with server.state.lock:
                        server.state.tasks[CHAT] = json.loads(self.saved_file.read_text())
                record = self.find_shared(status="completed")
                self.assertEqual([entry["text"] for entry in record["shared_inputs"]], ["Remote message"])
                self.assertEqual(record["summary"], "Remote answer")
                response = self.client.get(f"/tasks/{CHAT}/activity?turn={record['turn_id']}", **self.ingress)
                self.assertEqual(response.status_code, 200)
                steps = response.get_json()["steps"]
                self.assertEqual([(step["kind"], step["output"]) for step in steps], [("command", "check")])
                self.assertEqual(self.get()["current_turn_id"], PAGE_ID)

    def test_paginated_retry_keeps_live_turn_and_ambiguous_old_turns_separate(self):
        self.peer.history = [
            turn(identity, user_item(identity + "-input", "Page message"), answer(identity + "-reply", "Page answer"))
            for identity in ("first", "second")
        ]
        self.peer.paused_cursor = self.peer.failed_cursor = "1"
        self.get()
        self.assertTrue(self.peer.reading.wait(4))
        newest = turn("newest", user_item("new-input", "While reading"), answer("new-answer", "New answer"))
        self.notices("newest", "turn/completed", turn=newest)
        self.until(lambda: self.find_shared(status="completed"))
        self.peer.release.set()
        self.until(lambda: self.get().get("shared_history_gap"))
        self.assertEqual([record["summary"] for record in self.get()["turns"]], ["Page answer", "New answer"])
        self.peer.history.append(newest)
        self.peer.paused_cursor = self.peer.failed_cursor = None
        rows = self.until(lambda: (records if len(records := self.get()["turns"]) == 4 else None))
        self.assertEqual([record["summary"] for record in rows], ["Page answer"] * 3 + ["New answer"])
        self.assertEqual([record.get("shared_source") for record in rows[:3]],
                         [None, "unattributed", "unattributed"])

    def test_display_inputs_joined_to_the_page_turn(self):
        sent = user_item("ours", "Page message")
        joined = user_item("other", "Additional input")
        self.peer.history = [turn("page", sent, joined, answer("answer", "The answer"))]
        server.shared_chat_turns.identify(CHAT, turn("page", sent), sent["content"])
        self.get()
        self.until(lambda: self.get()["turns"][0].get("shared_inputs"))
        self.notices("page", "item/completed", item=joined)
        rows = self.get()["turns"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["message"], "Page message")
        self.assertEqual([entry["text"] for entry in rows[0]["shared_inputs"]], ["Additional input"])

    def test_page_turn_that_was_cut_off_shows_the_answer_of_the_host(self):
        sent = user_item("ours", "Page message")
        server.shared_chat_turns.identify(CHAT, turn("page", sent), sent["content"])
        self.peer.history = [turn("page", sent, answer("answer", "Finished on the host"))]
        self.until(lambda: "page" in (self.get() and server.state.tasks[CHAT].get("shared_turns") or {}))
        for summary, status, shown in (
            ("The Codex exchange could not finish.", "completed", "Finished on the host"),
            (exchange_failure_summary(RuntimeError(RETRY_WARNING)), "completed", "Finished on the host"),
            ("Worker restarted while this task was active.", "completed", "Finished on the host"),
            ("Codex reported a failure.", "failed", "Codex reported a failure."),
        ):
            with self.subTest(summary=summary):
                with server.state.lock:
                    server.state.tasks[CHAT]["turns"][0].update(status="failed", summary=summary)
                record, = self.get()["turns"]
                self.assertEqual((record["status"], record["summary"]), (status, shown))
                self.assertEqual(record["message"], "Page message")

    def test_queue_starts_once_after_foreign_completion(self):
        self.peer.thread_status = "active"
        self.peer.history = [turn("remote", user_item("remote-input", "Phone message"), status="inProgress")]
        response = self.client.post(f"/tasks/{CHAT}/continue", json={"message": "Queued message"}, **self.ingress)
        self.assertEqual(response.status_code, 202)
        self.until(lambda: self.find_shared(status="running"))
        self.launch.assert_not_called()
        self.assertEqual(self.get()["queued_message"]["message"], "Queued message")
        self.peer.thread_status = "idle"
        self.peer.history[0]["status"] = "completed"
        for _ in range(2):
            self.notices("remote", "turn/completed", turn=self.peer.history[0])
        self.until(lambda: self.launch.called)
        self.assertIsNone(self.get()["queued_message"])
        self.assertEqual([row["message"] for row in self.get()["turns"] if row["message"]],
                         ["Page message", "Queued message"])
        self.launch.assert_called_once()

    def test_a_page_on_its_own_process_sends_at_once(self):
        with patch.object(server.state, "live_codex", server.make_live_codex(local_only=True)):
            response = self.client.post(f"/tasks/{CHAT}/continue", json={"message": "Next message"}, **self.ingress)
        self.assertEqual(response.status_code, 200)
        self.launch.assert_called_once()

    def test_the_task_list_leaves_out_the_shared_history(self):
        self.peer.history = [turn("remote", user_item("input", "Phone message"))]
        self.until(lambda: self.find_shared(status="completed"))
        listed = self.client.get("/tasks", **self.ingress).get_json()["tasks"][0]
        self.assertNotIn("shared_turns", listed)
        self.assertNotIn("shared_history_ids", listed)

    def test_reconnect_resolves_running_turn_with_the_same_steps_and_identity(self):
        self.peer.thread_status = "active"
        message = user_item("input", "Still working")
        self.peer.history = [turn("remote", message, status="inProgress")]
        live = self.until(lambda: self.find_shared(status="running"))
        previous = self.peer
        self.peer = HistoryPeer()
        self.addCleanup(self.peer.stop)
        self.peer.history = [turn("remote", message, command("step"), answer("answer", "Finished while offline"))]
        previous.end()
        ended = self.until(lambda: self.find_shared(status="completed"))
        self.assertEqual(ended["turn_id"], live["turn_id"])
        self.assertEqual(ended["summary"], "Finished while offline")
        self.assertEqual(ended["shared_steps"], 1)

    def test_held_page_message_keeps_its_place_when_a_remote_turn_follows(self):
        page = user_item("page-input", "Page message")
        server.shared_chat_turns.identify(CHAT, turn("page", page), page["content"])
        self.peer.history = [turn("page", page), turn("remote", user_item("other", "Phone message"))]
        self.until(lambda: self.find_shared(status="completed"))
        self.assertEqual(self.get()["turns"][-1]["shared_inputs"][0]["text"], "Phone message")
        server.send_held_message(CHAT)
        self.launch.assert_called_once_with(CHAT, "Page message", session_id=THREAD, reply="Page message")
        self.assertTrue(any(row.get("shared_inputs") for row in self.get()["turns"]))

    def test_running_page_turn_shows_its_message_once(self):
        self.until(lambda: self.get().get("shared_live"))
        page = user_item("ours", "Page message")
        session = AppServerSession(
            self.host.process.stdin, lock=server.state.lock, thread_params={"threadId": THREAD},
            turn_params={"input": page["content"]}, on_event=lambda event: None,
            on_approvals=lambda approvals: None, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text, owns_connection=False, helper_chat=CHAT,
        )
        self.host.attach(CHAT, session)
        self.peer.start_reply = turn("page", status="inProgress")
        self.host.start_page_exchange(session)
        self.until(lambda: server.state.tasks[CHAT]["turns"][0].get("codex_turn_id") == "page")
        self.notices("page", "item/completed", item=page)
        self.until(lambda: server.state.tasks[CHAT]["turns"][0].get("codex_input_id") == "ours")
        rows = self.get()["turns"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("shared_inputs", []), [])
        self.host.detach(CHAT)

    def test_remote_steps_hide_the_value_after_a_password_label(self):
        label = "pass" + "word"
        self.until(lambda: self.get().get("shared_live"))
        self.notices("remote", "item/completed", item={
            **command("step"), "command": f"tool --{label} value", "aggregatedOutput": f"{label}: value"})
        record = self.until(lambda: self.find_shared(status="running"))
        response = self.client.get(f"/tasks/{CHAT}/activity?turn={record['turn_id']}", **self.ingress)
        self.assertEqual([(step["text"], step["output"]) for step in response.get_json()["steps"]],
                         [(f"tool --{label} [redacted]", f"{label}: [redacted]")])

    def test_running_compact_of_the_page_is_not_shown_as_a_remote_turn(self):
        self.until(lambda: self.get().get("shared_live"))
        session = AppServerSession(
            self.host.process.stdin, lock=server.state.lock, thread_params={"threadId": THREAD}, turn_params={},
            command="compact", on_event=lambda event: None, on_approvals=lambda approvals: None,
            on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text, owns_connection=False,
            helper_chat=CHAT,
        )
        self.host.attach(CHAT, session)
        self.host.start_page_exchange(session)
        self.notices("short", "turn/started", turn=turn("short", status="inProgress"))
        self.until(lambda: "short" in (server.state.tasks[CHAT].get("shared_turns") or {}))
        self.assertEqual([row["turn_id"] for row in self.get()["turns"]], [PAGE_ID])
        self.host.detach(CHAT)

    def test_late_send_joins_the_existing_turn_without_a_second_exchange(self):
        self.until(lambda: self.get().get("shared_live"))
        phone = user_item("phone", "Phone starts first")
        page = user_item("page", "Page message")
        session = AppServerSession(
            self.host.process.stdin, lock=server.state.lock, thread_params={"threadId": THREAD},
            turn_params={"input": page["content"]}, on_event=lambda event: None,
            on_approvals=lambda approvals: None,
            on_final=lambda text: self.fail("The phone turn ended the page exchange"),
            is_active=lambda: True, redact=lambda text: text, owns_connection=False,
            helper_chat=CHAT,
        )
        self.host.attach(CHAT, session)
        self.peer.thread_status = "active"
        self.notices("remote", "turn/started", turn=turn("remote", phone, status="inProgress"))
        self.until(lambda: self.find_shared(status="running"))
        self.peer.start_reply = turn("remote", status="inProgress")  # The start reply names no items.
        self.host.start_page_exchange(session)
        self.assertTrue(session.finished.wait(4))
        self.host.detach(CHAT)
        self.notices("remote", "item/completed", item=page)
        self.until(lambda: server.state.tasks[CHAT]["turns"][0].get("codex_input_id") == "page")
        rows = self.get()["turns"]
        self.assertEqual(len(rows), 1)
        self.assertEqual([item["text"] for item in rows[0]["shared_inputs"]],
                         ["Phone starts first", "Page message"])
        self.assertEqual(sum(request.get("method") == "turn/start" for request in self.peer.served), 1)
        self.assertFalse(any(request.get("method") == "turn/interrupt" for request in self.peer.served))
