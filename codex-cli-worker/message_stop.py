"""Task cancellation, sign-in failure tracking, and launch failure reporting.

This module never imports server or the other split message modules: MessageStop receives small reader functions
that read the worker's names at the moment of the call, so a test that replaces a name on server reaches this code
too. State, locks, and constants stay in server.py.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

import task_store


class MessageStop:
    """Cancellation, sign-in error attribution, and launch/phone-hold failure recording."""

    def __init__(
        self,
        *,
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        store: Callable[[], Any],
        approval_sessions: Callable[[], dict[str, Any]],
        running_processes: Callable[[], dict[str, Any]],
        active_task_runners: Callable[[], set[str]],
        sign_in_check_lock: Callable[[], Any],
        task_sign_in_signatures: Callable[[], dict[str, Any]],
        task_log_starts: Callable[[], dict[str, int]],
        cancellable_task_statuses: Callable[[], frozenset[str]],
        cancelled_task_summary: Callable[[], str],
        empty_config_check: Callable[[], dict[str, str]],
        task_log_line_re: Callable[[], re.Pattern[str]],
        sign_in_log_streams: Callable[[], frozenset[str]],
        signature_now: Callable[[], Any],
        codex_binary: Callable[[], str],
        sign_in_expired_summary: Callable[[], str],
        phone_has_chat: Callable[[], str],
        os_module: Callable[[], Any],
        redact: Callable[[str], str],
        save_task_index: Callable[[], None],
        task_waits_on_owner: Callable[[dict[str, Any]], bool],
        utc_now: Callable[[], str],
        dismiss_wait_notice_async: Callable[[str], None],
        fire_ha_event: Callable[[str, dict[str, Any]], tuple[bool, str]],
        refresh_usage_status_async: Callable[..., None],
        get_task_dir: Callable[[str], Path],
        auth_signature: Callable[[], Any],
        sign_in_rejected: Callable[[Any], bool],
        record_sign_in_check: Callable[[str, Any], None],
        record_diagnostic: Callable[..., Any],
        task_cancellation_requested: Callable[[str], bool],
        write_task_log: Callable[[str, str, str], None],
        update_task: Callable[..., bool],
        notify_task_outcome: Callable[..., None],
        close_stopped_session_fn: Callable[[str], None],
        save_stopped_task_fn: Callable[[str, dict[str, Any]], None],
        take_task_sign_in_fn: Callable[..., Any],
        task_log_error_text_fn: Callable[[str], str],
        task_failed_on_sign_in_fn: Callable[..., bool],
        fail_task_launch_fn: Callable[..., None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._tasks = tasks
        self._lock = lock
        self._store = store
        self._approval_sessions = approval_sessions
        self._running_processes = running_processes
        self._active_task_runners = active_task_runners
        self._sign_in_check_lock = sign_in_check_lock
        self._task_sign_in_signatures = task_sign_in_signatures
        self._task_log_starts = task_log_starts
        self._cancellable_task_statuses = cancellable_task_statuses
        self._cancelled_task_summary = cancelled_task_summary
        self._empty_config_check = empty_config_check
        self._task_log_line_re = task_log_line_re
        self._sign_in_log_streams = sign_in_log_streams
        self._signature_now = signature_now
        self._codex_binary = codex_binary
        self._sign_in_expired_summary = sign_in_expired_summary
        self._phone_has_chat = phone_has_chat
        self._os = os_module
        self._redact = redact
        self._save_task_index = save_task_index
        self._task_waits_on_owner = task_waits_on_owner
        self._utc_now = utc_now
        self._dismiss_wait_notice_async = dismiss_wait_notice_async
        self._fire_ha_event = fire_ha_event
        self._refresh_usage_status_async = refresh_usage_status_async
        self._get_task_dir = get_task_dir
        self._auth_signature = auth_signature
        self._sign_in_rejected = sign_in_rejected
        self._record_sign_in_check = record_sign_in_check
        self._record_diagnostic = record_diagnostic
        self._task_cancellation_requested = task_cancellation_requested
        self._write_task_log = write_task_log
        self._update_task = update_task
        self._notify_task_outcome = notify_task_outcome
        self._close_stopped_session = close_stopped_session_fn
        self._save_stopped_task = save_stopped_task_fn
        self._take_task_sign_in = take_task_sign_in_fn
        self._task_log_error_text = task_log_error_text_fn
        self._task_failed_on_sign_in = task_failed_on_sign_in_fn
        self._fail_task_launch = fail_task_launch_fn

    def close_stopped_session(self, task_id: str) -> None:
        """Close the live session of a stopped chat, which ends Codex's work for it; call with the lock held.

        A closed session stays closed, so a repeated Stop may call this again. The close also saves the expired
        permission requests; when that fails, the session is closed all the same.
        """
        session = self._approval_sessions().get(task_id)
        if session is None:
            return
        try:
            session.close()
        except OSError as exc:
            print(f"Could not save the permission requests of stopped task {task_id}: {self._redact(str(exc))}",
                  flush=True)

    def save_stopped_task(self, task_id: str, task: dict[str, Any]) -> None:
        """Save a stopped chat and the task index; a failed save is logged, because Stop must go on without it."""
        try:
            self._store().write_task(task_id, task)
            self._save_task_index()
        except OSError as exc:
            print(f"Could not save stopped task {task_id}: {self._redact(str(exc))}", flush=True)

    def request_task_cancellation(
        self,
        task_id: str,
    ) -> tuple[bool, Any, str]:
        """Atomically make cancellation the task's terminal outcome.

        The live session is closed before anything is saved, so Codex stops also when the disk is full.
        """
        with self._lock():
            task = self._tasks().get(task_id)
            if task is None:
                return False, None, "task not found"

            status = str(task.get("status") or "")
            if task.get("cancellation_requested"):
                self._close_stopped_session(task_id)
                return True, self._running_processes().get(task_id), ""
            if status not in self._cancellable_task_statuses():
                return False, None, f"task is not active (status={status or 'unknown'})"

            waited = self._task_waits_on_owner(task)
            now = self._utc_now()
            completed_at = str(task.get("completed_at") or now)
            task["cancellation_requested"] = True
            task["updated_at"] = now
            task_store.record_result(
                task,
                {
                    "status": "cancelled",
                    "completed_at": completed_at,
                    "returncode": None,
                    "summary": self._cancelled_task_summary(),
                    "question": "",
                    "details": "",
                    "error": "",
                    "changes": {"added": [], "changed": [], "deleted": []},
                    "validation_errors": [],
                    "lovelace_results": [],
                    "attachments": [],
                    "config_check": dict(self._empty_config_check()),
                    "recovery_files": [],
                    "backups": [],
                },
                task["updated_at"],
            )
            proc = self._running_processes().get(task_id)
            self._close_stopped_session(task_id)
            self._save_stopped_task(task_id, task)
        if waited:
            # A stopped chat no longer waits for a permission decision.
            self._dismiss_wait_notice_async(task_id)
        return True, proc, ""

    def publish_cancelled_task_outcome(self, task_id: str, returncode: int | None = None) -> bool:
        """Publish one, and only one, final cancelled task event."""
        with self._lock():
            task = self._tasks().get(task_id)
            if not task or not task.get("cancellation_requested"):
                return False
            if task.get("cancellation_event_emitted"):
                return False

            task["cancellation_event_emitted"] = True
            task["updated_at"] = self._utc_now()
            task_store.record_result(task, {} if returncode is None else {"returncode": returncode}, task["updated_at"])
            self._save_stopped_task(task_id, task)
            final_task = dict(task)

        changes = final_task.get("changes") or {"added": [], "changed": [], "deleted": []}
        validation_errors = final_task.get("validation_errors") or []
        lovelace_results = final_task.get("lovelace_results") or []
        summary = self._cancelled_task_summary()
        event_data = {
            "task_id": task_id,
            "status": "cancelled",
            "codex_status": "cancelled",
            "summary": summary,
            "question": "",
            "details": "",
            "returncode": final_task.get("returncode"),
            "session_id": str(final_task.get("session_id") or ""),
            "completed_at": str(final_task.get("completed_at") or ""),
            "changes": changes,
            "validation_errors": validation_errors,
            "lovelace_results": lovelace_results,
            "attachments": [],
            "config_check": dict(self._empty_config_check()),
            "recovery_files": [],
            "backups": [],
            "response": {
                "status": "cancelled",
                "summary": summary,
                "question": "",
                "details": "",
            },
        }
        ok, detail = self._fire_ha_event("codex_cli_task_result", event_data)
        if not ok:
            print(f"Codex task result event failed: {detail}", flush=True)
        # No notification: the owner cancels a task on purpose, so the cancel does not need the owner.
        self._refresh_usage_status_async(force=True)
        return True

    def note_task_sign_in(self, task_id: str) -> None:
        """Note the sign-in and the log length a task's exchange starts with, so a refusal is tied to that sign-in."""
        try:
            log_start = (self._get_task_dir(task_id) / "codex.log").stat().st_size
        except OSError:
            log_start = 0  # No log yet.
        with self._sign_in_check_lock():
            self._task_sign_in_signatures()[task_id] = self._auth_signature()
            self._task_log_starts()[task_id] = log_start

    def take_task_sign_in(self, task_id: str, default: Any = None) -> Any:
        """Forget what note_task_sign_in noted for a task's exchange; return its sign-in signature, or the default."""
        with self._sign_in_check_lock():
            self._task_log_starts().pop(task_id, None)
            return self._task_sign_in_signatures().pop(task_id, default)

    def task_log_error_text(self, task_id: str) -> str:
        """Return the stderr and worker lines that the current exchange wrote to the task's log, without Codex's events.

        Lines of earlier exchanges are left out: they can be about another sign-in. Only the end of a long log is read.
        """
        with self._sign_in_check_lock():
            log_start = self._task_log_starts().get(task_id)
        if log_start is None:
            return ""
        os_mod = self._os()
        try:
            with (self._get_task_dir(task_id) / "codex.log").open("rb") as handle:
                # A log shorter than noted is a new file, so all of it is new.
                handle.seek(log_start if log_start <= os_mod.fstat(handle.fileno()).st_size else 0)
                log = handle.read().decode("utf-8", errors="replace")[-20000:]
        except (OSError, ValueError):
            return ""
        kept: list[str] = []
        stream = ""
        line_re = self._task_log_line_re()
        streams = self._sign_in_log_streams()
        for line in log.splitlines():
            match = line_re.match(line)
            if match:
                stream = match.group(1)
            # A line without the prefix continues the entry above it (or is cut at the start of the tail).
            if stream in streams:
                kept.append(line)
        return "\n".join(kept)

    def task_failed_on_sign_in(self, task_id: str, *texts: Any) -> bool:
        """Return True, and mark the sign-in refused, when a task failed because OpenAI refused the sign-in.

        Looks at the failure texts and at Codex's stderr and the worker's own lines that this exchange
        wrote to the task's log. The refusal is recorded only for the sign-in the exchange started with.
        """
        if not any(self._sign_in_rejected(text) for text in (*texts, self._task_log_error_text(task_id))):
            return False
        self._record_sign_in_check("rejected", self._take_task_sign_in(task_id, self._signature_now()))
        return True

    def fail_task_launch(
        self,
        task_id: str,
        exc: Exception,
        *,
        session_id: str | None = None,
        summary: str = "Could not start the Codex CLI executable.",
        detail_prefix: str | None = None,
    ) -> None:
        """Record and publish a clean task failure when Codex cannot start."""
        self._record_diagnostic("event", task_id, {"kind": "error", "type": type(exc).__name__})
        if self._task_cancellation_requested(task_id):
            return
        completed_at = self._utc_now()
        prefix = detail_prefix or f"Could not start {self._codex_binary()}"
        details = self._redact(f"{prefix}: {exc}")
        if self._task_failed_on_sign_in(task_id, details):
            summary = self._sign_in_expired_summary()
        with self._lock():
            existing_session_id = str(self._tasks().get(task_id, {}).get("session_id") or "")
        resolved_session_id = str(session_id or existing_session_id)
        self._write_task_log(task_id, "worker", details)
        empty_check = dict(self._empty_config_check())
        task_updates: dict[str, Any] = {
            "status": "failed",
            "completed_at": completed_at,
            "returncode": None,
            "summary": summary,
            "question": "",
            "details": details,
            "error": details,
            "changes": {"added": [], "changed": [], "deleted": []},
            "validation_errors": [],
            "lovelace_results": [],
            "attachments": [],
            "config_check": dict(empty_check),
            "recovery_files": [],
            "backups": [],
        }
        if resolved_session_id:
            task_updates["session_id"] = resolved_session_id
        if self._update_task(task_id, **task_updates) is False:
            return
        event_data = {
            "task_id": task_id,
            "status": "failed",
            "codex_status": "failed",
            "summary": summary,
            "question": "",
            "details": details,
            "returncode": None,
            "session_id": resolved_session_id,
            "completed_at": completed_at,
            "changes": {"added": [], "changed": [], "deleted": []},
            "validation_errors": [],
            "lovelace_results": [],
            "attachments": [],
            "config_check": dict(empty_check),
            "recovery_files": [],
            "backups": [],
            "response": {
                "status": "failed",
                "summary": summary,
                "question": "",
                "details": details,
            },
        }
        ok, detail = self._fire_ha_event("codex_cli_task_result", event_data)
        if not ok:
            print(f"Codex task result event failed: {detail}", flush=True)
        self._notify_task_outcome(task_id, "failed", summary)
        self._refresh_usage_status_async(force=True)

    def record_background_start_failure(self, task_id: str, exc: Exception) -> None:
        """Release a runner reservation and record a terminal startup failure."""
        with self._lock():
            self._active_task_runners().discard(task_id)
        try:
            self._fail_task_launch(
                task_id,
                exc,
                summary="Could not start the Codex task worker.",
                detail_prefix="Could not start the background task runner",
            )
            return
        except Exception as persist_exc:
            details = self._redact(f"Could not start the background task runner: {exc}")
            completed_at = self._utc_now()
            with self._lock():
                task = self._tasks().setdefault(task_id, {"task_id": task_id})
                if not task.get("cancellation_requested"):
                    task["updated_at"] = completed_at
                    task_store.record_result(
                        task,
                        {
                            "status": "failed",
                            "completed_at": completed_at,
                            "returncode": None,
                            "summary": "Could not start the Codex task worker.",
                            "question": "",
                            "details": details,
                            "error": details,
                            "changes": {"added": [], "changed": [], "deleted": []},
                            "validation_errors": [],
                            "lovelace_results": [],
                            "attachments": [],
                            "config_check": dict(self._empty_config_check()),
                            "recovery_files": [],
                            "backups": [],
                        },
                        completed_at,
                    )
            print(
                "Could not persist background task startup failure: "
                f"{self._redact(str(persist_exc))}",
                flush=True,
            )

    def fail_phone_holds_chat(self, task_id: str, exc: Exception) -> None:
        """Record that the phone holds this chat's thread: the page's sentence takes the place of the raw error.

        The raw error stays in the task log only. The message is kept in the chat: the page offers Take back, which
        stops the host, sends the message and starts the host again.
        """
        self._record_diagnostic("event", task_id, {"kind": "error", "type": type(exc).__name__})
        if self._task_cancellation_requested(task_id):
            return
        self._write_task_log(task_id, "worker", f"Remote Control holds this chat's thread ({self._redact(str(exc))}).")
        result = {"status": "failed", "summary": self._phone_has_chat(), "question": "", "details": ""}
        if not self._update_task(task_id, **result, completed_at=self._utc_now(), returncode=None,
                                 error="", phone_holds_chat=True):
            return
        # An automation that waits for the result gets one, as after any other failure.
        ok, detail = self._fire_ha_event("codex_cli_task_result", {
            "task_id": task_id, "codex_status": "failed", "returncode": None, **result, "response": result})
        if not ok:
            print(f"Codex task result event failed: {detail}", flush=True)
