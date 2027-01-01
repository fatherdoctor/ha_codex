"""Message queue persistence, scheduling/dispatch, the steer delivery of a running turn, and chat retention.

This module never imports server or the other split message modules: MessageQueue receives small reader functions
that read the worker's names at the moment of the call, so a test that replaces a name on server reaches this code
too. State, locks, and constants stay in server.py.
"""
from __future__ import annotations

import copy
import inspect
import json
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from approvals import STEER_LOST, STEER_NO_ANSWER, STEER_TIMEOUT
from flask import Response, jsonify, request

import retention
import task_store
import worker_constants
from worker_constants import (
    ATTACHMENT_ID_RE, CHAT_RETENTION_INTERVAL_SECONDS, COMMAND_STEPS, DEFAULT_CHAT_SETTINGS,
    IN_QUEUE_STATUS, QUEUED_MESSAGE_GONE, RETENTION_TIMES_NAME, SESSION_UNAVAILABLE, TASK_ID_RE,
    TEXT_PASSWORD_RE,
)
from worker_state import WorkerPaths, WorkerState


QUEUE_UNREADABLE = (
    "The saved message queue could not be read, so no message can wait in it now. "
    "Check the storage of this device, then restart the app before you queue more messages."
)

# The daily removal takes an uploaded file by its age, so a message that waited that long can have lost one or all of
# them. The text names the files that are gone; the chat of the message keeps the message and shows this.
QUEUED_FILES_GONE = (
    "These files of the message are no longer on this device: {names}. Attach them again and send the message."
)

# The delivery states of a steer submission. The record of the delivery stays on the source turn (task_store.STEER_FIELD)
# and, while a queued message is being delivered, its marker on the entry: a reservation is out of dispatch, out of
# edit and out of removal. "reserved" is the wait itself; acceptance is labelled as delivery to the running turn.
STEER_RESERVED = "reserved"
STEER_DELIVERED = "delivered to the running turn"
STEER_REFUSED = "refused"
STEER_UNCONFIRMED = "unconfirmed"
# The step the ordinary activity history shows for each settled delivery; a wait writes nothing.
STEER_OUTCOME_STEPS = {
    STEER_DELIVERED: "Delivered the added text to the running turn",
    STEER_REFUSED: "Could not deliver the added text to the running turn",
    STEER_UNCONFIRMED: "The running turn did not confirm the added text",
}
# A timeout or a lost reply after the write leaves delivery uncertain.
STEER_TURN_REQUIRED = "This chat is not running a turn now, so there is no turn to add the text to."
STEER_STALE_REVISION = "The waiting message changed since you read it; read it again before adding it."
STEER_ALREADY_DELIVERING = "This message is already being delivered to its running turn."
STEER_UNCONFIRMED_EDIT = "The message is not confirmed as delivered; remove it to send it again."
STEER_OTHER_CHAT = "The message belongs to another chat."
STEER_BLOCKED_ATTACHMENTS = "Messages with attached files cannot be added to a running turn."
STEER_BLOCKED_COMMAND = "Commands cannot be added to a running turn."
STEER_BLOCKED_CHOICE = "Answers to a question cannot be added to a running turn."
STEER_BLOCKED_SETTINGS = "This message uses different model or permission settings than the running turn."

# A correction refers to the message it corrects. When that message is not in the chat the request selected, the
# correction is refused and nothing is sent; the page keeps its draft so the person can choose the message again.
CORRECTION_STALE_TURN = (
    "The message this corrects is no longer in this chat. Open the chat again and correct a message that is there."
)
CORRECTION_INPUT = (
    "This is a correction of my earlier message. Work already done for it stands; follow the corrected message in "
    "place of the earlier one.\n\nEarlier message:\n{original}\n\nCorrected message:\n{text}"
)


def correction_stale(task: dict[str, Any], corrects_turn_id: Any) -> bool:
    """Whether a request names a message to correct that is not in this chat; a request that names none is fine."""
    return corrects_turn_id is not None and all(
        item.get("turn_id") != corrects_turn_id for item in task_store.task_turns(task))


def correction_input(turns: Any, corrects_turn_id: str | None, text: str) -> str:
    """Return what Codex gets: a correction says what it is and quotes its source; other text stays as it is."""
    if not corrects_turn_id:
        return text
    original = next((str(item.get("message") or "") for item in turns or []
                     if item.get("turn_id") == corrects_turn_id), "")
    return CORRECTION_INPUT.format(original=original, text=text)


class QueueUnreadable(OSError):
    """The stored queue exists but was not loaded, so it must stay as it is; the text tells the person what to do."""

    def __init__(self) -> None:
        super().__init__(QUEUE_UNREADABLE)


class MessageQueue:
    """Queued message handling, the steer delivery of a running turn, and the expired chat deletion loop."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        shared_blocked_locked: Callable[[str], bool],
        store: Callable[[], Any],
        shutil_module: Callable[[], Any],
        time_module: Callable[[], Any],
        scheduled_chat_activity: Callable[[], dict[str, float] | None],
        chat_retention_days: Callable[[], int],
        retention_times: Callable[[], tuple[float, float]],
        active_task_ids_locked: Callable[[], set[str]],
        task_waits_on_owner: Callable[[dict[str, Any]], bool],
        save_task_index: Callable[[], None],
        delete_chat: Callable[..., tuple[str, str]],
        atomic_json_write: Callable[[Path, Any], None],
        redact: Callable[[str], str],
        get_task_dir: Callable[[str], Path],
        upload_dir: Callable[[str, str], Path],
        utc_now: Callable[[], str],
        store_uploads: Callable[[str, str, list[tuple[Any, bytes]]], list[dict[str, Any]]],
        working_chats_locked: Callable[[], dict[str, Any]],
        new_turn: Callable[[str], dict[str, Any]],
        parse_permission_mode: Callable[..., str],
        resolve_chat_settings: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        read_options: Callable[[], dict[str, Any]],
        open_task: Callable[[str, str, str, dict[str, Any], dict[str, Any]], None],
        open_turn: Callable[[str, dict[str, Any], dict[str, Any], dict[str, Any]], None],
        start_background_task: Callable[..., Any],
        session_available: Callable[[str], bool],
        check_host_restart: Callable[[], None],
        full_locked: Callable[..., bool],
        record_background_start_failure: Callable[[str, Exception], None],
        delete_expired_chats_fn: Callable[..., list[str]],
        save_message_queue_fn: Callable[[], None],
        held_by_question_fn: Callable[[dict[str, Any]], bool],
        next_ready_locked_fn: Callable[[], int | None],
        discard_queued_files_fn: Callable[[dict[str, Any]], None],
        sync_message_queue_fn: Callable[[], None],
        start_queued_message_fn: Callable[[dict[str, Any]], Exception | None],
        start_next_queued_fn: Callable[..., None],
        exchange_mode: Callable[[dict[str, Any]], str],
        append_activity_step_fn: Callable[[str, dict[str, Any]], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._shared_blocked_locked = shared_blocked_locked
        self._store = store
        self._shutil = shutil_module
        self._time = time_module
        self._scheduled_chat_activity = scheduled_chat_activity
        self._chat_retention_days = chat_retention_days
        self._retention_times = retention_times
        self._active_task_ids_locked = active_task_ids_locked
        self._task_waits_on_owner = task_waits_on_owner
        self._save_task_index = save_task_index
        self._delete_chat = delete_chat
        self._atomic_json_write = atomic_json_write
        self._redact = redact
        self._get_task_dir = get_task_dir
        self._upload_dir = upload_dir
        self._utc_now = utc_now
        self._store_uploads = store_uploads
        self._working_chats_locked = working_chats_locked
        self._new_turn = new_turn
        self._parse_permission_mode = parse_permission_mode
        self._resolve_chat_settings = resolve_chat_settings
        self._read_options = read_options
        self._open_task = open_task
        self._open_turn = open_turn
        self._start_background_task = start_background_task
        self._session_available = session_available
        self._check_host_restart = check_host_restart
        self._full_locked = full_locked
        self._record_background_start_failure = record_background_start_failure
        self._delete_expired_chats = delete_expired_chats_fn
        self._save_message_queue = save_message_queue_fn
        self._held_by_question = held_by_question_fn
        self._next_ready_locked = next_ready_locked_fn
        self._discard_queued_files = discard_queued_files_fn
        self._sync_message_queue = sync_message_queue_fn
        self._start_queued_message = start_queued_message_fn
        self._start_next_queued = start_next_queued_fn
        self._exchange_mode = exchange_mode
        self._append_activity_step = append_activity_step_fn
        # The stored queue that a load began on and did not finish. While it is set, nothing may replace that file.
        self._unread_file: Path | None = None
        # The steer waits under way, by (task id, turn id, submission id): the event a repeated submission waits on,
        # and the only record that a reservation is being settled right now. Held on the engine, not the state.
        self._steer_waits: dict[tuple[str, str, str], threading.Event] = {}

    def _require_loaded_queue(self) -> None:
        """Raise QueueUnreadable while the stored queue still holds messages that this worker could not read."""
        if self._unread_file is not None and self._unread_file == self._paths.message_queue_file:
            raise QueueUnreadable

    def delete_expired_chats(self, now: float | None = None) -> list[str]:
        """Delete every chat that has had no message for the retention time; return the ids deleted.

        The first pass after a long stop starts a wait instead (retention.wait_after_stop); a pass after it ends it.
        While the stored queue is unread, nobody knows which chats have a waiting message, so none is deleted.
        """
        try:
            self._require_loaded_queue()
        except QueueUnreadable:
            return []
        scheduled = self._scheduled_chat_activity()
        if scheduled is None:
            return []
        now = self._time().time() if now is None else now
        days = self._chat_retention_days()
        not_before = retention.wait_after_stop(*self._retention_times(), now)

        def due_ids(schedule_facts: dict[str, float]) -> list[str]:
            # Called with the lock held; saves each warning time that changed. A message waiting in the queue counts as
            # a message, so its chat stays, and so does a chat that waits on the owner.
            tasks_map = self._state.tasks
            busy = self._active_task_ids_locked() | {entry["task_id"] for entry in self._state.message_queue}
            busy.update(task_id for task_id, task in tasks_map.items() if self._task_waits_on_owner(task))
            previous = {task_id: task.get(retention.WARNED_SINCE) for task_id, task in tasks_map.items()}
            due_now = retention.expired_ids(tasks_map.values(), now, days, schedule_facts, busy, not_before)
            changed = [task_id for task_id, task in tasks_map.items()
                       if task.get(retention.WARNED_SINCE) != previous[task_id]]
            store_obj = self._store()
            for task_id in changed:
                store_obj.write_task(task_id, tasks_map[task_id])
            if changed:
                self._save_task_index()
            return due_now

        def still_due(task_id: str) -> bool:
            # delete_chat asks this with the lock held. A schedule can have been turned on since the pass began.
            latest = self._scheduled_chat_activity()
            return latest is not None and task_id in due_ids(latest)

        with self._state.lock:
            due = due_ids(scheduled)
        deleted = []
        for task_id in due:
            if TASK_ID_RE.fullmatch(task_id) is None:
                continue
            outcome, _error = self._delete_chat(task_id, still_due)
            if outcome == "deleted":
                deleted.append(task_id)
        waiting = {"not_before": not_before} if not_before > now else {}
        self._atomic_json_write(self._paths.data_root / RETENTION_TIMES_NAME, {"last_pass": now, **waiting})
        if deleted:
            print(f"Deleted {len(deleted)} chat(s) with no message for {days} days.", flush=True)
        return deleted

    def chat_retention_loop(self) -> None:
        """Delete chats that ran out of time when the worker starts, and keep checking while it sits idle."""
        while True:
            try:
                self._delete_expired_chats()
            except Exception as exc:
                print(f"Chat retention failed: {self._redact(str(exc))}", flush=True)
            self._time().sleep(CHAT_RETENTION_INTERVAL_SECONDS)

    @staticmethod
    def _read_queue(path: Path) -> list:
        """Only a missing file counts as an empty queue."""
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(entries, list):
            raise ValueError("the file does not hold a list")
        return entries

    def save_message_queue(self) -> None:
        """Keep possible deliveries out of the list older workers start automatically."""
        with self._state.lock:
            self._require_loaded_queue()
            waiting = []
            held = []
            for position, entry in enumerate(self._state.message_queue):
                if entry.get("steer"):
                    held.append({**entry, "position": position})
                else:
                    waiting.append(entry)

            # Copy before removing in either direction. The ordinary list commits the move:
            # until it drops a reservation Codex cannot be called, and only a refusal puts it back.
            path = self._paths.steer_queue_file
            try:
                previous = self._read_queue(path)
            except ValueError as exc:
                raise QueueUnreadable from exc
            waiting_ids = {entry["queue_id"] for entry in waiting if isinstance(entry.get("queue_id"), str)}
            returning = [entry for entry in previous if isinstance(entry, dict)
                         and isinstance(entry.get("queue_id"), str) and entry["queue_id"] in waiting_ids]
            if held + returning != previous:
                task_store.atomic_json_write(path, held + returning)
            task_store.atomic_json_write(self._paths.message_queue_file, waiting)
            if returning:
                try:
                    task_store.atomic_json_write(path, held)
                except OSError as exc:
                    # The committed list wins over a duplicate on the next load.
                    print(f"Could not clear returned messages from the steer queue: {exc}", flush=True)

    def _read_saved_messages(self) -> tuple[list, bool]:
        """Restore the original order and flag old inline markers or interrupted moves for cleanup."""
        entries = self._read_queue(self._paths.message_queue_file)
        held = self._read_queue(self._paths.steer_queue_file)
        ids = {item["queue_id"] for item in entries
               if isinstance(item, dict) and isinstance(item.get("queue_id"), str)}
        changed = any(isinstance(item, dict) and item.get("steer") for item in entries)
        for item in held:
            if not isinstance(item, dict) or not isinstance(item.get("steer"), dict) or not item["steer"]:
                raise ValueError("missing steer reservation")
            if not isinstance(item.get("queue_id"), str):
                raise ValueError("missing queue id")
            if item["queue_id"] in ids:
                changed = True
                continue
            ids.add(item["queue_id"])
            position = item.pop("position", len(entries))
            if not isinstance(position, int) or position < 0:
                raise ValueError("invalid queue position")
            entries.insert(min(position, len(entries)), item)
        return entries, changed

    def load_message_queue(self) -> None:
        """Restore the queue after a restart, skipping messages that already started or lost their chat.

        A missing file is an empty queue. Any other failed read, or a file that holds no list, leaves the file as it is
        and refuses every save (save_message_queue) until a load succeeds. A steer reservation the wait never settled
        is reconciled here: the entry and its delivery record read unconfirmed, out of auto-send, until a person
        resolves them.
        """
        queue_file = self._paths.message_queue_file
        with self._state.lock:
            self._unread_file = queue_file
            try:
                loaded, queue_changed = self._read_saved_messages()
            except Exception as exc:
                print(f"Could not load the message queue: {exc}. {QUEUE_UNREADABLE}", flush=True)
                return
            tasks_map = self._state.tasks
            queue = self._state.message_queue
            for entry in loaded:
                if not isinstance(entry, dict) or not all(
                    isinstance(entry.get(key), str) and entry[key]
                    for key in ("queue_id", "task_id", "turn_id")
                ):
                    continue
                # A message may have no text when at least one file goes with it.
                files = entry.get("prompt_attachments")
                if not isinstance(entry.get("message"), str) or not (
                    entry["message"] or (isinstance(files, list) and files)
                ):
                    continue
                # The ids name directories, so accept only the shapes the worker generates.
                if TASK_ID_RE.fullmatch(entry["task_id"]) is None or ATTACHMENT_ID_RE.fullmatch(entry["turn_id"]) is None:
                    continue
                task = tasks_map.get(entry["task_id"])
                started = task is not None and any(
                    turn.get("turn_id") == entry["turn_id"] for turn in task.get("turns") or []
                )
                if started or (task is None) != bool(entry.get("new_chat")):
                    continue
                if (entry.get("sent_during_turn_id") and not entry.get("steer")
                        and task is not None and task.get("status") == "cancelled"):
                    # The worker ended after Stop was saved and before the stored queue let go of the message.
                    self._discard_queued_files(entry)
                    continue
                queue.append(entry)
            # A reservation whose wait died with the worker is reconciled at load: the entry stays in the queue but
            # out of auto-send, and the delivery record on its turn reads unconfirmed, until a person resolves it.
            for entry in queue.copy():
                marker = entry.get("steer")
                if isinstance(marker, dict):
                    turns = tasks_map.get(entry["task_id"], {}).get("turns") or []
                    outcome = next((r for turn in reversed(turns) for r in reversed(task_store.steer_records(turn))
                                    if r.get("queue_id") == entry["queue_id"]
                                    and r.get("submission_id") == marker.get("submission_id")), {})
                    if outcome.get("state") == STEER_DELIVERED:
                        queue.remove(entry)
                        queue_changed = True
                        continue
                    if outcome.get("state") == STEER_REFUSED:
                        entry.pop("steer")
                        queue_changed = True
                        continue
                if isinstance(marker, dict) and marker.get("state") == STEER_RESERVED:
                    marker["state"] = STEER_UNCONFIRMED
                    queue_changed = True
            tasks_changed: list[str] = []
            for tid, task in tasks_map.items():
                changed = False
                for turn in task.get("turns") or []:
                    for record in task_store.steer_records(turn):
                        if record.get("state") == STEER_RESERVED:
                            record["state"] = STEER_UNCONFIRMED
                            changed = True
                if changed:
                    tasks_changed.append(tid)
            self._unread_file = None
            if queue_changed:
                self._sync_message_queue()
            for tid in tasks_changed:
                try:
                    task_dir = self._get_task_dir(tid)
                    task_dir.mkdir(parents=True, exist_ok=True)
                    task_store.atomic_json_write(task_dir / "task.json", tasks_map[tid])
                except OSError as exc:
                    print(f"Could not save reconciled steer state for {tid}: {exc}", flush=True)

    def held_by_question(self, entry: dict[str, Any]) -> bool:
        """Whether a queued message is older than the question its chat asks now; call with the lock held.

        Such a message is no answer to the question, so it stays in the queue
        until the question is answered, and the messages behind it go first.
        """
        task = self._state.tasks.get(entry["task_id"])
        return bool(entry.get("sent_during_turn_id")) and task is not None and task.get("status") == "waiting_for_input"

    def next_ready_locked(self) -> int | None:
        """Return the place in the queue of the oldest message whose chat is free, or None; call with the lock held.

        A message for a chat that works, one held by a question, and one reserved for a steer delivery do not hold up
        the messages behind them. The first two reasons hold for the chat, so the messages of one chat keep their
        order. A reservation stays out of dispatch until its delivery is settled or a person resolves it.
        """
        active = self._active_task_ids_locked()
        if self._state.shared_handoff:
            # A handoff to or from the shared host is under way: no page message starts until it is over.
            return None
        return next((index for index, entry in enumerate(self._state.message_queue)
                     if entry["task_id"] not in active and not entry.get("steer")
                     and not self._held_by_question(entry)
                     and not self._shared_blocked_locked(entry["task_id"])), None)

    def message_ready_locked(self) -> bool:
        """Whether a queued message waits only for a free place, so a new request belongs behind it."""
        return self._next_ready_locked() is not None

    def take_back_messages(self, task_id: str) -> tuple[str, list[str]]:
        """Remove a stopped chat's waiting message with its files; return its text and the names of those files.

        Both are empty when none waits. A message can hold only files, so the names tell that it was there. Call with
        the lock held, in the same step that stops the chat, so the message cannot start in between. A message
        reserved for a steer delivery stays: its outcome settles the entry, it does not wait for this chat to start.
        """
        queue = self._state.message_queue
        returned = [entry for entry in queue if entry["task_id"] == task_id and not entry.get("steer")]
        if not returned:
            return "", []
        queue[:] = [entry for entry in queue if entry["task_id"] != task_id or entry.get("steer")]
        self._sync_message_queue()
        for entry in returned:
            self._discard_queued_files(entry)
        files = [str(item.get("name") or "file") for entry in returned
                 for item in entry.get("prompt_attachments") or [] if isinstance(item, dict)]
        return "\n\n".join(entry["message"] for entry in returned if entry["message"]), files

    def queue_payload_locked(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Describe the queued messages with their place in line, optionally for one chat only.

        The whole queue raises QueueUnreadable while the stored one is unread, so it is never shown as empty.
        """
        if task_id is None:
            self._require_loaded_queue()
        return [
            {**copy.deepcopy(entry), "position": index + 1}
            for index, entry in enumerate(self._state.message_queue)
            if task_id is None or entry["task_id"] == task_id
        ]

    def find_queued_attachment(self, task_id: str, attachment_id: str) -> dict[str, Any] | None:
        """Return the metadata of an image attached to a message still waiting in the queue."""
        for entry in self._state.message_queue:
            if entry["task_id"] != task_id:
                continue
            for attachment in entry.get("prompt_attachments") or []:
                if isinstance(attachment, dict) and attachment.get("attachment_id") == attachment_id:
                    return attachment
        return None

    def discard_queued_files(self, entry: dict[str, Any]) -> None:
        """Remove the images stored for a queued message that will not run."""
        task_dir = self._get_task_dir(entry["task_id"])
        shutil_mod = self._shutil()
        shutil_mod.rmtree(task_dir / "turns" / entry["turn_id"], ignore_errors=True)
        shutil_mod.rmtree(self._upload_dir(entry["task_id"], entry["turn_id"]), ignore_errors=True)
        if entry.get("new_chat"):
            # A chat that never started owns nothing else, so drop its empty directories.
            for path in (self._paths.attachments_root / entry["task_id"], task_dir / "turns", task_dir):
                try:
                    path.rmdir()
                except OSError:
                    break

    def enqueue_message(
        self,
        task_id: str, title: str, message: str, settings: dict[str, Any],
        uploads: list[tuple[Any, bytes]], *, new_chat: bool, answers_turn_id: str = "",
        permission_mode: str = "default", sent_during_turn_id: str = "", command: str | None = None,
        corrects_turn_id: str = "",
    ) -> tuple[Response, int]:
        """Hold a message until its chat is free and there is a place for it (start_next_queued).

        The caller holds the lock, so a task that is running cannot finish
        between its check and the message joining the queue. An answer keeps the
        turn whose question it answers, and is sent only while that question waits.
        A message sent while its own chat works keeps the turn that ran then, so it
        is never taken for the answer to a question asked later (held_by_question).
        A correction names the message it corrects; the entry keeps that reference, and the turn it starts carries
        it into the history.
        """
        try:
            self._require_loaded_queue()
        except QueueUnreadable as exc:
            return jsonify({"ok": False, "error": str(exc)}), 503
        queue = self._state.message_queue
        max_messages =worker_constants.QUEUE_MAX_MESSAGES
        if len(queue) >= max_messages:
            return jsonify({"ok": False, "error": f"The queue is full ({max_messages} messages). Remove a queued message or wait for one to start."}), 409
        now = self._utc_now()
        entry = {
            "queue_id": uuid.uuid4().hex, "task_id": task_id, "new_chat": new_chat,
            "title": title, "message": message, "chat_settings": settings, "permission_mode": permission_mode,
            "turn_id": uuid.uuid4().hex, "prompt_attachments": [], "revision": 0,
            "created_at": now, "updated_at": now,
        }
        if answers_turn_id:
            entry["answers_turn_id"] = answers_turn_id
        if sent_during_turn_id:
            entry["sent_during_turn_id"] = sent_during_turn_id
        if command:
            entry["command"] = command
        if corrects_turn_id:
            entry["corrects_turn_id"] = corrects_turn_id
        try:
            entry["prompt_attachments"] = self._store_uploads(task_id, entry["turn_id"], uploads)
            queue.append(entry)
            self._save_message_queue()
        except OSError:
            if entry in queue:
                queue.remove(entry)
            self._discard_queued_files(entry)
            return jsonify({"ok": False, "error": "Could not save the queued message. Try again."}), 500
        response = {
            "ok": True, "task_id": task_id, "status": IN_QUEUE_STATUS, "queue_id": entry["queue_id"],
            "position": len(queue), **self._working_chats_locked(),
        }
        # Nothing may be running after all, for example right after the last task ended.
        self._start_next_queued()
        return jsonify(response), 202

    def sync_message_queue(self) -> None:
        """Rewrite the stored queue after messages left the list in memory.

        A failed write only leaves stale entries behind, which loading skips.
        """
        try:
            self._save_message_queue()
        except OSError as exc:
            print(f"Could not save the message queue: {exc}", flush=True)

    def missing_upload_names(self, entry: dict[str, Any]) -> list[str]:
        """Return the names of the files a waiting message recorded that are no longer on this device.

        A record's path starts from the chat's upload folder, which the daily removal empties by the age of the file.
        A message that waits since before 0.4.0 has its files in the task folder, and its records name no store
        (uploads.attachment_base). A record that names no file, and one whose file is still there, is not missing.
        """
        uploads_dir = self._paths.attachments_root / entry["task_id"]
        missing: list[str] = []
        for attachment in entry.get("prompt_attachments") or []:
            if not isinstance(attachment, dict):
                continue
            relative = str(attachment.get("path") or "")
            if not relative:
                continue
            base = (uploads_dir if attachment.get("store") == "data" else self._get_task_dir(entry["task_id"])).resolve()
            path = (base / relative).resolve()
            if not path.is_relative_to(base) or not path.is_file():
                missing.append(str(attachment.get("name") or Path(relative).name))
        return missing

    def start_queued_message(self, entry: dict[str, Any]) -> Exception | None:
        """Send a queued message the way a direct request would have, with the lock held.

        The message has left the list in memory but is still in the stored queue.
        It is dropped from there only after its chat or exchange is saved, so a
        worker that stops in between finds the message still waiting instead of
        losing it. Returns the error when the message could not start.

        A message whose files the daily removal took does not start without them: its chat keeps the message, and the
        failure names the files so the person can attach them again.
        """
        task_id = entry["task_id"]
        message = entry["message"]
        settings = entry.get("chat_settings") or dict(DEFAULT_CHAT_SETTINGS)
        task = self._state.tasks.get(task_id)
        if (task is None) != bool(entry.get("new_chat")):
            print(f"Skipped a queued message for {task_id}: its chat is no longer in the expected state.", flush=True)
            self._sync_message_queue()
            return None
        answers = entry.get("answers_turn_id")
        if answers and (task.get("status") != "waiting_for_input" or task.get("current_turn_id") != answers):
            # The answer was accepted for one question; it must not land on a chat that has moved on.
            print(f"Skipped a queued answer for {task_id}: its question is no longer waiting.", flush=True)
            self._discard_queued_files(entry)
            self._sync_message_queue()
            return None
        turn = {**self._new_turn(message), "turn_id": entry["turn_id"],
                "prompt_attachments": entry.get("prompt_attachments") or [],
                "permission_mode": self._parse_permission_mode(entry)}
        if entry.get("command") in COMMAND_STEPS:
            turn["command"] = entry["command"]
        # A correction that waited keeps its reference: the turn it starts is marked as the correction of that message.
        if entry.get("corrects_turn_id"):
            turn["corrects_turn_id"] = entry["corrects_turn_id"]
        try:
            turn["execution_settings"] = self._resolve_chat_settings(settings, self._read_options())
        except ValueError:
            pass  # The add-on defaults changed while it waited; the run reports the mismatch.
        session_id = str((task or {}).get("session_id") or "")
        self._state.active_task_runners.add(task_id)
        try:
            if task is None:
                self._open_task(task_id, str(entry.get("title") or message[:80]), message, settings, turn)
            else:
                self._open_turn(task_id, task, turn, settings)
            self._sync_message_queue()
            missing = self.missing_upload_names(entry)
            if missing:
                # The daily removal took the files while the message waited, so it must not run without them. The
                # exchange above is saved, so the chat keeps the message, and the failed start names the files.
                raise RuntimeError(QUEUED_FILES_GONE.format(names=", ".join(missing)))
            if task is None:
                self._start_background_task(task_id, message)
            elif not session_id or not self._session_available(session_id):
                raise RuntimeError(SESSION_UNAVAILABLE)
            else:
                reply = correction_input(task.get("turns"), entry.get("corrects_turn_id"), message)
                self._start_background_task(task_id, str(task.get("prompt") or ""), session_id=session_id, reply=reply)
        except Exception as exc:
            return exc
        return None

    def start_next_queued(self, release: str | None = None) -> None:
        """Start the oldest queued messages whose chats are free, until as many chats work as the option allows.

        `release` names the runner that just ended. It is freed in the same step
        that picks the next message, so a direct request cannot start in between.
        A message that cannot start becomes a failed exchange in its chat, and the
        next one is tried. A due restart of the shared host goes first.
        """
        self._check_host_restart()
        while True:
            with self._state.lock:
                if release is not None:
                    self._state.active_task_runners.discard(release)
                    release = None
                index = None if self._full_locked() else self._next_ready_locked()
                if index is None:
                    return
                entry = self._state.message_queue.pop(index)
                failure = self._start_queued_message(entry)
            if failure is not None:
                self._record_background_start_failure(entry["task_id"], failure)

    def queued_message_missing_locked(self) -> Response:
        """Answer for a message that is not in the queue: it is gone, or the stored queue could not be read."""
        try:
            self.queue_payload_locked()
        except OSError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 503
        return jsonify({"ok": False, "error": QUEUED_MESSAGE_GONE}), 404

    def steer_submission(self, task_id: str) -> Response:
        """Add one text to the turn that runs now, as a submission with its own id.

        The body carries the turn id, a submission id, and either the text or a queue id with its revision. Under the
        lock the route checks access and eligibility, refuses a stale edit, and reserves the exact entry durably: the
        reservation is out of dispatch, out of edit and out of removal while the worker waits for Codex. The lock is
        released before the wait. The outcome stays on the source turn, and a repeated submission gives that outcome
        back and writes nothing a second time. The reserved entry is consumed when the text is accepted, and goes back
        to the queue on a definite refusal; on a timeout, or after a restart, it stays out of auto-send until it is
        reconciled or a person resolves it. `corrects_turn_id` names a message of this chat the text corrects; the
        delivery record keeps that reference, and a reference outside this chat is refused.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": "steer must be a JSON object"}), 400
        turn_id = payload.get("turn_id")
        submission_id = payload.get("submission_id")
        if not isinstance(turn_id, str) or not turn_id.strip():
            return jsonify({"ok": False, "error": "turn_id must be text"}), 400
        if not isinstance(submission_id, str) or not submission_id.strip():
            return jsonify({"ok": False, "error": "submission_id must be text"}), 400
        turn_id, submission_id = turn_id.strip(), submission_id.strip()
        if payload.get("attachments"):
            return jsonify({"ok": False, "error": STEER_BLOCKED_ATTACHMENTS}), 409
        if payload.get("command"):
            return jsonify({"ok": False, "error": STEER_BLOCKED_COMMAND}), 409
        if payload.get("choice") is not None:
            return jsonify({"ok": False, "error": STEER_BLOCKED_CHOICE}), 409
        corrects = payload.get("corrects_turn_id")
        has_text, has_queue = "text" in payload, "queue_id" in payload
        if has_text == has_queue:
            return jsonify({"ok": False, "error": "steer takes either the text or a queue_id with its revision"}), 400
        text, queue_id, revision = "", "", 0
        if has_text:
            if not isinstance(payload["text"], str) or not payload["text"].strip():
                return jsonify({"ok": False, "error": "text must be non-empty text"}), 400
            text = payload["text"].strip()
        else:
            if not isinstance(payload["queue_id"], str) or not payload["queue_id"].strip():
                return jsonify({"ok": False, "error": "queue_id must be text"}), 400
            queue_id = payload["queue_id"].strip()
            revision = payload.get("revision")
            if type(revision) is not int or revision < 0:
                return jsonify({"ok": False, "error": "revision is required"}), 400
        wait_slot = (task_id, turn_id, submission_id)
        waiter: threading.Event | None = None
        repeat = False
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            turn = next((item for item in task.get("turns") or [] if item.get("turn_id") == turn_id), None)
            if turn is None:
                return jsonify({"ok": False, "error": "turn not found"}), 404
            record = next((item for item in task_store.steer_records(turn)
                           if item.get("submission_id") == submission_id), None)
            if record is not None:
                # A repeated submission: the recorded outcome goes back, and nothing is written a second time.
                if record.get("state") != STEER_RESERVED:
                    return self._steer_outcome_response(task_id, turn_id, record)
                waiter = self._steer_waits.get(wait_slot)
                if waiter is not None:
                    repeat = True  # The first request is still waiting for Codex; its outcome comes once it lands.
                else:
                    self._settle_stale_reservation_locked(task, turn, task_id, submission_id, record)
                    return self._steer_outcome_response(task_id, turn_id, record)
            else:
                # A new submission: eligibility first, then the durable reservation of the exact entry.
                session = self._state.approval_sessions.get(task_id)
                if (task.get("status") != "running" or task.get("cancellation_requested")
                        or turn_id != task.get("current_turn_id") or session is None):
                    return jsonify({"ok": False, "error": STEER_TURN_REQUIRED}), 409
                if turn.get("command"):
                    return jsonify({"ok": False, "error": STEER_BLOCKED_COMMAND}), 409
                if correction_stale(task, corrects):
                    return jsonify({"ok": False, "error": CORRECTION_STALE_TURN}), 409
                mode = self._exchange_mode(task)
                if (mode != self._parse_permission_mode({}, task) or payload.get("permission_mode", mode) != mode
                        or turn.get("permission_mode", mode) != mode
                        or "chat_settings" in payload and payload["chat_settings"] != task.get("chat_settings")):
                    return jsonify({"ok": False, "error": STEER_BLOCKED_SETTINGS}), 409
                entry = None
                if has_queue:
                    entry = next((item for item in self._state.message_queue if item["queue_id"] == queue_id), None)
                    if entry is None:
                        return self.queued_message_missing_locked()
                    blocked = self._queued_steer_refusal_locked(task_id, task, turn, entry, revision)
                    if blocked is not None:
                        return blocked
                    text = str(entry["message"])
                    corrects = entry.get("corrects_turn_id") or corrects  # A queued correction stays one.
                sent = correction_input(task.get("turns"), corrects, text)
                waiter = threading.Event()
                self._steer_waits[wait_slot] = waiter
                failure = self._reserve_steer_locked(task, turn, task_id, turn_id, submission_id, text, queue_id, entry,
                                                     corrects or "")
                if failure is not None:
                    return failure
        if repeat:
            # The lock is released before the wait, as the wait for Codex is.
            return self._await_steer(task_id, turn_id, submission_id, waiter)
        on_late = lambda late_reply: self._reconcile_late_steer(task_id, turn_id, submission_id, queue_id, text, late_reply)
        try:
            state = self._steer_state_of(self._call_session_steer(session, sent, on_late))
        except (LookupError, ValueError):
            state = STEER_REFUSED  # The chat or the turn is gone: a definite refusal, the entry goes back.
        try:
            return self._settle_steer(task_id, turn_id, submission_id, state, queue_id, text)
        finally:
            with self._state.lock:
                self._steer_waits.pop(wait_slot, None)
            waiter.set()

    def _queued_steer_refusal_locked(
        self, task_id: str, task: dict[str, Any], turn: dict[str, Any], entry: dict[str, Any], revision: int,
    ) -> tuple[Response, int] | None:
        """Return a 409 refusal when a queued entry cannot be promoted into the running turn; call with lock held."""
        if entry["task_id"] != task_id:
            return jsonify({"ok": False, "error": STEER_OTHER_CHAT}), 409
        marker = entry.get("steer")
        if isinstance(marker, dict):
            error = STEER_UNCONFIRMED_EDIT if marker.get("state") == STEER_UNCONFIRMED else STEER_ALREADY_DELIVERING
            return jsonify({"ok": False, "error": error}), 409
        if entry.get("revision", 0) != revision:
            return jsonify({"ok": False, "error": STEER_STALE_REVISION}), 409
        if entry.get("prompt_attachments"):
            return jsonify({"ok": False, "error": STEER_BLOCKED_ATTACHMENTS}), 409
        if entry.get("command"):
            return jsonify({"ok": False, "error": STEER_BLOCKED_COMMAND}), 409
        if entry.get("answers_turn_id"):
            return jsonify({"ok": False, "error": STEER_BLOCKED_CHOICE}), 409
        if not str(entry.get("message") or "").strip():
            return jsonify({"ok": False, "error": "The message has no text to add."}), 409
        turn_mode = str(turn.get("permission_mode") or task.get("permission_mode") or "default")
        if self._parse_permission_mode(entry, task) != turn_mode:
            return jsonify({"ok": False, "error": STEER_BLOCKED_SETTINGS}), 409
        if isinstance(turn.get("execution_settings"), dict) and isinstance(entry.get("chat_settings"), dict):
            try:
                entry_exec = self._resolve_chat_settings(entry["chat_settings"], self._read_options())
            except ValueError:
                return jsonify({"ok": False, "error": STEER_BLOCKED_SETTINGS}), 409
            if entry_exec != turn["execution_settings"]:
                return jsonify({"ok": False, "error": STEER_BLOCKED_SETTINGS}), 409
        return None

    @staticmethod
    def _call_session_steer(session: Any, text: str, on_late: Callable[[Any], None]) -> Any:
        """Pass on_late when the session accepts it; stubs with a single parameter still receive only text."""
        params = inspect.signature(session.steer).parameters
        if "on_late" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return session.steer(text, on_late=on_late)
        return session.steer(text)

    @staticmethod
    def _steer_state_of(reply: Any) -> str:
        """Read Codex's answer to one steer: acceptance, the wait that got no answer, or a definite refusal."""
        error = reply.get("error") if isinstance(reply, dict) else None
        if not isinstance(error, dict):
            return STEER_DELIVERED
        if str(error.get("message") or "") in (STEER_NO_ANSWER, STEER_LOST):
            return STEER_UNCONFIRMED
        return STEER_REFUSED

    def _reserve_steer_locked(self, task: dict[str, Any], turn: dict[str, Any], task_id: str, turn_id: str,
                              submission_id: str, text: str, queue_id: str, entry: dict[str, Any] | None,
                              corrects_turn_id: str = ""
                              ) -> tuple[Response, int] | None:
        """Reserve the exact entry for one steer submission, durably; call with the lock held.

        The queue marker is saved first and the record on the turn second, so a worker that stops in between leaves
        the entry out of auto-send rather than sending it a second time. A failed save puts the reservation back
        exactly as it was, and returns the error response; None means the entry is reserved.
        """
        wait_slot = (task_id, turn_id, submission_id)
        if entry is not None:
            entry["steer"] = {"submission_id": submission_id, "state": STEER_RESERVED}
            try:
                self._save_message_queue()
            except OSError:
                entry.pop("steer", None)
                self._steer_waits.pop(wait_slot, None)
                return jsonify({"ok": False, "error": "Could not save the queued message. Try again."}), 500
        if not isinstance(turn.get(task_store.STEER_FIELD), list):
            turn[task_store.STEER_FIELD] = []
        record = {"submission_id": submission_id, "text": text, "state": STEER_RESERVED,
                  "queue_id": queue_id or None, "created_at": self._utc_now()}
        if corrects_turn_id:
            # A correction carried into the running turn keeps its reference on the delivery record.
            record["corrects_turn_id"] = corrects_turn_id
        turn[task_store.STEER_FIELD].append(record)
        try:
            task_dir = self._get_task_dir(task_id)
            task_dir.mkdir(parents=True, exist_ok=True)
            task_store.atomic_json_write(task_dir / "task.json", task)
        except OSError:
            turn[task_store.STEER_FIELD].pop()
            if entry is not None:
                entry.pop("steer", None)
                try:
                    self._save_message_queue()
                except OSError as exc:
                    print(f"Could not save the message queue after a failed steer save for {task_id}: {exc}", flush=True)
            self._steer_waits.pop(wait_slot, None)
            return jsonify({"ok": False, "error": "Could not save the conversation. Try again."}), 500
        return None

    def _settle_stale_reservation_locked(self, task: dict[str, Any], turn: dict[str, Any], task_id: str,
                                         submission_id: str, record: dict[str, Any]) -> None:
        """Settle a reservation no wait holds as unconfirmed, so a repeated submission gets an answer; lock held.

        Only a wait that died without settling leaves one; the queue load reconciles such records by itself.
        """
        record["state"] = STEER_UNCONFIRMED
        queue_id = str(record.get("queue_id") or "")
        entry = (next((item for item in self._state.message_queue if item["queue_id"] == queue_id), None)
                 if queue_id else None)
        if entry is not None:
            entry["steer"] = {"submission_id": submission_id, "state": STEER_UNCONFIRMED}
            try:
                self._save_message_queue()
            except OSError as exc:
                print(f"Could not save the message queue after a stale steer settle for {task_id}: {exc}", flush=True)
        try:
            task_dir = self._get_task_dir(task_id)
            task_dir.mkdir(parents=True, exist_ok=True)
            task_store.atomic_json_write(task_dir / "task.json", task)
        except OSError as exc:
            print(f"Could not save the conversation after a stale steer settle for {task_id}: {exc}", flush=True)

    def _await_steer(self, task_id: str, turn_id: str, submission_id: str, waiter: threading.Event) -> Response:
        """Answer a repeated submission while its first request still waits: wait for it, then give the outcome back."""
        waiter.wait(STEER_TIMEOUT + 10)  # The first request settles within its own wait; this only guards a stuck one.
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            turn = next((item for item in (task or {}).get("turns") or [] if item.get("turn_id") == turn_id), None)
            record = next((item for item in task_store.steer_records(turn or {})
                           if item.get("submission_id") == submission_id), None)
            if record is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            if record.get("state") == STEER_RESERVED:
                self._settle_stale_reservation_locked(task, turn, task_id, submission_id, record)
            return self._steer_outcome_response(task_id, turn_id, record)

    def _apply_steer_queue_outcome_locked(
        self, task_id: str, submission_id: str, state: str, entry: dict[str, Any], chat: dict[str, Any] | None,
    ) -> bool:
        """Consume, return, or keep unconfirmed one reserved queue entry; return whether dispatch should run. Lock held."""
        if state == STEER_DELIVERED:
            index = self._state.message_queue.index(entry)
            self._state.message_queue.pop(index)
            try:
                self._save_message_queue()
            except OSError as exc:
                print(f"Could not save the message queue after a steer delivery for {task_id}: {exc}", flush=True)
            self._discard_queued_files(entry)
            return False
        if state == STEER_REFUSED and chat is None:
            self._state.message_queue.remove(entry)
            try:
                self._save_message_queue()
            except OSError as exc:
                print(f"Could not save the message queue after a steer refusal for {task_id}: {exc}", flush=True)
            self._discard_queued_files(entry)
            return False
        if state == STEER_REFUSED:
            entry.pop("steer", None)
            try:
                self._save_message_queue()
            except OSError as exc:
                print(f"Could not save the message queue after a steer refusal for {task_id}: {exc}", flush=True)
            return chat.get("status") != "cancelled"
        entry["steer"] = {"submission_id": submission_id, "state": STEER_UNCONFIRMED}
        try:
            self._save_message_queue()
        except OSError as exc:
            print(f"Could not save the message queue after a steer wait for {task_id}: {exc}", flush=True)
        return False

    def _record_steer_activity(self, task_id: str, submission_id: str, state: str, text: str) -> None:
        """Record or update one steer delivery step in the running exchange's ordinary activity history."""
        label = STEER_OUTCOME_STEPS.get(state, state)
        step = TEXT_PASSWORD_RE.sub(r"\1[redacted]", self._redact(f"{label}: {text}"))
        limit = worker_constants.ACTIVITY_TEXT_MAX
        if len(step) > limit:
            step = step[:limit].rstrip() + "…"
        self._append_activity_step(task_id, {
            "id": f"steer:{submission_id}", "kind": "notice",
            "status": "done" if state == STEER_DELIVERED else "failed", "text": step})

    def _reconcile_late_steer(
        self, task_id: str, turn_id: str, submission_id: str, queue_id: str, text: str, reply: Any,
    ) -> None:
        """Reconcile a steer reply received after the initial wait timed out."""
        state = self._steer_state_of(reply)
        if state == STEER_UNCONFIRMED:
            return
        put_back = False
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            turn = next((item for item in (task or {}).get("turns") or [] if item.get("turn_id") == turn_id), None)
            record = next((item for item in task_store.steer_records(turn or {})
                           if item.get("submission_id") == submission_id), None)
            if record is None or record.get("state") not in (STEER_RESERVED, STEER_UNCONFIRMED):
                return
            record["state"] = state
            try:
                task_dir = self._get_task_dir(task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                task_store.atomic_json_write(task_dir / "task.json", task)
            except OSError as exc:
                print(f"Could not save the conversation after a late steer reply for {task_id}: {exc}", flush=True)
                record["state"] = STEER_UNCONFIRMED
                state = STEER_UNCONFIRMED
            if queue_id:
                entry = next((item for item in self._state.message_queue if item["queue_id"] == queue_id), None)
                marker = entry.get("steer") if isinstance(entry, dict) else None
                if entry is not None and isinstance(marker, dict) and marker.get("submission_id") == submission_id:
                    put_back = self._apply_steer_queue_outcome_locked(task_id, submission_id, state, entry, task)
            if self._state.task_activity.get(task_id, {}).get("turn_id") == turn_id:
                self._record_steer_activity(task_id, submission_id, state, text)
        if put_back:
            self._start_next_queued()

    def _settle_steer(self, task_id: str, turn_id: str, submission_id: str, state: str, queue_id: str,
                      text: str) -> Response:
        """Settle one steer submission: the state on its turn, the reserved entry consumed or put back, the record
        saved, and the outcome reported through the ordinary activity history. The wait for Codex is over.
        """
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            turn = next((item for item in (task or {}).get("turns") or [] if item.get("turn_id") == turn_id), None)
            record = next((item for item in task_store.steer_records(turn or {})
                           if item.get("submission_id") == submission_id), None)
            if record is not None and record.get("state") != STEER_RESERVED:
                return self._steer_outcome_response(task_id, turn_id, record)
            put_back = False
            if record is not None and task is not None:
                record["state"] = state
                try:
                    task_dir = self._get_task_dir(task_id)
                    task_dir.mkdir(parents=True, exist_ok=True)
                    task_store.atomic_json_write(task_dir / "task.json", task)
                except OSError as exc:
                    print(f"Could not save the conversation after a steer delivery for {task_id}: {exc}", flush=True)
                    record["state"] = STEER_UNCONFIRMED
                    state = STEER_UNCONFIRMED
            else:
                state = STEER_UNCONFIRMED
            if queue_id:
                entry = next((item for item in self._state.message_queue if item["queue_id"] == queue_id), None)
                if entry is not None:
                    put_back = self._apply_steer_queue_outcome_locked(task_id, submission_id, state, entry, task)
            if self._state.task_activity.get(task_id, {}).get("turn_id") == turn_id:
                self._record_steer_activity(task_id, submission_id, state, text)
        if put_back:
            self._start_next_queued()
        if record is None:
            record = {"submission_id": submission_id, "text": text, "state": state, "queue_id": queue_id or None,
                      "created_at": ""}
        return self._steer_outcome_response(task_id, turn_id, record)

    def _steer_outcome_response(self, task_id: str, turn_id: str, record: dict[str, Any]) -> Response:
        """Answer a steer submission with its delivery record: one shape for a new submission and a repeated one."""
        return jsonify({"ok": True, "task_id": task_id, "turn_id": turn_id,
                        "submission_id": record.get("submission_id"), "state": record.get("state"),
                        "text": record.get("text", ""), "queue_id": record.get("queue_id"),
                        "corrects_turn_id": record.get("corrects_turn_id", ""),
                        "created_at": record.get("created_at", "")})
