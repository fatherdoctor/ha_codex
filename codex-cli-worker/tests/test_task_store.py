"""TaskStore: the chats in memory, their lock, task.json and the task index, and the steer delivery cases that
record added text on its source turn. The steer cases share the queue case from test_queue.py."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import task_store
from test_queue import PNG, QueueCase, server  # the queue case the steer cases share, and its worker
from message_queue import STEER_ALREADY_DELIVERING, STEER_OTHER_CHAT, STEER_UNCONFIRMED_EDIT


def waits(task: dict) -> bool:
    """A chat waits on its owner while it has a question."""
    return task.get("status") == "waiting_for_input"


class TaskStoreTests(unittest.TestCase):
    """What the store keeps, where it writes it, and what it refuses."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ended: list[tuple[str, bool]] = []
        self.clock = iter(f"2026-01-01T00:00:{second:02d}+00:00" for second in range(60))
        self.store = self.make_store()

    def make_store(self) -> task_store.TaskStore:
        """Return a store over this test's folder; wait_ended records whether the lock was held."""
        store = task_store.TaskStore(
            root=lambda: self.root / "tasks",
            index_file=lambda: self.root / "index.json",
            now=lambda: next(self.clock),
            waits_on_owner=waits,
            wait_ended=lambda task_id: self.ended.append((task_id, self.lock_is_held(store))),
        )
        return store

    @staticmethod
    def lock_is_held(store: task_store.TaskStore) -> bool:
        """Return whether some thread holds the store's lock, tried from another thread."""
        result = []

        def try_lock():
            acquired = store.lock.acquire(timeout=0.5)
            result.append(acquired)
            if acquired:
                store.lock.release()

        thread = threading.Thread(target=try_lock)
        thread.start()
        thread.join()
        return not result[0]

    def saved(self, task_id: str) -> dict:
        return json.loads((self.root / "tasks" / task_id / "task.json").read_text(encoding="utf-8"))

    def index(self) -> dict:
        return json.loads((self.root / "index.json").read_text(encoding="utf-8"))

    def test_update_creates_the_task_and_writes_both_files(self):
        self.assertTrue(self.store.update("a", {"status": "queued", "prompt": "Hello", "turns": []}, touch=True))
        self.assertEqual(self.saved("a")["prompt"], "Hello")
        self.assertEqual(self.saved("a")["updated_at"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(self.index()["a"], {"task_id": "a", "status": "queued",
                                             "updated_at": "2026-01-01T00:00:00+00:00"})
        self.assertFalse((self.root / "tasks" / "a" / "task.tmp").exists())

    def test_evidence_needs_an_existing_task_and_keeps_updated_at(self):
        self.assertFalse(self.store.update("missing", {"verification": []}, touch=False))
        self.assertNotIn("missing", self.store.tasks)
        self.store.update("a", {"status": "completed"}, touch=True)
        self.assertTrue(self.store.update("a", {"verification": ["check"]}, touch=False))
        self.assertEqual(self.store.tasks["a"]["updated_at"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(self.saved("a")["verification"], ["check"])

    def test_cancellation_wins_until_cancelled_or_cleared(self):
        self.store.update("a", {"status": "running", "cancellation_requested": True}, touch=True)
        self.assertTrue(self.store.cancellation_requested("a"))
        self.assertFalse(self.store.update("a", {"status": "failed"}, touch=True))
        self.assertEqual(self.store.tasks["a"]["status"], "running")
        self.assertTrue(self.store.update("a", {"status": "cancelled"}, touch=True))
        self.assertTrue(self.store.update("a", {"cancellation_requested": False, "status": "queued"}, touch=True))
        self.assertFalse(self.store.cancellation_requested("a"))
        self.assertFalse(self.store.cancellation_requested("missing"))

    def test_the_current_turn_gets_the_result(self):
        turn = {"turn_id": "f" * 32, "message": "Hello"}
        self.store.update("a", {"current_turn_id": turn["turn_id"], "turns": [turn]}, touch=True)
        self.store.update("a", {"status": "completed", "summary": "Done", "title": "Not a result"}, touch=True)
        saved_turn = self.saved("a")["turns"][-1]
        self.assertEqual((saved_turn["status"], saved_turn["summary"]), ("completed", "Done"))
        self.assertNotIn("title", saved_turn)
        self.assertEqual(saved_turn["updated_at"], self.store.tasks["a"]["updated_at"])

    def test_the_turn_owns_the_result_and_the_task_level_fields_copy_it(self):
        turn = {"turn_id": "f" * 32, "message": "Hello"}
        self.store.update("a", {"current_turn_id": turn["turn_id"], "turns": [turn], "status": "running"}, touch=True)
        # A task-level write that bypasses the store is not the result: it never reaches the turn.
        self.store.tasks["a"]["status"] = "stray"
        self.store.update("a", {"summary": "Working"}, touch=True)
        saved = self.saved("a")
        self.assertEqual(saved["turns"][-1]["status"], "running")
        # The copy kept for a rollback to 0.5.x, which reads only the task-level fields, and for the task index.
        self.assertEqual((saved["summary"], self.index()["a"]["summary"]), ("Working", "Working"))

    def test_a_turn_opened_with_a_result_gets_it_and_the_earlier_turn_keeps_its_own(self):
        first, second = {"turn_id": "a" * 32, "message": "One"}, {"turn_id": "b" * 32, "message": "Two"}
        self.store.update("a", {"current_turn_id": first["turn_id"], "turns": [first]}, touch=True)
        self.store.update("a", {"status": "completed", "summary": "First answer"}, touch=True)
        turns = [*self.store.tasks["a"]["turns"], second]
        self.store.update("a", {"current_turn_id": second["turn_id"], "turns": turns, "status": "queued",
                                "summary": ""}, touch=True)
        saved = self.saved("a")
        self.assertEqual([(t["status"], t["summary"]) for t in saved["turns"]],
                         [("completed", "First answer"), ("queued", "")])
        self.assertEqual((saved["status"], saved["summary"]), ("queued", ""))

    def test_a_record_without_turns_keeps_its_result_at_task_level(self):
        self.store.update("a", {"status": "completed", "summary": "Done"}, touch=True)
        saved = self.saved("a")
        self.assertEqual((saved["status"], saved["summary"]), ("completed", "Done"))
        self.assertNotIn("turns", saved)

    def test_record_result_copies_values_and_stamps_the_turn(self):
        task = {"current_turn_id": "c" * 32, "turns": [{"turn_id": "c" * 32}]}
        changes = {"added": ["a.yaml"], "changed": [], "deleted": []}
        task_store.record_result(task, {"changes": changes}, "t1")
        task["changes"]["changed"].append("c.yaml")
        self.assertEqual(task["turns"][0]["changes"], {"added": ["a.yaml"], "changed": [], "deleted": []})
        task_store.record_result(task, {}, "t2")
        self.assertEqual(task["turns"][0]["updated_at"], "t2")
        self.assertIsNone(task_store.current_turn({"current_turn_id": "d" * 32, "turns": task["turns"]}))

    def test_the_end_of_a_wait_is_reported_once_and_outside_the_lock(self):
        self.store.update("a", {"status": "waiting_for_input"}, touch=True)
        self.store.update("a", {"status": "waiting_for_input", "summary": "Still asking"}, touch=True)
        self.assertEqual(self.ended, [])
        self.store.update("a", {"status": "running"}, touch=True)
        self.assertEqual(self.ended, [("a", False)])

    def test_run_dir_follows_the_current_turn(self):
        self.assertEqual(self.store.run_dir("a"), self.root / "tasks" / "a")
        self.store.update("a", {"current_turn_id": "e" * 32}, touch=True)
        self.assertEqual(self.store.run_dir("a"), self.root / "tasks" / "a" / "turns" / ("e" * 32))

    def test_paths_are_read_at_each_use(self):
        self.root = self.root / "moved"
        self.store.update("a", {"status": "queued"}, touch=True)
        self.assertTrue((self.root / "tasks" / "a" / "task.json").is_file())
        self.assertTrue((self.root / "index.json").is_file())

    def test_load_prefers_task_json_and_restores_each_saved_task(self):
        self.store.update("a", {"status": "running", "title": "From task.json"}, touch=True)
        self.store.update("b", {"status": "completed"}, touch=True)
        index = self.index()
        index["a"]["title"] = "From the index"
        index["c"] = {"task_id": "c", "status": "queued"}
        (self.root / "index.json").write_text(json.dumps(index), encoding="utf-8")
        (self.root / "tasks" / "b" / "task.json").unlink()
        restored: list[str] = []
        loaded = self.make_store()
        loaded.load(lambda task_id, task: restored.append(task_id) or False, lambda task: False, str)
        self.assertEqual(loaded.tasks["a"]["title"], "From task.json")
        self.assertEqual(sorted(loaded.tasks), ["a", "b", "c"])
        self.assertEqual(sorted(restored), ["a", "b", "c"])

    def test_load_writes_again_the_files_that_held_a_secret_diff(self):
        self.store.update("a", {"approvals": [{"diff": "secret"}]}, touch=True)

        def forget(_task_id, task):
            had = any(item.get("diff") for item in task.get("approvals") or [])
            for item in task.get("approvals") or []:
                item["diff"] = ""
            return had

        loaded = self.make_store()
        loaded.load(forget, lambda task: any(item.get("diff") for item in task.get("approvals") or []), str)
        self.assertEqual(self.saved("a")["approvals"], [{"diff": ""}])
        self.assertEqual(self.index()["a"]["approvals"], [{"diff": ""}])

    def test_unreadable_files_are_skipped(self):
        folder = self.root / "tasks" / "broken"
        folder.mkdir(parents=True)
        (folder / "task.json").write_text("{", encoding="utf-8")
        (self.root / "index.json").write_text("[", encoding="utf-8")
        self.store.load(lambda task_id, task: False, lambda task: False, str)
        self.assertEqual(self.store.tasks, {})

    def test_legacy_records_get_turns_without_invented_answers(self):
        task = {"prompt": "First", "created_at": "t0", "reply_history": [{"reply": "Second", "at": "t1"}],
                "current_turn_id": "a" * 32, "status": "completed", "summary": "Done"}
        turns = task_store.task_turns(task)
        self.assertEqual([turn["message"] for turn in turns], ["First", "Second"])
        self.assertEqual(turns[-1]["turn_id"], "a" * 32)
        self.assertEqual(turns[-1]["summary"], "Done")
        self.assertNotIn("summary", turns[0])
        task["current_turn_id"] = "not a turn id"
        self.assertEqual(task_store.task_turns(task)[-1]["turn_id"], "legacy-1")

    def test_steer_records_reads_the_delivery_records_in_order(self):
        """steer_records: a turn without records, a field that holds no list, junk inside the list, and the order."""
        delivered = {"submission_id": "sub-1", "text": "Also check the porch light",
                     "state": "delivered to the running turn"}
        reserved = {"submission_id": "sub-2", "text": "And the gate", "state": "reserved"}
        cases = (
            ("a turn that holds no records", {}, []),
            ("a field that holds no list", {task_store.STEER_FIELD: "not a list"}, []),
            ("an empty list", {task_store.STEER_FIELD: []}, []),
            ("junk beside a record", {task_store.STEER_FIELD: ["junk", delivered]}, [delivered]),
            ("two submissions in order", {task_store.STEER_FIELD: [delivered, reserved]}, [delivered, reserved]),
        )
        for label, turn, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(task_store.steer_records(turn), expected)

    def test_the_delivery_record_stays_on_its_turn_across_a_save(self):
        """A steer record is written with its turn to task.json, survives the reload, and a later result keeps it."""
        record = {"submission_id": "sub-1", "text": "Also check the porch light",
                  "state": "delivered to the running turn", "queue_id": None, "created_at": "t0"}
        turn = {"turn_id": "f" * 32, "message": "Hello", task_store.STEER_FIELD: [record]}
        self.store.update("a", {"current_turn_id": turn["turn_id"], "turns": [turn], "status": "running"}, touch=True)
        saved = self.saved("a")
        self.assertEqual(task_store.steer_records(saved["turns"][-1]), [record])
        # The result of the exchange lands on the same turn and keeps the record beside it.
        self.store.update("a", {"status": "completed", "summary": "Done"}, touch=True)
        saved = self.saved("a")
        self.assertEqual(task_store.steer_records(saved["turns"][-1])[0]["state"], "delivered to the running turn")
        # A reload keeps it, and the turns the page reads still carry the record on the original message's turn.
        self.store.tasks.clear()
        self.store.load(lambda task_id, task: False, lambda task: False, str)
        loaded = task_store.task_turns(self.store.tasks["a"])
        self.assertEqual(task_store.steer_records(loaded[-1])[0]["text"], "Also check the porch light")


class SavedMoveTests(QueueCase, unittest.TestCase):
    """A move is saved when task.json holds it and the chat in memory carries it; the task index is only a summary
    the next save writes again, so a failed index write does not turn a saved move into a failed one."""

    def test_a_saved_move_is_not_reported_failed_when_only_the_index_write_fails(self):
        """Archive, restore, pin, read, rename and settings answer ok while only the index write fails, and the
        same moves report failure while the task.json write fails, because then the move did not happen."""
        chat = self.create()
        self.finish(chat)
        (self.root / "data").mkdir()
        self.stack.enter_context(patch.object(server.paths, "data_root", self.root / "data"))
        index = self.root / "index.json"
        real_write = task_store.atomic_json_write

        def index_entry():
            """The task's entry in the index on disk."""
            return json.loads(index.read_text(encoding="utf-8"))[chat]

        def refuse_index(path, value):
            """Let every write through but the task index, which the disk refuses."""
            if path == index:
                raise OSError("disk full")
            return real_write(path, value)

        def refuse_task_json(path, value):
            """Let every write through but task.json, which the disk refuses."""
            if path.name == "task.json":
                raise OSError("disk full")
            return real_write(path, value)

        # Each case: a label, the route, its body, the view the route calls, and the answer field that carries the
        # moved value. The view is called directly too: an error that escapes it fails the case at once, whatever
        # Flask makes of it over HTTP.
        cases = (
            ("archive", f"/tasks/{chat}/archive", {"archived": True}, "archived",
             lambda: server.archive_task(chat)),
            ("restore", f"/tasks/{chat}/archive", {"archived": False}, "archived",
             lambda: server.archive_task(chat)),
            ("pin", f"/tasks/{chat}/pin", {"pinned": True}, "pinned",
             lambda: server.pin_task(chat)),
            ("read", f"/tasks/{chat}/read", {}, "unread",
             lambda: server.read_task(chat)),
            ("rename", f"/tasks/{chat}/title", {"title": "Porch light"}, "title",
             lambda: server.rename_task(chat)),
            ("settings", f"/tasks/{chat}/settings", {"chat_settings": {}}, "chat_settings",
             lambda: server.save_chat_settings(chat)),
        )

        def answer_of(view_call):
            """Run the real view in a request and return its status and JSON body, as the page receives them."""
            answer = view_call()
            body, status = answer if isinstance(answer, tuple) else (answer, 200)  # Flask answers (body, status).
            return status, body.get_json()

        for label, path, body, field, view_call in cases:
            with self.subTest(case=label, disk="the index"):
                stale = index_entry()
                with patch.object(task_store, "atomic_json_write", side_effect=refuse_index):
                    with server.app.test_request_context(path, method="POST", json=body):
                        status, direct = answer_of(view_call)
                    response = self.post(path, body)
                # The move answers ok both to the page over HTTP and to the view called directly: no error of the
                # index escape either call.
                self.assertEqual((status, direct["ok"]), (200, True), f"{label}: the direct call")
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                self.assertTrue(response.json["ok"])
                # The chat in memory and its task.json hold the move, though the index on disk stays behind.
                self.assertEqual(server.state.tasks[chat][field], response.json[field])
                saved = json.loads((server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8"))
                self.assertEqual(saved[field], response.json[field])
                self.assertEqual(index_entry(), stale)
            with self.subTest(case=label, disk="task.json"):
                before = copy.deepcopy(server.state.tasks[chat])
                with patch.object(task_store, "atomic_json_write", side_effect=refuse_task_json):
                    with server.app.test_request_context(path, method="POST", json=body):
                        status, direct = answer_of(view_call)
                    response = self.post(path, body)
                # The move did not happen: both calls say so, and the chat in memory keeps the values it had.
                self.assertEqual((status, direct["ok"]), (500, False), f"{label}: the direct call")
                self.assertEqual(response.status_code, 500, response.get_data(as_text=True))
                self.assertFalse(response.json["ok"])
                self.assertEqual(server.state.tasks[chat], before)
        # The index write on disk stayed behind; a later successful save carries every move.
        server.save_task_index()
        listed = next(item for item in self.get("/tasks?summary=true")["tasks"] if item["task_id"] == chat)
        self.assertEqual((listed["archived"], listed["pinned"], listed["unread"], listed["title"]),
                         (False, True, False, "Porch light"))


class SteerSession:
    """The running exchange's session as far as a steer sees it: it answers each added text as the case says.

    hold keeps every answer back until it is released, so a test can watch the reservation while the wait runs.
    error ends the wait with that RPC error; raises makes the call fail as a lost session would. replies and
    entered record what the route sent and when it arrived.
    """

    def __init__(self, error: dict | None = None, raises: Exception | None = None,
                 hold: threading.Event | None = None):
        self.replies: list[str] = []
        self.entered = threading.Event()
        self._error = error
        self._raises = raises
        self._hold = hold

    # cancel_task reads owns_connection to decide how a stopped session's files are tidied; a dedicated session.
    owns_connection = True

    def close(self):
        # The live session ends a waiting steer when the chat stops. This stub leaves the wait for the test to end by
        # releasing the hold gate, so closing here changes nothing the case has not already arranged.
        pass

    def steer(self, text: str) -> dict:
        self.replies.append(text)
        self.entered.set()
        if self._hold is not None:
            self._hold.wait(5)
        if self._raises is not None:
            raise self._raises
        if self._error is not None:
            return {"error": self._error}
        return {"turn": {"id": "codex-turn"}}


class SteerDeliveryTests(QueueCase, unittest.TestCase):
    """The steer delivery cases: the added text reaches the running turn, and its delivery record stays on the source
    turn. They share the queue case from test_queue.py."""

    def running_chat(self, session):
        """A chat whose turn runs now, with this session as the running exchange's; returns the chat and its turn."""
        chat = self.create("Original request")
        server.update_task(chat, status="running", session_id=self.session_id)
        server.state.approval_sessions[chat] = session
        self.addCleanup(server.state.approval_sessions.pop, chat, None)
        return chat, server.state.tasks[chat]["current_turn_id"]

    def steer(self, chat, turn_id, submission_id, **body):
        """Send one steer submission to the worker."""
        return self.post(f"/tasks/{chat}/steer", {"turn_id": turn_id, "submission_id": submission_id, **body})

    def waiting_message(self, chat, message="Waiting message", attachments=None):
        """Queue a message for a chat that works, and return its queue entry."""
        body = {"message": message, "queue": True}
        if attachments:
            body["attachments"] = attachments
        response = self.post(f"/tasks/{chat}/continue", body)
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        entry, = [item for item in server.state.message_queue if item["task_id"] == chat]
        self.assertEqual(response.json["queue_id"], entry["queue_id"])
        return entry

    def test_a_text_steer_is_recorded_on_its_turn_without_touching_the_queue(self):
        """An added text goes to the running turn; its delivery record stays on the source turn, and a waiting
        message is left where it was, in order."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        response = self.steer(chat, turn_id, "sub-1", text="Also check the porch light")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "delivered to the running turn")
        self.assertEqual(response.json["queue_id"], None)
        self.assertEqual(session.replies, ["Also check the porch light"])
        turn = server.state.tasks[chat]["turns"][0]
        record, = task_store.steer_records(turn)
        self.assertEqual((record["submission_id"], record["text"], record["state"]),
                         ("sub-1", "Also check the porch light", "delivered to the running turn"))
        # The record is durable, in task.json beside the turn it belongs to.
        saved = json.loads((server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(task_store.steer_records(saved["turns"][0])[0]["state"], "delivered to the running turn")
        # The queue is untouched: the waiting message still holds its place, in order.
        self.assertEqual([item["queue_id"] for item in server.state.message_queue], [entry["queue_id"]])

    def test_a_delivered_waiting_message_is_consumed(self):
        """A steer that consumes a waiting message takes the entry out of the queue for good."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "delivered to the running turn")
        self.assertEqual(response.json["queue_id"], entry["queue_id"])
        self.assertEqual(session.replies, ["Waiting message"])
        self.assertEqual(server.state.message_queue, [])
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])
        turn = server.state.tasks[chat]["turns"][0]
        self.assertEqual(task_store.steer_records(turn)[0]["queue_id"], entry["queue_id"])

    def test_blocked_inputs_are_refused_without_touching_the_queue(self):
        """Attachments, commands, question answers, and mismatched settings cannot be steered into a running turn."""
        cases = (
            ("queued attachment", {"message": "With photo", "attachments": [{"name": "shot.png", "data": PNG}]}, {}),
            ("queued command", {"message": "/compact", "command": "compact"}, {}),
            ("queued permission mode change", {"message": "Read only next", "permission_mode": "read-only"}, {}),
            ("queued model change", {"message": "Other model", "chat_settings": {"model": "gpt-6-astra"}}, {}),
            ("queued question answer", {"message": "Answer"}, {"answers_turn_id": "a" * 32}),
            ("direct attachment", None, {"text": "Look", "attachments": [{"name": "shot.png", "data": PNG}]}),
            ("direct command", None, {"text": "/compact", "command": "compact"}),
            ("direct mode change", None, {"text": "More", "permission_mode": "read-only"}),
            ("direct choice", None, {"text": "Yes", "choice": 0}),
            ("running command turn", None, {"text": "More", "running_command": "compact"}),
        )
        for label, queued_body, extra in cases:
            with self.subTest(case=label):
                server.state.tasks.clear()
                server.state.active_task_runners.clear()
                server.state.message_queue.clear()
                session = SteerSession()
                chat, turn_id = self.running_chat(session)
                if "running_command" in extra:
                    server.state.tasks[chat]["turns"][0]["command"] = extra["running_command"]
                    response = self.steer(chat, turn_id, "sub-1", text=extra["text"])
                elif queued_body is not None:
                    if queued_body.get("command"):
                        # Queue directly when a command is not allowed on a fresh chat without a session.
                        entry = self.waiting_message(chat, message=queued_body["message"])
                        entry["command"] = queued_body["command"]
                    else:
                        queued = self.post(f"/tasks/{chat}/continue", {**queued_body, "queue": True})
                        self.assertEqual(queued.status_code, 202, queued.get_data(as_text=True))
                        entry, = [item for item in server.state.message_queue if item["task_id"] == chat]
                    if "answers_turn_id" in extra:
                        entry["answers_turn_id"] = extra["answers_turn_id"]
                    stored_files = [server.paths.attachments_root / chat / item["path"]
                                    for item in entry.get("prompt_attachments") or []]
                    response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
                    self.assertEqual([item["queue_id"] for item in server.state.message_queue], [entry["queue_id"]])
                    self.assertNotIn("steer", entry)
                    for stored in stored_files:
                        self.assertTrue(stored.is_file())
                else:
                    response = self.steer(chat, turn_id, "sub-1", **extra)
                self.assertEqual(response.status_code, 409, response.get_data(as_text=True))
                self.assertFalse(response.json["ok"])
                self.assertEqual(session.replies, [])
                self.assertEqual(task_store.steer_records(server.state.tasks[chat]["turns"][0]), [])

    def test_scheduled_permissions_cannot_override_the_chat_for_a_steer(self):
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        task = server.state.tasks[chat]
        task.update(permission_mode="read-only")
        task["turns"][0].update(task_source="schedule", background_mode="auto-review")
        entry = self.waiting_message(chat)
        for body in ({"text": "More"}, {"queue_id": entry["queue_id"], "revision": 0}):
            self.assertEqual(self.steer(chat, turn_id, "sub-1", **body).status_code, 409)
        self.assertEqual(session.replies, [])

    def test_acceptance_survives_a_failed_queue_removal(self):
        chat, turn_id = self.running_chat(SteerSession())
        entry = self.waiting_message(chat)
        save = server.save_message_queue
        def save_only_reservation():
            if not server.state.message_queue:
                raise OSError("disk full")
            save()
        with patch.object(server, "save_message_queue", save_only_reservation):
            response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.json["state"], "delivered to the running turn")
        self.assertEqual(server.state.message_queue, [])
        self.restart()
        self.assertEqual(server.state.message_queue, [])

    def test_a_repeated_submission_gives_the_outcome_back_and_writes_nothing(self):
        """A second click on the same submission gets the recorded outcome and writes no second record."""
        session = SteerSession(error={"code": -32000, "message": "Codex refused the added text."})
        chat, turn_id = self.running_chat(session)
        first = self.steer(chat, turn_id, "sub-1", text="One more thing")
        self.assertEqual(first.json["state"], "refused")
        before = copy.deepcopy(server.state.tasks[chat])
        stored = (server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8")
        again = self.steer(chat, turn_id, "sub-1", text="One more thing")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json["state"], "refused")
        self.assertEqual(again.json["submission_id"], "sub-1")
        self.assertEqual(session.replies, ["One more thing"])  # The wait for Codex happened once.
        self.assertEqual(server.state.tasks[chat], before)
        self.assertEqual((server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8"), stored)
        # Even after the turn completes (for example, after a reconnect), the same submission still returns its outcome.
        self.finish(chat)
        after_end = self.steer(chat, turn_id, "sub-1", text="One more thing")
        self.assertEqual((after_end.status_code, after_end.json["state"]), (200, "refused"))
        self.assertEqual(session.replies, ["One more thing"])

    def test_a_duplicate_click_waits_for_the_first_request(self):
        """Two clicks on one submission while the first still waits for Codex: both get the one outcome, and the
        text is sent once."""
        gate = threading.Event()
        session = SteerSession(hold=gate)
        chat, turn_id = self.running_chat(session)
        answers: list[dict] = []

        def send():
            answers.append(self.steer(chat, turn_id, "sub-1", text="One more thing").json)

        first = threading.Thread(target=send, daemon=True)
        first.start()
        self.assertTrue(session.entered.wait(5), "the steer did not reach the session")
        second = threading.Thread(target=send, daemon=True)
        second.start()
        time.sleep(0.1)  # The second click arrives while the first still waits.
        gate.set()
        first.join(5)
        second.join(5)
        self.assertEqual(len(answers), 2)
        self.assertEqual([answer["state"] for answer in answers], ["delivered to the running turn"] * 2)
        self.assertEqual(session.replies, ["One more thing"])
        self.assertEqual(len(task_store.steer_records(server.state.tasks[chat]["turns"][0])), 1)

    def test_a_stale_revision_is_refused(self):
        """A steer on a waiting message whose revision moved on is refused, and the current revision is not."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        edited = self.post(f"/queue/{entry['queue_id']}", {"message": "Edited waiting message"})
        self.assertEqual(edited.status_code, 200, edited.get_data(as_text=True))
        stale = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("changed", stale.json["error"])
        self.assertEqual(session.replies, [])
        current = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=1)
        self.assertEqual(current.status_code, 200, current.get_data(as_text=True))
        self.assertEqual(session.replies, ["Edited waiting message"])
        self.assertEqual(server.state.message_queue, [])

    def test_a_reservation_is_out_of_edit_removal_and_dispatch(self):
        """While a delivery is being settled, its entry is out of edit and removal; when the chat frees, it is out
        of dispatch too. A definite refusal puts it back, and the queue moves on with it."""
        gate = threading.Event()
        session = SteerSession(error={"code": -32000, "message": "Codex refused the added text."}, hold=gate)
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        sender = threading.Thread(
            target=self.steer, args=(chat, turn_id, "sub-1"),
            kwargs={"queue_id": entry["queue_id"], "revision": 0}, daemon=True)
        sender.start()
        self.assertTrue(session.entered.wait(5), "the steer did not reach the session")
        edited = self.post(f"/queue/{entry['queue_id']}", {"message": "Changed"})
        self.assertEqual(edited.status_code, 409)
        # A reservation refuses the edit with the text that says the delivery is under way.
        self.assertEqual(edited.json["error"], STEER_ALREADY_DELIVERING)
        removed = self.client.delete(f"/queue/{entry['queue_id']}", headers=self.headers)
        self.assertEqual(removed.status_code, 409)
        self.assertEqual(len(server.state.message_queue), 1)
        # The chat ends while the text waits; the reservation still holds the entry out of dispatch.
        self.runner.reset_mock()
        server.update_task(chat, status="completed")
        server.state.active_task_runners.discard(chat)
        server.start_next_queued()
        self.runner.assert_not_called()
        self.assertEqual(server.state.message_queue[0]["steer"]["state"], "reserved")
        # A definite refusal puts the entry back, unmarked. The chat is free now, so the queue moves on with it.
        gate.set()
        sender.join(5)
        self.runner.assert_called_once_with(chat, "Original request", session_id=self.session_id,
                                            reply="Waiting message")
        self.assertEqual(server.state.message_queue, [])

    def test_a_refusal_puts_the_waiting_message_back_in_order(self):
        """A steer Codex refused gives its message back to the queue, unmarked and in its place, before another
        chat's message behind it."""
        session = SteerSession(error={"code": -32000, "message": "Codex refused the added text."})
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        other = self.queue_chat("Other chat")
        response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "refused")
        restored, = [item for item in server.state.message_queue if item["task_id"] == chat]
        self.assertNotIn("steer", restored)
        self.assertEqual(restored["queue_id"], entry["queue_id"])
        # The ordinary queue order stays intact: the other chat still waits behind it.
        self.assertEqual([item["queue_id"] for item in server.state.message_queue],
                         [entry["queue_id"], other["queue_id"]])
        # It can be edited again, and when this chat ends its message goes before the other chat's.
        self.assertEqual(self.post(f"/queue/{entry['queue_id']}", {"message": "Changed now"}).status_code, 200)
        self.finish(chat)
        self.runner.assert_called_with(chat, "Original request", session_id=self.session_id, reply="Changed now")

    def test_a_lost_session_puts_the_waiting_message_back(self):
        """The session is gone before the text is sent: the refusal is definite, and the message goes back to the
        queue, unmarked."""
        session = SteerSession(raises=LookupError("This chat is no longer running"))
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "refused")
        restored, = [item for item in server.state.message_queue if item["task_id"] == chat]
        self.assertNotIn("steer", restored)
        self.assertEqual(restored["queue_id"], entry["queue_id"])

    def test_a_stop_during_a_steer_puts_the_waiting_message_back(self):
        """Stop pressed while a queued message's steer waits for Codex: the chat is cancelled and the refusal is
        definite, so the message goes back to the queue unmarked - a chat that can be continued can still send it -
        and it is not resumed here. The queue file and the turn's record agree."""
        gate = threading.Event()
        session = SteerSession(error={"code": -32000, "message": "Codex refused the added text."}, hold=gate)
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        sender = threading.Thread(
            target=self.steer, args=(chat, turn_id, "sub-1"),
            kwargs={"queue_id": entry["queue_id"], "revision": 0}, daemon=True)
        sender.start()
        self.assertTrue(session.entered.wait(5), "the steer did not reach the session")
        # Stop is pressed while the text waits. take_back_messages returns this chat's other waiting messages and
        # leaves the reserved one; its outcome settles the entry once the wait ends.
        stopped = self.post(f"/tasks/{chat}/cancel", {})
        self.assertEqual(stopped.status_code, 200, stopped.get_data(as_text=True))
        gate.set()
        sender.join(5)
        restored, = [item for item in server.state.message_queue if item["queue_id"] == entry["queue_id"]]
        self.assertNotIn("steer", restored)
        stored = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        self.assertEqual([item["queue_id"] for item in stored], [entry["queue_id"]])
        self.assertNotIn("steer", stored[0])
        self.assertEqual(task_store.steer_records(server.state.tasks[chat]["turns"][0])[0]["state"], "refused")

    def test_a_steer_on_another_chats_message_is_refused(self):
        """A queue id that belongs to another chat is not this chat's to deliver."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        other = self.queue_chat("Other chat")
        response = self.steer(chat, turn_id, "sub-1", queue_id=other["queue_id"], revision=0)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"], STEER_OTHER_CHAT)
        self.assertEqual(session.replies, [])

    def test_a_second_steer_on_a_message_being_delivered_is_refused(self):
        """While one submission is delivering a waiting message, another submission on the same message is refused:
        the entry is already being delivered."""
        gate = threading.Event()
        session = SteerSession(hold=gate)
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        sender = threading.Thread(
            target=self.steer, args=(chat, turn_id, "sub-1"),
            kwargs={"queue_id": entry["queue_id"], "revision": 0}, daemon=True)
        sender.start()
        self.assertTrue(session.entered.wait(5), "the steer did not reach the session")
        second = self.steer(chat, turn_id, "sub-2", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json["error"], STEER_ALREADY_DELIVERING)
        gate.set()
        sender.join(5)

    def test_an_unconfirmed_delivery_stays_out_of_auto_send_until_resolved(self):
        """A steer wait that got no answer leaves the entry unconfirmed: out of dispatch and out of edit until a
        person removes it, and the record on the turn says so."""
        session = SteerSession(error={"code": -32000, "message": "No answer to the added text arrived."})
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "unconfirmed")
        self.assertEqual(server.state.message_queue[0]["steer"]["state"], "unconfirmed")
        turn = server.state.tasks[chat]["turns"][0]
        self.assertEqual(task_store.steer_records(turn)[0]["state"], "unconfirmed")
        # The entry is out of auto-send: the chat ends, and the message still does not start.
        self.runner.reset_mock()
        server.update_task(chat, status="completed")
        server.state.active_task_runners.discard(chat)
        server.start_next_queued()
        self.runner.assert_not_called()
        # Edit is refused while it is unconfirmed, with the text that says to remove it; removing the message resolves it.
        edited = self.post(f"/queue/{entry['queue_id']}", {"message": "Changed"})
        self.assertEqual(edited.status_code, 409)
        self.assertEqual(edited.json["error"], STEER_UNCONFIRMED_EDIT)
        removed = self.client.delete(f"/queue/{entry['queue_id']}", headers=self.headers)
        self.assertEqual(removed.status_code, 200, removed.get_data(as_text=True))
        self.assertEqual(server.state.message_queue, [])
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])

    def test_a_restart_reconciles_a_reserved_entry(self):
        """A reservation whose wait died with the worker comes back unconfirmed: out of auto-send, and resolved by
        removing the message."""
        gate = threading.Event()
        session = SteerSession(hold=gate)
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        sender = threading.Thread(
            target=self.steer, args=(chat, turn_id, "sub-1"),
            kwargs={"queue_id": entry["queue_id"], "revision": 0}, daemon=True)
        sender.start()
        self.assertTrue(session.entered.wait(5), "the steer did not reach the session")
        self.restart()
        restored, = server.state.message_queue
        self.assertEqual(restored["queue_id"], entry["queue_id"])
        self.assertEqual(restored["steer"]["state"], "unconfirmed")
        self.assertEqual(task_store.steer_records(server.state.tasks[chat]["turns"][0])[0]["state"], "unconfirmed")
        saved = json.loads((server.get_task_dir(chat) / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(task_store.steer_records(saved["turns"][0])[0]["state"], "unconfirmed")
        # A repeated submission after restart returns the reconciled unconfirmed state without writing again.
        again = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual((again.status_code, again.json["state"]), (200, "unconfirmed"))
        # The reconciled entry is out of auto-send until a person resolves it.
        server.start_next_queued()
        self.runner.assert_not_called()
        self.assertEqual(self.client.delete(f"/queue/{entry['queue_id']}", headers=self.headers).status_code, 200)
        self.assertEqual(server.state.message_queue, [])
        gate.set()
        sender.join(5)

    def test_a_failed_save_leaves_no_reservation(self):
        """When the queue or the conversation cannot be saved, nothing is reserved and the session is not asked."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        entry = self.waiting_message(chat)
        real_write = task_store.atomic_json_write
        # The queue save fails first: no marker stays, and the session hears nothing.
        with patch.object(task_store, "atomic_json_write", side_effect=OSError("disk full")):
            response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(response.json["ok"])
        self.assertNotIn("steer", entry)
        self.assertEqual(task_store.steer_records(server.state.tasks[chat]["turns"][0]), [])
        self.assertEqual(session.replies, [])
        # The conversation save fails after the queue marker was saved: the marker goes back with it.
        def failing_write(path, value):
            if path.name == "task.json":
                raise OSError("disk full")
            return real_write(path, value)

        with patch.object(task_store, "atomic_json_write", side_effect=failing_write):
            response = self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("steer", entry)
        self.assertEqual(session.replies, [])
        stored = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        self.assertNotIn("steer", stored[0])
        # The entry can be reserved once the disk works again.
        self.assertEqual(self.steer(chat, turn_id, "sub-1", queue_id=entry["queue_id"], revision=0).status_code, 200)

    def test_steer_refuses_bad_requests_and_a_chat_without_a_running_turn(self):
        """The refusals of the steer route: a malformed body, a missing chat or turn, and a chat with no turn
        running now."""
        session = SteerSession()
        chat, turn_id = self.running_chat(session)
        cases = (
            ("no body", {}, 400),
            ("no turn id", {"submission_id": "sub-1", "text": "One more thing"}, 400),
            ("no submission id", {"turn_id": turn_id, "text": "One more thing"}, 400),
            ("an empty turn id", {"turn_id": "  ", "submission_id": "sub-1", "text": "One more thing"}, 400),
            ("both a text and a queue", {"turn_id": turn_id, "submission_id": "sub-1", "text": "One",
                                         "queue_id": "q" * 32, "revision": 0}, 400),
            ("neither a text nor a queue", {"turn_id": turn_id, "submission_id": "sub-1"}, 400),
            ("an empty text", {"turn_id": turn_id, "submission_id": "sub-1", "text": "   "}, 400),
            ("a queue without a revision", {"turn_id": turn_id, "submission_id": "sub-1", "queue_id": "q" * 32}, 400),
            ("a revision that is not a count", {"turn_id": turn_id, "submission_id": "sub-1", "queue_id": "q" * 32,
                                                "revision": "0"}, 400),
            ("an unknown turn", {"turn_id": "f" * 32, "submission_id": "sub-1", "text": "One more thing"}, 404),
        )
        for label, body, status in cases:
            with self.subTest(case=label):
                response = self.post(f"/tasks/{chat}/steer", body)
                self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.assertEqual(session.replies, [])
        # A chat that runs no turn now, and a chat the worker does not know, get no delivery record. The running chat
        # ends first: one chat at a time, so a plain new chat cannot start while it works (as elsewhere in this file).
        self.finish(chat)
        self.assertEqual(self.steer(chat, turn_id, "sub-1", text="One more thing").status_code, 409)
        idle = self.create("Idle chat")
        idle_turn = server.state.tasks[idle]["current_turn_id"]
        self.assertEqual(self.steer(idle, idle_turn, "sub-1", text="One more thing").status_code, 409)
        self.assertEqual(self.post("/tasks/missing-chat/steer",
                                   {"turn_id": turn_id, "submission_id": "sub-1", "text": "One"}).status_code, 404)
        self.assertEqual(session.replies, [])


if __name__ == "__main__":
    unittest.main()
