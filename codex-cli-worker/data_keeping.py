"""Backup and chat retention rules and background cleanup loops.

This module never imports server: DataKeeping receives the folders, the state, the chat store, and small reader
functions that read the worker's names at the moment of the call, so a test that replaces one of those names on
server reaches this code too. The active chat ids, the removal of secret copies and the attachment cleanup are plain
functions of task_records and uploads, read at the moment of the call: a test replaces them there. DataKeeping calls
its own methods directly, so a test replaces those on the instance. Backup locks, constants, and the chat-deletion
pass that touches the message queue are not here.
"""
from __future__ import annotations

import json
import math
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import retention
import task_records
import task_store
import uploads
import worker_constants
from worker_constants import BACKUP_ARTIFACTS, RETENTION_TIMES_NAME, TASK_ID_RE, WORKING_FILES
from worker_state import WorkerPaths, WorkerState


class DataKeeping:
    """Retention calculation and backup/attachment cleanup loops."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        store: task_store.TaskStore,
        task_root: Callable[[], Path],
        read_options: Callable[[], dict[str, Any]],
        redact: Callable[[str], str],
        backup_retention_days: Callable[[], int],
        schedule_service: Callable[[], Any],
    ) -> None:
        """Keep the folders, the state, the store and the readers; each reader reads its name in server.py at the call.

        schedule_service answers None while the worker only serves its recovery page after a failed start.
        """
        self._paths = paths
        self._state = state
        self._store = store
        self._task_root = task_root
        self._read_options = read_options
        self._redact = redact
        self._backup_retention_days = backup_retention_days
        self._schedule_service = schedule_service

    def remove_run_artifacts(self, run_dir: Path, names: tuple[str, ...]) -> None:
        """Delete the named files and folders of one exchange, without following links."""
        for name in names:
            target = run_dir / name
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
            except OSError as exc:
                print(f"Could not remove {target}: {self._redact(str(exc))}", flush=True)

    def timestamp_seconds(self, value: Any) -> float | None:
        """Read a saved ISO timestamp as seconds since the epoch, or None when it is not one."""
        try:
            return datetime.fromisoformat(str(value)).timestamp()
        except ValueError:
            return None

    def ended_before(self, record: dict[str, Any], cutoff: float) -> bool:
        """Whether an exchange ended before the given time; one without a readable time did not."""
        ended = self.timestamp_seconds(record.get("completed_at") or record.get("updated_at") or record.get("created_at"))
        return ended is not None and ended <= cutoff

    def cleanup_backups(self) -> None:
        """Delete the backups of exchanges that ended longer ago than the retention setting.

        The age counts from the end of the exchange, not from file dates, which a
        copy can inherit from its original. The exchange that is running is skipped.
        """
        if not self._state.backup_cleanup_lock.acquire(blocking=False):
            return
        try:
            cutoff = time.time() - self._backup_retention_days() * 86400
            root = self._task_root()
            finished: list[tuple[str, str, bool]] = []
            with self._state.lock:
                active = task_records.active_task_ids_locked(self._state)
                for task_id, task in self._state.tasks.items():
                    if TASK_ID_RE.fullmatch(task_id) is None:
                        continue
                    running = task_id in active or task.get("status") in {"queued", "running"}
                    turns = task["turns"] if "turns" in task else []
                    # A chat from before conversation history keeps the files of its early
                    # exchanges in the chat's own folder, also after it was continued.
                    early = [turn for turn in turns if str(turn.get("turn_id") or "").startswith("legacy")] if "turns" in task else [task]
                    if early and not task.get("backups_removed") and not (running and not task.get("current_turn_id")):
                        finished.append((task_id, "", self.ended_before(early[-1], cutoff)))
                    for turn in turns:
                        turn_id = str(turn.get("turn_id") or "")
                        if turn.get("backups_removed") or task_store.TURN_ID_RE.fullmatch(turn_id) is None:
                            continue
                        if running and turn_id == task.get("current_turn_id"):
                            continue
                        finished.append((task_id, turn_id, self.ended_before(turn, cutoff)))
            expired: dict[str, set[str]] = {}
            for task_id, turn_id, old in finished:
                run_dir = root / task_id / "turns" / turn_id if turn_id else root / task_id
                self.remove_run_artifacts(run_dir, WORKING_FILES)
                # A stopped exchange, or one a restart cut off, never reached the deletion in run_task.
                task_records.drop_credential_backups(run_dir)
                if old:
                    self.remove_run_artifacts(run_dir, BACKUP_ARTIFACTS)
                    expired.setdefault(task_id, set()).add(turn_id)
            for task_id, turn_ids in expired.items():
                with self._state.lock:
                    task = self._state.tasks.get(task_id)
                    if task is None:
                        continue
                    # Saved in place: this must not move the chat in the recent list.
                    if "" in turn_ids:
                        task["backups_removed"] = True
                    for turn in task.get("turns") or []:
                        if turn.get("turn_id") in turn_ids:
                            turn["backups_removed"] = True
                    try:
                        task_store.atomic_json_write(self._store.task_dir(task_id) / "task.json", task)
                    except OSError as exc:
                        print(f"Could not record the backup cleanup for {task_id}: {self._redact(str(exc))}", flush=True)
        finally:
            self._state.backup_cleanup_lock.release()

    def chat_retention_days(self, options: dict[str, Any] | None = None) -> int:
        """Return after how many days without a message a chat is deleted (the chat_retention_days option)."""
        return retention.retention_days(self._read_options() if options is None else options)

    def scheduled_chat_activity(self) -> dict[str, float] | None:
        """Return the chats that schedules keep in use (see retention.scheduled_activity), or None if unreadable.

        The deletion pass skips its run on None: a chat a schedule still uses must never be deleted on a guess.
        After a failed start there is no schedule service, and the schedules are not opened.
        """
        try:
            service = self._schedule_service()
            if service is None:
                return None
            store = service.engine().store
            return retention.scheduled_activity(store.schedules(), store.runs())
        except Exception as exc:
            print(f"Chat retention could not read the schedules: {self._redact(str(exc))}", flush=True)
            return None

    def retention_times(self) -> tuple[float, float]:
        """Return the saved (last_pass, not_before); 0 for a time that is not there, both 0 when the file is damaged."""
        try:
            stored = json.loads((self._paths.data_root / RETENTION_TIMES_NAME).read_text(encoding="utf-8"))
            times = float(stored["last_pass"]), float(stored.get("not_before", 0))
            return times if all(math.isfinite(value) for value in times) else (0.0, 0.0)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return 0.0, 0.0

    def retention_context(self) -> tuple[float, int, dict[str, float], float] | None:
        """What the deletion warning needs (now, days, schedule facts, the end of a wait after a stop), read once per
        request; None if the schedules are unreadable."""
        scheduled = self.scheduled_chat_activity()
        if scheduled is None:
            return None
        return time.time(), self.chat_retention_days(), scheduled, self.retention_times()[1]

    def attachment_cleanup_loop(self) -> None:
        """Remove old attachments when the worker starts, then once a day."""
        while True:
            try:
                uploads.cleanup_attachments(self._paths)
            except Exception as exc:
                print(f"Attachment cleanup failed: {self._redact(str(exc))}", flush=True)
            time.sleep(worker_constants.ATTACHMENT_CLEANUP_INTERVAL_SECONDS)

    def backup_cleanup_loop(self) -> None:
        """Clean up when the worker starts, and keep doing so while it sits idle."""
        while True:
            try:
                self.cleanup_backups()
            except Exception as exc:
                print(f"Backup cleanup failed: {self._redact(str(exc))}", flush=True)
            time.sleep(worker_constants.BACKUP_CLEANUP_INTERVAL_SECONDS)
