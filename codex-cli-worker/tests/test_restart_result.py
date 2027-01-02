"""After a restart during a turn of the Remote Control host, the result event and the chat say the same."""
from __future__ import annotations

import json
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import test_app_turns as shared  # As a module: its own tests are not collected here a second time.

import message_stop

server = shared.server
CHAT = shared.CHAT
HOST_ANSWER = "Finished on the host"
SAVED_AT = "2026-03-04T04:05:06+00:00"


class RestartResultTests(unittest.TestCase):
    """The worker starts again with a saved turn that was running on the host."""

    join_threads = staticmethod(shared.RemoteTurnTests.join_threads)
    get = shared.RemoteTurnTests.get
    until = shared.RemoteTurnTests.until

    def setUp(self):
        """Use the host and the chat page of the shared chat tests, with saved chats that a start can load."""
        shared.RemoteTurnTests.setUp(self)
        self.chats = self.saved_file.parent / "chats"
        self.enterContext(patch.object(server.store, "root", lambda: self.chats))
        self.enterContext(patch.object(server.store, "task_dir", lambda task_id: self.chats / task_id))
        self.enterContext(patch.object(message_stop, "LOST_TURN_POLL_SECONDS", 0.02))
        self.events = []
        self.enterContext(patch.object(
            server, "fire_ha_event", side_effect=lambda _name, data: (self.events.append(data), (True, ""))[1]))

    def save_running_turn(self, codex_id):
        """Save the chat as a worker leaves it that stops while the host runs the turn."""
        turn = {"turn_id": shared.PAGE_ID, "message": "Page message", "status": "running", "created_at": SAVED_AT,
                "codex_turn_id": codex_id, "codex_input_id": "ours"}
        task = {"task_id": CHAT, "session_id": shared.THREAD, "status": "running", "prompt": "Page message",
                "current_turn_id": shared.PAGE_ID, "updated_at": SAVED_AT, "turns": [turn]}
        folder = self.chats / CHAT
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "task.json").write_text(json.dumps(task), encoding="utf-8")

    def load(self):
        """Load the saved chats as a start does; return the tasks it found cut off."""
        with server.state.lock:
            server.state.tasks.clear()
            return server.load_task_index()

    def wait_for_events(self):
        """Wait until every result event of this start went out."""
        for thread in threading.enumerate():
            if thread.name in ("lost-turns", "start-events"):
                thread.join(10)
                self.assertFalse(thread.is_alive(), "a result event still waits")

    def host_row(self, codex_id):
        """The saved copy of the host's turn, or an empty one while the worker has not read it."""
        with server.state.lock:
            return dict((server.state.tasks[CHAT].get("shared_turns") or {}).get(codex_id) or {})

    def test_the_event_and_the_chat_give_the_same_result(self):
        """Each row is one restart: what the host says of the turn, and the one result both must give.

        With Remote Control off, or a host that does not come back, the event cannot wait for ever. The host then
        shows its answer after the event went out, and the chat must stay with what the automation was told.
        """
        # name, the host during the start, its turn at the start, its turn later, starts, the result
        rows = (
            ("finishes after the restart", "up", "inProgress", "completed", 1, "completed"),
            ("finished while the app was away", "up", "completed", "completed", 1, "completed"),
            ("a second restart while the event waits", "up", "completed", "completed", 2, "completed"),
            ("the turn was stopped", "up", "interrupted", "interrupted", 1, "failed"),
            ("Remote Control is off", "off", "completed", "completed", 1, "failed"),
            ("the host does not come back", "gone", "completed", "completed", 1, "failed"),
        )
        for number, (name, host, at_start, later, starts, expected) in enumerate(rows):
            with self.subTest(name):
                self.until(lambda: not server.shared_chat_turns.pending)  # No read of the row before is under way.
                self.events.clear()
                codex_id = f"page-{number}"
                items = (shared.user_item("ours", "Page message"), shared.answer("answer", HOST_ANSWER))
                self.peer.history = [shared.turn(codex_id, *(items[:1] if at_start == "inProgress" else items),
                                                 status=at_start)]
                self.save_running_turn(codex_id)
                with ExitStack() as stack:
                    if host == "off":
                        stack.enter_context(patch.object(server, "remote_control_allowed", return_value=False))
                    if host == "gone":
                        stack.enter_context(patch.object(
                            server.state, "live_codex", server.make_live_codex(local_only=True)))
                        stack.enter_context(patch.object(message_stop, "LOST_TURN_SILENT_SECONDS", 0))
                    for _ in range(starts):
                        interrupted = self.load()
                    server.report_interrupted_tasks(interrupted)
                    if at_start == "inProgress":
                        self.until(lambda: self.host_row(codex_id).get("status") == "running")
                        self.assertEqual(self.events, [], "the host still works, so there is no result yet")
                        self.peer.history = [shared.turn(codex_id, *items, status=later)]
                    self.wait_for_events()
                # The page reads the host's turn now at the latest, also when the event did not wait for it.
                self.until(lambda: self.get() and self.host_row(codex_id).get("status") not in (None, "running"))
                event, = self.events
                chat = self.get()
                turn, = chat["turns"]
                self.assertEqual((event["turn_id"], event["status"]), (shared.PAGE_ID, expected))
                self.assertEqual((turn["status"], turn["summary"], turn["completed_at"]),
                                 (event["status"], event["summary"], event["completed_at"]))
                self.assertEqual(chat["status"], expected)
                self.assertEqual(event["summary"] == HOST_ANSWER, expected == "completed")

                self.until(lambda: not server.shared_chat_turns.pending)
                server.report_interrupted_tasks(self.load())
                self.wait_for_events()
                self.assertEqual(len(self.events), 1, "the next start must not send the event again")
                turn, = self.get()["turns"]
                self.assertEqual((turn["status"], turn["summary"]), (event["status"], event["summary"]))


if __name__ == "__main__":
    unittest.main()
