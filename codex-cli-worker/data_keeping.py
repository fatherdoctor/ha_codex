"""Backup and chat retention rules and background cleanup loops.

This module never imports server: DataKeeping receives small reader functions that read the worker's names at
the moment of the call, so a test that replaces a name on server reaches this code too. Backup locks, constants,
and the chat-deletion pass that touches the message queue stay in server.py.
"""
from __future__ import annotations

import json
import math
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import retention
import task_store


class DataKeeping:
    """Retention calculation and backup/attachment cleanup loops."""

    def __init__(
        self,
        *,
        data_root: Callable[[], Path],
        task_root: Callable[[], Path],
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        backup_cleanup_lock: Callable[[], Any],
        task_id_re: Callable[[], Any],
        turn_id_re: Callable[[], Any],
        working_files: Callable[[], tuple[str, ...]],
        backup_artifacts: Callable[[], tuple[str, ...]],
        retention_times_name: Callable[[], str],
        backup_cleanup_interval_seconds: Callable[[], int],
        attachment_cleanup_interval_seconds: Callable[[], int],
        time_module: Callable[[], Any],
        read_options: Callable[[], dict[str, Any]],
        redact: Callable[[str], str],
        backup_retention_days: Callable[[], int],
        active_task_ids_locked: Callable[[], set[str]],
        drop_credential_backups: Callable[[Path], None],
        get_task_dir: Callable[[str], Path],
        schedule_service: Callable[[], Any],
        cleanup_attachments: Callable[[], int],
        timestamp_seconds_fn: Callable[[Any], float | None],
        ended_before_fn: Callable[[dict[str, Any], float], bool],
        remove_run_artifacts_fn: Callable[[Path, tuple[str, ...]], None],
        cleanup_backups_fn: Callable[[], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._data_root = data_root
        self._task_root = task_root
        self._tasks = tasks
        self._lock = lock
        self._backup_cleanup_lock = backup_cleanup_lock
        self._task_id_re = task_id_re
        self._turn_id_re = turn_id_re
        self._working_files = working_files
        self._backup_artifacts = backup_artifacts
        self._retention_times_name = retention_times_name
        self._backup_cleanup_interval_seconds = backup_cleanup_interval_seconds
        self._attachment_cleanup_interval_seconds = attachment_cleanup_interval_seconds
        self._time = time_module
        self._read_options = read_options
        self._redact = redact
        self._backup_retention_days = backup_retention_days
        self._active_task_ids_locked = active_task_ids_locked
        self._drop_credential_backups = drop_credential_backups
        self._get_task_dir = get_task_dir
        self._schedule_service = schedule_service
        self._cleanup_attachments = cleanup_attachments
        self._timestamp_seconds = timestamp_seconds_fn
        self._ended_before = ended_before_fn
        self._remove_run_artifacts = remove_run_artifacts_fn
        self._cleanup_backups = cleanup_backups_fn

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
        ended = self._timestamp_seconds(record.get("completed_at") or record.get("updated_at") or record.get("created_at"))
        return ended is not None and ended <= cutoff

    def cleanup_backups(self) -> None:
        """Delete the backups of exchanges that ended longer ago than the retention setting.

        The age counts from the end of the exchange, not from file dates, which a
        copy can inherit from its original. The exchange that is running is skipped.
        """
        if not self._backup_cleanup_lock().acquire(blocking=False):
            return
        try:
            cutoff = self._time().time() - self._backup_retention_days() * 86400
            root = self._task_root()
            finished: list[tuple[str, str, bool]] = []
            with self._lock():
                active = self._active_task_ids_locked()
                for task_id, task in self._tasks().items():
                    if self._task_id_re().fullmatch(task_id) is None:
                        continue
                    running = task_id in active or task.get("status") in {"queued", "running"}
                    turns = task["turns"] if "turns" in task else []
                    # A chat from before conversation history keeps the files of its early
                    # exchanges in the chat's own folder, also after it was continued.
                    early = [turn for turn in turns if str(turn.get("turn_id") or "").startswith("legacy")] if "turns" in task else [task]
                    if early and not task.get("backups_removed") and not (running and not task.get("current_turn_id")):
                        finished.append((task_id, "", self._ended_before(early[-1], cutoff)))
                    for turn in turns:
                        turn_id = str(turn.get("turn_id") or "")
                        if turn.get("backups_removed") or self._turn_id_re().fullmatch(turn_id) is None:
                            continue
                        if running and turn_id == task.get("current_turn_id"):
                            continue
                        finished.append((task_id, turn_id, self._ended_before(turn, cutoff)))
            expired: dict[str, set[str]] = {}
            for task_id, turn_id, old in finished:
                run_dir = root / task_id / "turns" / turn_id if turn_id else root / task_id
                self._remove_run_artifacts(run_dir, self._working_files())
                # A stopped exchange, or one a restart cut off, never reached the deletion in run_task.
                self._drop_credential_backups(run_dir)
                if old:
                    self._remove_run_artifacts(run_dir, self._backup_artifacts())
                    expired.setdefault(task_id, set()).add(turn_id)
            for task_id, turn_ids in expired.items():
                with self._lock():
                    task = self._tasks().get(task_id)
                    if task is None:
                        continue
                    # Saved in place: this must not move the chat in the recent list.
                    if "" in turn_ids:
                        task["backups_removed"] = True
                    for turn in task.get("turns") or []:
                        if turn.get("turn_id") in turn_ids:
                            turn["backups_removed"] = True
                    try:
                        task_store.atomic_json_write(self._get_task_dir(task_id) / "task.json", task)
                    except OSError as exc:
                        print(f"Could not record the backup cleanup for {task_id}: {self._redact(str(exc))}", flush=True)
        finally:
            self._backup_cleanup_lock().release()

    def chat_retention_days(self, options: dict[str, Any] | None = None) -> int:
        """Return after how many days without a message a chat is deleted (the chat_retention_days option)."""
        return retention.retention_days(self._read_options() if options is None else options)

    def scheduled_chat_activity(self) -> dict[str, float] | None:
        """Return the chats that schedules keep in use (see retention.scheduled_activity), or None if unreadable.

        The deletion pass skips its run on None: a chat a schedule still uses must never be deleted on a guess.
        """
        try:
            store = self._schedule_service().engine().store
            return retention.scheduled_activity(store.schedules(), store.runs())
        except Exception as exc:
            print(f"Chat retention could not read the schedules: {self._redact(str(exc))}", flush=True)
            return None

    def retention_times(self) -> tuple[float, float]:
        """Return the saved (last_pass, not_before); 0 for a time that is not there, both 0 when the file is damaged."""
        try:
            stored = json.loads((self._data_root() / self._retention_times_name()).read_text(encoding="utf-8"))
            times = float(stored["last_pass"]), float(stored.get("not_before", 0))
            return times if all(math.isfinite(value) for value in times) else (0.0, 0.0)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return 0.0, 0.0

    def attachment_cleanup_loop(self) -> None:
        """Remove old attachments when the worker starts, then once a day."""
        while True:
            try:
                self._cleanup_attachments()
            except Exception as exc:
                print(f"Attachment cleanup failed: {self._redact(str(exc))}", flush=True)
            self._time().sleep(self._attachment_cleanup_interval_seconds())

    def backup_cleanup_loop(self) -> None:
        """Clean up when the worker starts, and keep doing so while it sits idle."""
        while True:
            try:
                self._cleanup_backups()
            except Exception as exc:
                print(f"Backup cleanup failed: {self._redact(str(exc))}", flush=True)
            self._time().sleep(self._backup_cleanup_interval_seconds())
