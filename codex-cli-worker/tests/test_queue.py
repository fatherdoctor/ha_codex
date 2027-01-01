"""Messages sent while another chat is working wait in a queue and start in order."""
from __future__ import annotations

import base64
import copy
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from app_folders import isolated_app_folders
from test_server import server
from chat_stores import own_runners
import worker_constants
from approvals import STEER_NO_ANSWER

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()


class QueueCase:
    """The setup the queue cases share: a worker of its own and the ways to start, finish and queue messages.

    It holds no test of its own, so no test runs from it, and none runs twice.
    """

    def setUp(self):
        """Give each test an empty worker with temporary storage and no real runs or events."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))  # the interaction log and others
        # These tests are about one chat at a time; test_parallel_chats.py has the cases with two.
        self.stack.enter_context(patch.dict(server.state.default_options, {"simultaneous_chats": 1}))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name, value in (("running_processes", {}), ("message_queue", [])):
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.events = []
        self.stack.enter_context(patch.object(
            server, "fire_ha_event", side_effect=lambda _type, data: (self.events.append(data), (True, ""))[1]))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.runner = self.stack.enter_context(patch.object(server, "start_background_task"))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.paths.codex_home / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True)
        self.session_file = session_dir / f"rollout-2026-09-20T01-00-00-{self.session_id}.jsonl"
        self.session_file.write_text("{}\n")

    def post(self, path, body):
        """Send an authenticated JSON request to the worker."""
        return self.client.post(path, json=body, headers=self.headers)

    def get(self, path):
        """Return the parsed body of an authenticated GET request."""
        return self.client.get(path, headers=self.headers).json

    def create(self, message="Review my automation"):
        """Start a chat directly; it stays active until finish() is called."""
        response = self.post("/tasks", {"prompt": message})
        self.assertEqual(response.status_code, 200)
        return response.json["task_id"]

    def finish(self, task_id, status="completed"):
        """End a run the way the background runner does, which starts the next queued message."""
        server.update_task(task_id, status=status, session_id=self.session_id, summary="Done", completed_at=server.utc_now())
        server.state.active_task_runners.discard(task_id)
        server.start_next_queued()

    def restart(self):
        """Drop what the worker holds in memory and load the stored chats and queue again."""
        self.runner.reset_mock()
        server.state.tasks.clear()
        server.state.active_task_runners.clear()
        server.state.message_queue.clear()
        server.load_task_index()
        server.load_message_queue()

    def queue_chat(self, message, **extra):
        """Send a new chat that has to wait and return the accepted response."""
        response = self.post("/tasks", {"prompt": message, "queue": True, **extra})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json["status"], "in_queue")
        return response.json


class QueueTests(QueueCase, unittest.TestCase):
    """The message queue: waiting, starting in order, editing, removing, and surviving a restart."""

    def test_new_chats_wait_in_order_and_start_when_the_running_chat_finishes(self):
        """New chats sent behind a running one are listed in order and start one by one."""
        running = self.create()
        first = self.queue_chat("First queued chat")
        second = self.queue_chat("Second queued chat")
        self.assertEqual([first["position"], second["position"]], [1, 2])
        self.assertEqual(first["active_task_id"], running)
        # Nothing ran and no chat was created for them yet.
        self.assertEqual(list(server.state.tasks), [running])
        self.runner.assert_called_once()
        # A request that does not ask to wait is still refused.
        self.assertEqual(self.post("/tasks", {"prompt": "No waiting"}).status_code, 409)
        listing = self.get("/tasks?summary=true")
        self.assertEqual(listing["active_task_id"], running)
        self.assertEqual([item["task_id"] for item in listing["queue"]], [first["task_id"], second["task_id"]])
        self.assertEqual([item["position"] for item in listing["queue"]], [1, 2])
        self.assertEqual(len(listing["tasks"]), 1)
        self.assertEqual(self.get("/queue")["queue"], listing["queue"])
        self.assertEqual(self.get("/status")["queued_message_count"], 2)
        waiting = self.get(f"/tasks/{first['task_id']}")["task"]
        self.assertEqual(waiting["status"], "in_queue")
        self.assertEqual(waiting["title"], "First queued chat")
        self.assertEqual(waiting["turns"], [])
        self.assertFalse(waiting["can_continue"])
        self.assertEqual(waiting["queued_message"]["message"], "First queued chat")
        self.assertEqual(waiting["queued_message"]["queue_id"], first["queue_id"])

        self.finish(running)
        self.runner.assert_called_with(first["task_id"], "First queued chat")
        started = server.state.tasks[first["task_id"]]
        self.assertEqual(started["status"], "queued")
        self.assertEqual(started["title"], "First queued chat")
        self.assertEqual([turn["message"] for turn in started["turns"]], ["First queued chat"])
        self.assertEqual(started["turns"][0]["execution_settings"], server.resolve_chat_settings(server.DEFAULT_CHAT_SETTINGS, server.read_options()))
        self.assertIsNone(self.get(f"/tasks/{first['task_id']}")["task"]["queued_message"])
        self.assertEqual([item["task_id"] for item in self.get("/queue")["queue"]], [second["task_id"]])
        self.assertEqual(self.get("/queue")["queue"][0]["position"], 1)
        self.assertNotIn(second["task_id"], server.state.tasks)

        self.finish(first["task_id"])
        self.runner.assert_called_with(second["task_id"], "Second queued chat")
        self.assertEqual(self.get("/queue")["queue"], [])
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])

    def test_queue_request_starts_at_once_when_nothing_is_running(self):
        """Asking to queue changes nothing when the worker is idle."""
        response = self.post("/tasks", {"prompt": "Idle worker", "queue": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "queued")
        self.assertEqual(server.state.message_queue, [])
        self.assertFalse(server.paths.message_queue_file.exists())
        self.finish(response.json["task_id"])
        response = self.post(f"/tasks/{response.json['task_id']}/continue", {"message": "More", "queue": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.state.message_queue, [])

    def test_follow_up_waits_without_touching_the_chat_then_continues_it(self):
        """A queued follow-up leaves its saved chat as it was until the message starts."""
        chat = self.create("Original request")
        self.finish(chat)
        running = self.create("Busy chat")
        before = copy.deepcopy(server.state.tasks[chat])
        settings = {"model": "gpt-6-astra", "reasoning_effort": "max"}
        # Plain requests keep failing.
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": "More"}).status_code, 409)
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": "More", "queue": True, "chat_settings": {"model": "invented"}}).status_code, 400)
        self.assertEqual(server.state.message_queue, [])
        response = self.post(f"/tasks/{chat}/continue", {"message": "Apply it", "queue": True, "chat_settings": settings})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json["task_id"], chat)
        self.assertEqual(server.state.tasks[chat], before)
        # One waiting message per chat, and its settings stay as sent.
        duplicate = self.post(f"/tasks/{chat}/continue", {"message": "Again", "queue": True})
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn("already has a message in the queue", duplicate.json["error"])
        self.assertEqual(self.post(f"/tasks/{chat}/settings", {"chat_settings": {}}).status_code, 409)
        task = self.get(f"/tasks/{chat}")["task"]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["queued_message"]["message"], "Apply it")
        self.assertFalse(task["queued_message"]["new_chat"])
        self.assertEqual(len(task["turns"]), 1)

        self.finish(running)
        self.runner.assert_called_with(chat, "Original request", session_id=self.session_id, reply="Apply it")
        continued = server.state.tasks[chat]
        self.assertEqual(continued["status"], "queued")
        self.assertEqual(continued["chat_settings"], {**settings, "fast": None})
        self.assertEqual([turn["message"] for turn in continued["turns"]], ["Original request", "Apply it"])
        self.assertEqual(continued["turns"][0], before["turns"][0])
        self.assertEqual(continued["turns"][1]["execution_settings"], {**settings, "fast": False})
        self.assertEqual(server.state.message_queue, [])

    def test_the_chat_that_works_takes_one_message_and_its_ending_decides(self):
        """A chat that works keeps one message for later; how its turn ends says whether the message goes out."""
        settings = {"model": "gpt-6-astra", "reasoning_effort": "max", "fast": None}
        body = {"message": "Next thought", "queue": True, "chat_settings": settings, "permission_mode": "read-only",
                "attachments": [{"name": "shot.png", "data": PNG}]}

        def waiting():
            return [entry["message"] for entry in server.state.message_queue]

        for ending in ("completed", "failed", "stop", "question", "second message", "no queue", "restart"):
            with self.subTest(ending):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                chat = self.create("First request")
                path = f"/tasks/{chat}/continue"
                before = copy.deepcopy(server.state.tasks[chat])
                if ending == "no queue":
                    self.assertEqual(self.post(path, {**body, "queue": False}).status_code, 409)
                    self.assertEqual(waiting(), [])
                    continue
                # The new chat has no session yet, and the turn that runs keeps its own settings.
                self.assertEqual(self.post(path, body).status_code, 202)
                self.assertEqual(server.state.tasks[chat], before)
                files = server.upload_dir(chat, server.state.message_queue[0]["turn_id"])
                self.assertTrue(files.exists())
                self.runner.reset_mock()

                if ending == "second message":
                    self.assertEqual(self.post(path, {**body, "message": "Another"}).status_code, 409)
                    self.assertEqual(waiting(), ["Next thought"])
                    continue
                if ending == "restart":
                    self.restart()
                    self.assertEqual(waiting(), ["Next thought"])
                    server.start_next_queued()
                    self.assertEqual(waiting(), [])
                    continue
                if ending == "stop":
                    stopped = self.post(f"/tasks/{chat}/cancel", {})
                    self.assertEqual((stopped.status_code, stopped.json["returned_message"]), (200, "Next thought"))
                    server.start_next_queued(release=chat)
                    self.runner.assert_not_called()
                    self.assertEqual(len(server.state.tasks[chat]["turns"]), 1)
                    self.assertEqual(waiting(), [])
                    self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])
                    self.assertFalse(files.exists())
                    continue
                if ending == "question":
                    other = self.queue_chat("Other chat")["task_id"]
                    self.finish(chat, "waiting_for_input")
                    self.runner.assert_called_once_with(other, "Other chat")
                    # The answer waits for the other chat and still goes ahead of the older message.
                    answer = {"reply": "Yes", "queue": True}
                    self.assertEqual(self.post(f"/tasks/{chat}/reply", answer).status_code, 202)
                    self.assertEqual(self.post(f"/tasks/{chat}/reply", answer).status_code, 409)
                    self.finish(other)
                    self.runner.assert_called_with(chat, "First request", session_id=self.session_id, reply="Yes")
                    # A second question holds the message again; with nothing running, the answer starts at once.
                    self.finish(chat, "waiting_for_input")
                    self.assertEqual(waiting(), ["Next thought"])
                    self.assertEqual(self.post(f"/tasks/{chat}/reply", answer).status_code, 200)
                self.finish(chat, "failed" if ending == "failed" else "completed")
                self.runner.assert_called_with(chat, "First request", session_id=self.session_id, reply="Next thought")
                self.assertEqual(waiting(), [])
                turn = server.state.tasks[chat]["turns"][-1]
                self.assertEqual((turn["message"], turn["permission_mode"]), ("Next thought", "read-only"))
                self.assertEqual(turn["execution_settings"], {**settings, "fast": False})
                self.assertEqual(server.state.tasks[chat]["chat_settings"], settings)

    def test_waiting_message_can_be_edited_and_removed(self):
        """A waiting message can be reworded or removed, and only the final text runs."""
        running = self.create()
        queued = self.queue_chat("Frist draft")
        path = f"/queue/{queued['queue_id']}"
        for body in ([], {}, {"message": " "}, {"message": 5}):
            self.assertEqual(self.post(path, body).status_code, 400)
        self.assertEqual(self.post("/queue/missing", {"message": "Text"}).status_code, 404)
        self.assertEqual(self.client.post(path, json={"message": "Text"}).status_code, 401)
        self.assertEqual(self.client.delete(path).status_code, 401)
        self.assertEqual(self.client.get("/queue").status_code, 401)
        response = self.post(path, {"message": "  First draft, corrected  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["queued_message"]["message"], "First draft, corrected")
        # A chat named after its message is renamed with it.
        self.assertEqual(response.json["queued_message"]["title"], "First draft, corrected")
        self.assertEqual(self.get(f"/tasks/{queued['task_id']}")["task"]["title"], "First draft, corrected")
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))[0]["message"], "First draft, corrected")
        named = self.queue_chat("Message", title="Chosen title")
        self.assertEqual(self.post(f"/queue/{named['queue_id']}", {"message": "Other"}).json["queued_message"]["title"], "Chosen title")
        with patch.object(server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
            self.assertEqual(self.post(path, {"message": "Lost"}).status_code, 500)
            self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 500)
        self.assertEqual(server.state.message_queue[0]["message"], "First draft, corrected")

        response = self.client.delete(f"/queue/{named['queue_id']}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "queue_id": named["queue_id"], "task_id": named["task_id"], "deleted": True})
        self.assertEqual(self.client.delete(f"/queue/{named['queue_id']}", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/tasks/{named['task_id']}", headers=self.headers).status_code, 404)
        self.finish(running)
        # The edited text is what runs, and the removed message never does.
        self.runner.assert_called_with(queued["task_id"], "First draft, corrected")
        self.assertEqual(server.state.tasks[queued["task_id"]]["prompt"], "First draft, corrected")
        self.assertNotIn(named["task_id"], server.state.tasks)
        gone = self.post(path, {"message": "Too late"})
        self.assertEqual(gone.status_code, 404)
        self.assertIn("already started", gone.json["error"])

    def test_attached_images_wait_with_the_message(self):
        """Images are served while their message waits, removed with it, and kept when it starts."""
        running = self.create()
        kept = self.queue_chat("Look at this", attachments=[{"name": "shot.png", "data": PNG}])
        dropped = self.queue_chat("And this", attachments=[{"name": "other.png", "data": PNG}])
        self.assertEqual(self.post("/tasks", {"prompt": "Bad", "queue": True, "attachments": [{"data": "!"}]}).status_code, 400)
        self.assertEqual(len(server.state.message_queue), 2)
        entry = self.get(f"/tasks/{kept['task_id']}")["task"]["queued_message"]
        attachment = entry["prompt_attachments"][0]
        self.assertEqual(attachment["name"], "shot.png")
        url = f"/tasks/{kept['task_id']}/attachments/{attachment['attachment_id']}"
        self.assertEqual(self.client.get(url).status_code, 401)
        with self.client.get(url, headers=self.headers) as served:
            self.assertEqual(served.status_code, 200)
            self.assertEqual(served.mimetype, "image/png")
        dropped_dir = server.paths.attachments_root / dropped["task_id"]
        self.assertTrue(dropped_dir.exists())
        self.assertEqual(self.client.delete(f"/queue/{dropped['queue_id']}", headers=self.headers).status_code, 200)
        self.assertFalse(dropped_dir.exists())
        self.finish(running)
        turn = server.state.tasks[kept["task_id"]]["turns"][0]
        self.assertEqual(turn["turn_id"], entry["turn_id"])
        self.assertEqual(turn["prompt_attachments"], entry["prompt_attachments"])
        self.assertEqual(len(server.prompt_attachment_paths(kept["task_id"], turn)), 1)
        with self.client.get(url, headers=self.headers) as served:
            self.assertEqual(served.status_code, 200)

    def test_send_now_at_restart(self):
        """Stop with three chats in different delivery states and restore their messages in order."""
        self.enterContext(patch.dict(server.state.default_options, {"simultaneous_chats": 3}))
        self.enterContext(patch.dict(server.state.approval_sessions))
        entered = threading.Event()
        release = threading.Event()

        def answer(text, on_late=None):
            if text == "reserved":
                entered.set()
                release.wait(5)
            return {"error": {"message": STEER_NO_ANSWER if text != "refused" else "Turn ended"}}

        cases = [
            ("unconfirmed", False, "unconfirmed"),
            ("refused", True, None),
            ("reserved", False, "unconfirmed"),
        ]
        chats = {state: self.create() for state, _, _ in cases}
        for state, chat in chats.items():
            server.update_task(chat, status="running", session_id=self.session_id)
            turn = server.state.tasks[chat]["current_turn_id"]
            session = Mock()
            session.steer.side_effect = answer
            server.state.approval_sessions[chat] = session
            queued = self.post(f"/tasks/{chat}/continue", {"message": state, "queue": True})
            self.assertEqual(queued.status_code, 202)
            body = {"turn_id": turn, "submission_id": state, "queue_id": queued.json["queue_id"], "revision": 0}
            path = f"/tasks/{chat}/steer"
            if state == "reserved":
                sender = threading.Thread(target=self.post, args=(path, body))
                sender.start()
                self.addCleanup(sender.join, 5)
                self.addCleanup(release.set)
                self.assertTrue(entered.wait(5))
            else:
                self.assertEqual(self.post(path, body).json["state"], state)

        saved = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        self.assertEqual([item["message"] for item in saved], [name for name, visible, _ in cases if visible])
        self.restart()
        restored = self.get("/queue")["queue"]
        self.assertEqual([(item["message"], item.get("steer", {}).get("state")) for item in restored],
                         [(name, outcome) for name, _, outcome in cases])
        server.start_next_queued()
        self.runner.assert_called_once_with(chats["refused"], "Review my automation", session_id=self.session_id,
                                            reply="refused")

    def test_queue_survives_a_restart_and_resumes(self):
        """Waiting messages are restored after a restart, without stale or malformed entries."""
        chat = self.create("Saved chat")
        self.finish(chat)
        running = self.create("Interrupted")
        new_chat = self.queue_chat("Waiting new chat")
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": "Waiting follow-up", "queue": True}).status_code, 202)
        stored = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        # Entries that no longer make sense are skipped: a chat that was deleted,
        # a new chat that already exists, a turn that already started, ids that
        # are not ones the worker generates, and junk.
        stored += [
            {**stored[1], "queue_id": "a" * 32, "task_id": "deleted-chat"},
            {**stored[0], "queue_id": "b" * 32, "task_id": chat},
            {**stored[1], "queue_id": "c" * 32, "turn_id": server.state.tasks[chat]["turns"][0]["turn_id"]},
            {**stored[0], "queue_id": "e" * 32, "task_id": "../outside"},
            {**stored[0], "queue_id": "f" * 32, "task_id": "another-new-chat", "turn_id": "../.."},
            {"queue_id": "d" * 32}, "junk",
        ]
        server.paths.message_queue_file.write_text(json.dumps(stored), encoding="utf-8")
        self.restart()
        self.assertEqual(server.state.tasks[running]["status"], "failed")
        self.assertEqual([entry["message"] for entry in server.state.message_queue], ["Waiting new chat", "Waiting follow-up"])
        server.start_next_queued()
        self.runner.assert_called_once_with(new_chat["task_id"], "Waiting new chat")
        self.finish(new_chat["task_id"])
        self.runner.assert_called_with(chat, "Saved chat", session_id=self.session_id, reply="Waiting follow-up")
        server.paths.message_queue_file.write_text("not json", encoding="utf-8")
        server.state.message_queue.clear()
        server.load_message_queue()
        self.assertEqual(server.state.message_queue, [])

    def test_a_queue_that_could_not_be_read_is_never_replaced(self):
        """A missing file is an empty queue; after a failed read the file stays, and its message runs once later."""
        read_text = Path.read_text
        queue_file = server.paths.message_queue_file

        def failing_read(path, *args, **kwargs):
            if path == queue_file:
                raise OSError("read failed")
            return read_text(path, *args, **kwargs)

        for case, readable in (("missing file", True), ("temporary read failure", False), ("invalid JSON", False)):
            with self.subTest(case):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                queue_file.unlink(missing_ok=True)
                self.create("Interrupted")
                earlier = self.queue_chat("Earlier message")
                original = queue_file.read_bytes()
                if case == "missing file":
                    queue_file.unlink()
                elif case == "invalid JSON":
                    queue_file.write_bytes(original[:-5])
                on_disk = None if readable else queue_file.read_bytes()
                if case == "temporary read failure":
                    with patch.object(Path, "read_text", failing_read):
                        self.restart()
                else:
                    self.restart()

                # The read works again from here on, and the worker has not restarted yet.
                self.create("Busy chat")
                listed = self.client.get("/queue", headers=self.headers)
                response = self.post("/tasks", {"prompt": "New message", "queue": True})
                if readable:
                    self.assertEqual((listed.status_code, listed.json["queue"]), (200, []))
                    self.assertEqual(response.status_code, 202)
                    self.assertEqual([entry["message"] for entry in json.loads(queue_file.read_text(encoding="utf-8"))],
                                     ["New message"])
                    continue
                path = f"/queue/{earlier['queue_id']}"
                for refused in (listed, response, self.post(path, {"message": "Edited"}),
                                self.client.delete(path, headers=self.headers)):
                    self.assertEqual(refused.status_code, 503)
                    self.assertFalse(refused.json["ok"])
                    self.assertIn("storage", refused.json["error"])
                    self.assertIn("restart", refused.json["error"])
                chats = self.get("/tasks")
                self.assertTrue(chats["ok"])
                self.assertEqual(chats["queue_error"], response.json["error"])
                self.assertEqual(server.state.message_queue, [])
                with self.assertRaises(OSError):
                    server.save_message_queue()
                # The chat of an unread message could be due, so the retention pass does not even look.
                with patch.object(server, "scheduled_chat_activity") as activity:
                    self.assertEqual(server.delete_expired_chats(), [])
                activity.assert_not_called()
                self.assertEqual(queue_file.read_bytes(), on_disk)

                # Once the original can be read, a restart sends its message, and a second restart does not repeat it.
                queue_file.write_bytes(original)
                self.restart()
                server.start_next_queued()
                self.runner.assert_called_once_with(earlier["task_id"], "Earlier message")
                self.restart()
                server.start_next_queued()
                self.runner.assert_not_called()
                self.assertEqual(self.get("/queue")["queue"], [])
                self.queue_after_recovery()

    def queue_after_recovery(self):
        """Queue behind a running chat again, which a loaded queue allows, and find the message on disk."""
        self.create("Busy again")
        self.queue_chat("After the recovery")
        stored = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        self.assertEqual([entry["message"] for entry in stored], ["After the recovery"])

    def test_worker_stopping_during_the_handoff_does_not_lose_the_message(self):
        """A message stays stored until its exchange is saved, so a stop in between keeps or records it."""
        chat = self.create("Saved chat")
        self.finish(chat)
        running = self.create("Busy chat")
        new_chat = self.queue_chat("New chat that must not get lost")
        follow_up = "Follow-up that must not get lost"
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": follow_up, "queue": True}).status_code, 202)

        # The worker stops after taking the message from the queue, before its chat is saved.
        with patch.object(server, "open_task", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.finish(running)
        self.restart()
        self.assertNotIn(new_chat["task_id"], server.state.tasks)
        self.assertEqual([entry["message"] for entry in server.state.message_queue], ["New chat that must not get lost", follow_up])
        server.start_next_queued()
        self.runner.assert_called_once_with(new_chat["task_id"], "New chat that must not get lost")
        self.assertEqual([entry["message"] for entry in json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))], [follow_up])

        # The worker stops after the exchange is saved, before the stored queue lets go of it.
        with patch.object(server, "save_message_queue", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.finish(new_chat["task_id"])
        self.restart()
        # The exchange is on record as interrupted and is not sent a second time.
        self.assertEqual(server.state.message_queue, [])
        self.assertEqual([turn["message"] for turn in server.state.tasks[chat]["turns"]], ["Saved chat", follow_up])
        self.assertEqual(server.state.tasks[chat]["turns"][1]["status"], "failed")
        self.assertIn("restarted", server.state.tasks[chat]["summary"])
        server.start_next_queued()
        self.runner.assert_not_called()

    def test_deleting_a_chat_removes_its_waiting_message(self):
        """Deleting a saved chat also drops the follow-up that was waiting for it."""
        chat = self.create("Saved chat")
        self.finish(chat)
        self.create("Busy chat")
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": "Later", "queue": True, "attachments": [{"data": PNG}]}).status_code, 202)
        other = self.queue_chat("Unrelated")
        self.assertEqual(self.client.delete(f"/tasks/{chat}", headers=self.headers).status_code, 200)
        self.assertEqual([entry["task_id"] for entry in server.state.message_queue], [other["task_id"]])
        self.assertEqual([entry["task_id"] for entry in json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))], [other["task_id"]])
        self.assertFalse(server.get_task_dir(chat).exists())
        # A chat that has not started is removed through the queue, not as a task.
        self.assertEqual(self.client.delete(f"/tasks/{other['task_id']}", headers=self.headers).status_code, 404)

    def test_message_that_cannot_start_fails_in_its_chat_and_the_next_one_runs(self):
        """A follow-up whose session is gone is recorded as failed and does not block the queue."""
        chat = self.create("Saved chat")
        self.finish(chat)
        running = self.create("Busy chat")
        self.assertEqual(self.post(f"/tasks/{chat}/continue", {"message": "Needs the session", "queue": True}).status_code, 202)
        following = self.queue_chat("Runs anyway")
        self.session_file.unlink()
        self.events.clear()
        self.finish(running)
        failed = server.state.tasks[chat]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("saved Codex session is unavailable", failed["details"])
        self.assertEqual([turn["status"] for turn in failed["turns"]], ["completed", "failed"])
        self.assertEqual(failed["turns"][1]["message"], "Needs the session")
        self.assertEqual([event["task_id"] for event in self.events], [chat])
        self.assertNotIn(chat, server.state.active_task_runners)
        self.runner.assert_called_with(following["task_id"], "Runs anyway")
        self.assertEqual(server.state.message_queue, [])

    def test_a_queued_message_whose_files_are_gone_does_not_start(self):
        """A message that waited past the removal age loses its files; it then names them instead of starting."""
        photo = ("shot.png", PNG, False)
        notes = ("notes.txt", base64.b64encode(b"Some notes").decode(), True)
        pdf = ("notes.pdf", base64.b64encode(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF").decode(), True)
        aged = time.time() - (worker_constants.ATTACHMENT_KEEP_DAYS + 1) * 86400
        cases = (
            # label, the files, the ones the daily removal takes, the names the message must give back
            ("a photo alone", (photo,), (0,), ["shot.png"]),
            ("a PDF with text", (pdf,), (0,), ["notes.pdf"]),
            ("a mixed set with one file missing", (photo, notes), (1,), ["notes.txt"]),
            ("an intact set", (photo, pdf), (), []),
        )
        for label, files, gone, missing in cases:
            with self.subTest(label):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                running = self.create("Busy chat")
                body = [{"name": name, "data": data, **({"kind": "file"} if document else {})}
                        for name, data, document in files]
                queued = self.queue_chat("Look at these files", attachments=body)
                entry = next(item for item in server.state.message_queue if item["queue_id"] == queued["queue_id"])
                records = entry["prompt_attachments"]
                self.assertEqual([record["name"] for record in records], [name for name, _data, _doc in files])
                for index in gone:
                    stored = server.paths.attachments_root / queued["task_id"] / records[index]["path"]
                    self.assertTrue(stored.is_file())
                    os.utime(stored, (aged, aged))
                # The daily removal takes the aged files; a message waiting does not hold them back.
                self.assertEqual(server.cleanup_attachments(), len(gone))
                # The queue reads every file its message recorded and names the ones that are gone. The stored file
                # carries a generated name of its own, so the record's name is the one the message can show.
                self.assertEqual(server.message_queue_engine.missing_upload_names(entry), missing)
                following = self.queue_chat("Runs anyway")
                self.runner.reset_mock()
                self.finish(running)
                if missing:
                    # Only the message behind it reaches Codex; the chat keeps the message and names the files.
                    # Without the check the waiting message itself starts here, and no text below is ever written.
                    self.runner.assert_called_once_with(following["task_id"], "Runs anyway")
                    chat = server.state.tasks[queued["task_id"]]
                    self.assertEqual(chat["status"], "failed")
                    self.assertEqual([turn["message"] for turn in chat["turns"]], ["Look at these files"])
                    self.assertTrue(chat["details"].endswith("Attach them again and send the message."))
                    for name in missing:
                        self.assertIn(name, chat["details"])
                    for name, _data, _doc in files:
                        if name not in missing:
                            self.assertNotIn(name, chat["details"])
                    continue
                # Every file is still there, so the turn runs with them and the next chat follows.
                self.runner.assert_called_with(queued["task_id"], "Look at these files")
                turn = server.state.tasks[queued["task_id"]]["turns"][-1]
                self.assertEqual(turn["prompt_attachments"], records)
                self.finish(queued["task_id"])
                self.runner.assert_called_with(following["task_id"], "Runs anyway")

    def test_a_waiting_file_in_the_task_folder_is_found_there(self):
        """A follow-up queued before 0.4.0 has its file in the task folder; it starts with it and fails without it."""
        for present in (True, False):
            with self.subTest(present=present):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                chat = self.create("First request")
                self.finish(chat)
                running = self.create("Busy chat")
                body = {"message": "Look", "queue": True, "attachments": [{"name": "shot.png", "data": PNG}]}
                self.assertEqual(self.post(f"/tasks/{chat}/continue", body).status_code, 202)
                entry, = server.state.message_queue
                record, = entry["prompt_attachments"]
                stored = server.paths.attachments_root / chat / record["path"]
                task_dir = server.get_task_dir(chat)
                old_place = task_dir / "turns" / entry["turn_id"] / "attachments" / stored.name
                old_place.parent.mkdir(parents=True, exist_ok=True)
                stored.rename(old_place)
                del record["store"]
                record["path"] = old_place.relative_to(task_dir).as_posix()
                if not present:
                    old_place.unlink()
                self.runner.reset_mock()
                self.finish(running)
                if present:
                    self.runner.assert_called_once_with(chat, "First request", session_id=self.session_id, reply="Look")
                    continue
                self.runner.assert_not_called()
                self.assertEqual(server.state.tasks[chat]["status"], "failed")
                self.assertIn("shot.png", server.state.tasks[chat]["details"])

    def test_a_failed_upload_leaves_the_chat_as_it_was(self):
        """When an attached file cannot be saved, the chat keeps its result or question and the queue moves on."""
        attachments = [{"name": "shot.png", "data": PNG},
                       {"name": "notes.txt", "kind": "file", "data": base64.b64encode(b"Some notes").decode()}]
        for status, action, question in (("completed", "continue", ""), ("waiting_for_input", "reply", "Which room?")):
            with self.subTest(status):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                chat = self.create("First request")
                self.finish(chat, status)
                server.update_task(chat, question=question)
                busy = self.create("Busy chat")
                other = self.queue_chat("Other chat")["task_id"]
                # The busy chat has ended, and the queue has not moved on yet.
                server.update_task(busy, status="completed")
                server.state.active_task_runners.discard(busy)
                before = copy.deepcopy(server.state.tasks[chat])
                stored = (server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8")
                self.events.clear()
                body = {"message": "Look", "reply": "Look", "attachments": attachments}
                if question:
                    body["turn_id"] = before["current_turn_id"]

                # The image is saved, and the disk is full at the second file.
                with patch.object(server.uploads_engine, "_write_uploaded_document", side_effect=OSError("disk full")):
                    response = self.post(f"/tasks/{chat}/{action}", body)
                self.assertEqual(response.status_code, 500)
                self.assertFalse(response.json["ok"])
                self.assertTrue(response.json["error"])
                self.assertEqual(server.state.tasks[chat], before)
                self.assertEqual((server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8"), stored)
                self.assertEqual(self.events, [])
                self.assertEqual([path for path in server.upload_dir(chat, "").rglob("*") if path.is_file()], [])
                self.assertNotIn(chat, server.state.active_task_runners)
                self.runner.assert_called_with(other, "Other chat")

                # The same message goes out once there is room again.
                self.finish(other)
                self.assertEqual(self.post(f"/tasks/{chat}/{action}", body).status_code, 200)
                self.assertEqual([turn["message"] for turn in server.state.tasks[chat]["turns"]], ["First request", "Look"])

    def test_runner_cancel_and_full_queue(self):
        """The runner and Stop both move the queue on, and a full queue refuses more messages."""
        running = self.create()
        queued = self.queue_chat("After the runner")
        # The background runner starts the next message itself when it ends.
        with patch.object(server, "run_task"), patch.object(server, "finish_activity"):
            server.update_task(running, status="completed", session_id=self.session_id)
            server._run_background_task(running, "Review my automation", None, None)
        self.runner.assert_called_with(queued["task_id"], "After the runner")
        # Stopping the running chat lets the queue move on once its runner is gone.
        after_stop = self.queue_chat("After the stop")
        server.state.active_task_runners.discard(queued["task_id"])
        self.assertEqual(self.post(f"/tasks/{queued['task_id']}/cancel", {}).status_code, 200)
        self.assertEqual(server.state.tasks[queued["task_id"]]["status"], "cancelled")
        self.runner.assert_called_with(after_stop["task_id"], "After the stop")
        with patch.object(worker_constants, "QUEUE_MAX_MESSAGES", 1):
            self.queue_chat("Fills the queue")
            full = self.post("/tasks", {"prompt": "One too many", "queue": True})
        self.assertEqual(full.status_code, 409)
        self.assertIn("queue is full", full.json["error"])
        self.assertEqual(len(server.state.message_queue), 1)



if __name__ == "__main__":
    unittest.main()
