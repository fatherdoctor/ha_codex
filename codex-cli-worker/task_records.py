"""Task records, snapshots, chat files, active-chat state, and secret-backup guards.

This module never imports server: TaskRecords receives small reader functions that read the worker's names
at the moment of the call, so a test that replaces a name on server reaches this code too. The task store,
tasks dict, locks, process maps, and constants stay in server.py.
"""
from __future__ import annotations

import copy
import hashlib
import os
import shutil
import stat
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import Any, BinaryIO, Callable

import retention
import task_store


class TaskRecords:
    """Task record persistence, snapshots, chat files, active-chat state, and secret-backup guards."""

    def __init__(
        self,
        *,
        store: Callable[[], Any],
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        active_task_runners: Callable[[], set[str]],
        running_processes: Callable[[], dict[str, Any]],
        codex_home: Callable[[], Path],
        config_root: Callable[[], Path],
        default_chat_settings: Callable[[], dict[str, Any]],
        snapshot_max_bytes: Callable[[], int],
        uuid_re: Callable[[], Any],
        excluded_parts: Callable[[], set[str]],
        excluded_suffixes: Callable[[], set[str]],
        empty_config_check: Callable[[], dict[str, str]],
        continuable_statuses: Callable[[], frozenset[str]],
        title_max_length: Callable[[], int],
        command_steps: Callable[[], dict[str, str]],
        review_read_only: Callable[[], str],
        snapshot_file: Callable[[], str],
        backup_dir: Callable[[], str],
        chat_files_dir_name: Callable[[], str],
        chat_files_list_max: Callable[[], int],
        launch_refused: Callable[[], type[Exception]],
        time_module: Callable[[], Any],
        utc_now: Callable[[], str],
        redact: Callable[[str], str],
        redact_fn: Callable[[], Callable[[str], str]],
        task_waits_on_owner: Callable[[dict[str, Any]], bool],
        dismiss_wait_notice_async: Callable[[str], None],
        current_turn: Callable[[dict[str, Any]], dict[str, Any]],
        task_mode_settings: Callable[[str, dict[str, Any] | None], dict[str, str]],
        scheduled_chat_activity: Callable[[], dict[str, float] | None],
        chat_retention_days: Callable[[], int],
        retention_times: Callable[[], tuple[float, float]],
        current_chat_settings: Callable[[dict[str, Any]], dict[str, Any]],
        task_turns: Callable[[dict[str, Any]], list[dict[str, Any]]],
        generated_images_dir: Callable[[str], Path],
        simultaneous_chats: Callable[[], int],
        task_root: Callable[[], Path],
        codex_workdir: Callable[[], str],
        save_task_index_fn: Callable[[], None],
        restore_saved_task_fn: Callable[[], Callable[[str, dict[str, Any]], bool]],
        stored_secret_diff_fn: Callable[[], Callable[[dict[str, Any]], bool]],
        expire_saved_approvals_fn: Callable[[dict[str, Any]], None],
        write_task_log_fn: Callable[[str, str, str], None],
        get_task_dir_fn: Callable[[str], Path],
        turn_command_fn: Callable[[str], str | None],
        get_run_dir_fn: Callable[[str], Path],
        session_rollout_path_fn: Callable[[str], Path | None],
        public_check_fn: Callable[[Any], Any],
        active_task_ids_locked_fn: Callable[[], set[str]],
        ordered_active_ids_locked_fn: Callable[[], list[str]],
        full_locked_fn: Callable[..., bool],
        config_entries_fn: Callable[[Path, str], list[tuple[str, Path, os.stat_result]]],
        secret_file_path_fn: Callable[[str], bool],
        private_writable_root_fn: Callable[[Path], list[str]],
        chat_files_dir_fn: Callable[[str], Path],
        visible_part_fn: Callable[[str], bool],
        safe_relative_path_fn: Callable[[str], bool],
        copied_files_fn: Callable[[Path], dict[str, Path]],
        secret_config_path_fn: Callable[[Any], bool],
        forget_secret_diffs_fn: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._store = store
        self._tasks = tasks
        self._lock = lock
        self._active_task_runners = active_task_runners
        self._running_processes = running_processes
        self._codex_home = codex_home
        self._config_root = config_root
        self._default_chat_settings = default_chat_settings
        self._snapshot_max_bytes = snapshot_max_bytes
        self._uuid_re = uuid_re
        self._excluded_parts = excluded_parts
        self._excluded_suffixes = excluded_suffixes
        self._empty_config_check = empty_config_check
        self._continuable_statuses = continuable_statuses
        self._title_max_length = title_max_length
        self._command_steps = command_steps
        self._review_read_only = review_read_only
        self._snapshot_file = snapshot_file
        self._backup_dir = backup_dir
        self._chat_files_dir_name = chat_files_dir_name
        self._chat_files_list_max = chat_files_list_max
        self._launch_refused = launch_refused
        self._time = time_module
        self._utc_now = utc_now
        self._redact = redact
        self._redact_fn = redact_fn
        self._task_waits_on_owner = task_waits_on_owner
        self._dismiss_wait_notice_async = dismiss_wait_notice_async
        self._current_turn = current_turn
        self._task_mode_settings = task_mode_settings
        self._scheduled_chat_activity = scheduled_chat_activity
        self._chat_retention_days = chat_retention_days
        self._retention_times = retention_times
        self._current_chat_settings = current_chat_settings
        self._task_turns = task_turns
        self._generated_images_dir = generated_images_dir
        self._simultaneous_chats = simultaneous_chats
        self._task_root = task_root
        self._codex_workdir = codex_workdir
        self._save_task_index = save_task_index_fn
        self._restore_saved_task_fn = restore_saved_task_fn
        self._stored_secret_diff_fn = stored_secret_diff_fn
        self._expire_saved_approvals = expire_saved_approvals_fn
        self._write_task_log = write_task_log_fn
        self._get_task_dir = get_task_dir_fn
        self._turn_command = turn_command_fn
        self._get_run_dir = get_run_dir_fn
        self._session_rollout_path = session_rollout_path_fn
        self._public_check = public_check_fn
        self._active_task_ids_locked_fn = active_task_ids_locked_fn
        self._ordered_active_ids_locked_fn = ordered_active_ids_locked_fn
        self._full_locked = full_locked_fn
        self._config_entries = config_entries_fn
        self._secret_file_path = secret_file_path_fn
        self._private_writable_root = private_writable_root_fn
        self._chat_files_dir = chat_files_dir_fn
        self._visible_part_fn = visible_part_fn
        self._safe_relative_path = safe_relative_path_fn
        self._copied_files = copied_files_fn
        self._secret_config_path = secret_config_path_fn
        self._forget_secret_diffs = forget_secret_diffs_fn

    def save_task_index(self) -> None:
        """Write every task, without its prompt, reply history, and turns, to the task index file."""
        self._store().save_index()

    def load_task_index(self) -> None:
        """Load the saved tasks into memory at startup, marking any that were still active as failed."""
        self._store().load(self._restore_saved_task_fn(), self._stored_secret_diff_fn(), self._redact_fn())

    def restore_saved_task(self, task_id: str, task: dict[str, Any]) -> bool:
        """Restore a saved task after a restart: its prompts expire and a task that was active has failed.

        A task that waited for a permission decision no longer waits, so its notice
        is dismissed. A question still waits for its answer and keeps its notice.
        An expired card keeps no changed lines of a secret file. Returns whether such
        a diff was emptied, so that the caller writes the saved record again.
        """
        waited = self._task_waits_on_owner(task)
        self._expire_saved_approvals(task)
        secrets_forgotten = False
        for record in [task, *(task.get("turns") or [])]:
            approvals = record.get("approvals") or []
            if self._stored_secret_diff_fn()(record):
                self._forget_secret_diffs(approvals)
                secrets_forgotten = True
        if task.get("status") in {"queued", "running"}:
            message = "Worker restarted while this task was active."
            task_store.record_result(task, {"status": "failed", "summary": message, "error": message},
                                     str(task.get("updated_at") or self._utc_now()))
        if waited and not self._task_waits_on_owner(task):
            self._dismiss_wait_notice_async(task_id)
        return secrets_forgotten

    def stored_secret_diff(self, record: dict[str, Any]) -> bool:
        """Whether a saved record's answered or expired permission cards still hold changed lines of a secret file."""
        return any(
            change.get("diff") and (
                self._secret_config_path(change.get("path"))
                or self._secret_config_path(change.get("move_path"))
            )
            for approval in record.get("approvals") or [] if approval.get("status") != "pending"
            for change in approval.get("changes") or []
        )

    def expire_saved_approvals(self, task: dict[str, Any]) -> None:
        """Make interrupted permission prompts display-only when restoring history."""
        for record in [task, *(task.get("turns") or [])]:
            for approval in record.get("approvals") or []:
                if approval.get("status") == "pending":
                    approval["status"] = "expired"

    def write_task_log(self, task_id: str, stream: str, text: str) -> None:
        """Append a redacted, timestamped line to the codex.log in the task's folder."""
        task_dir = self._get_task_dir(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        path = task_dir / "codex.log"
        line = f"[{self._utc_now()}] {stream}: {self._redact(text.rstrip())}\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)

    def get_task_dir(self, task_id: str) -> Path:
        """Return the folder that holds a task's files."""
        return self._store().task_dir(task_id)

    def no_turn_checks(self) -> dict[str, Any]:
        """The check fields of a finished turn, all empty: the app runs no check of its own after a turn.

        The task API and the task result event keep these fields, so a reader of either finds them as before.
        """
        return {"validation_errors": [], "config_check": dict(self._empty_config_check()), "recovery_files": [], "lovelace_results": []}

    def atomic_json_write(self, path: Path, value: Any) -> None:
        """Replace a JSON file in one step; the worker-owned tools write task.json through this name."""
        task_store.atomic_json_write(path, value)

    def new_turn(self, message: str) -> dict[str, Any]:
        """Return a new queued turn for a user message, with its own id."""
        return {"turn_id": uuid.uuid4().hex, "message": message, "created_at": self._utc_now(), "status": "queued"}

    def parse_command(self, payload: dict[str, Any]) -> str | None:
        """Return the Codex command a message asks for, or None for a plain message; raise ValueError for any other."""
        command = payload.get("command")
        if command is None:
            return None
        if not isinstance(command, str) or command not in self._command_steps():
            raise ValueError("command must be compact or review")
        if payload.get("choice") is not None or payload.get("attachments"):
            raise ValueError("A command takes no choice and no attached files.")
        return command

    def turn_command(self, task_id: str) -> str | None:
        """Return the Codex command that the chat's current exchange runs, or None for a plain message."""
        with self._lock():
            return self._current_turn(self._tasks().get(task_id, {})).get("command")

    def command_fields(self, command: str, message: str) -> dict[str, Any]:
        """Return the fields of a command's request besides the thread: none for compact, the target for review."""
        if command == "compact":
            return {}
        text = message.strip().removeprefix("/review").strip()
        return {"target": {"type": "custom", "instructions": text} if text else {"type": "uncommittedChanges"}}

    def check_command(self, task_id: str, options: dict[str, Any]) -> None:
        """Refuse a review that would run read-only now; a queued one may have been accepted under other settings."""
        if self._turn_command(task_id) == "review" and self._task_mode_settings(task_id, options)["sandbox"] == "read-only":
            raise self._launch_refused()(ValueError(self._review_read_only()), self._review_read_only(), "Review")

    def get_run_dir(self, task_id: str) -> Path:
        """Keep each exchange's prompts, output and snapshot in its own directory."""
        return self._store().run_dir(task_id)

    def session_rollout_path(self, session_id: str) -> Path | None:
        """Locate the rollout file in which Codex records a session's items."""
        sessions = self._codex_home() / "sessions"
        if self._uuid_re().fullmatch(session_id) is None or not sessions.is_dir():
            return None
        return next(iter(sessions.rglob(f"*-{session_id}.jsonl")), None)

    def session_available(self, session_id: str) -> bool:
        """Avoid CLI fallback to a fresh conversation when a rollout is missing."""
        return self._session_rollout_path(session_id) is not None

    def public_check(self, entry: Any) -> Any:
        """Return a check without exact blocked-request details, saved scopes or grants.

        Only dashboard captures of versions before 0.4.0 have these fields, and saved chats keep them. Request
        parameters can carry values the denylists don't recognize, so the agent, Home Assistant events and
        token-authenticated API callers get each request's label only.
        """
        if not isinstance(entry, dict):
            return entry
        result = {key: value for key, value in entry.items() if key not in {"permission_scope", "permission_grants"}}

        def labels(items: Any) -> list[dict[str, Any]]:
            """Keep only the readable label of each described request."""
            return [{"label": item.get("label", "")} for item in items if isinstance(item, dict)] if isinstance(items, list) else []

        if "permission_candidates" in entry:
            result["permission_candidates"] = [{"id": item.get("id"), "kind": item.get("kind"), "label": item.get("label", "")}
                                               for item in entry["permission_candidates"] or [] if isinstance(item, dict)]
        for key in ("permission_review", "permission_decision"):
            if isinstance(entry.get(key), dict):
                result[key] = {**entry[key], **{name: labels(entry[key][name]) for name in ("approved", "carried") if name in entry[key]}}
        return result

    def retention_context(self) -> tuple[float, int, dict[str, float], float] | None:
        """What the deletion warning needs (now, days, schedule facts, the end of a wait after a stop), read once per
        request; None if the schedules are unreadable."""
        scheduled = self._scheduled_chat_activity()
        if scheduled is None:
            return None
        return self._time().time(), self._chat_retention_days(), scheduled, self._retention_times()[1]

    def task_payload(
        self,
        task: dict[str, Any], *, summary: bool = False, private: bool = True,
        deletion: tuple[float, int, dict[str, float], float] | None = None,
    ) -> dict[str, Any]:
        """Return a task as the API sends it: a short summary for lists, or the full record with its turns.

        A dashboard check saved by a version before 0.4.0 can hold exact blocked browser requests; with `private`
        False, each verification check carries only their labels.
        """
        if summary:
            fields = ("task_id", "title", "status", "created_at", "updated_at", "summary", "question")
            result = {key: task.get(key, "") for key in fields}
            result["summary"] = str(result["summary"] or "")[:240]
            result["pinned"] = bool(task.get("pinned"))
            result["archived"] = bool(task.get("archived"))
            result["unread"] = bool(task.get("unread"))
        else:
            result = copy.deepcopy(task)
            result.pop("token_usage", None)  # Only the status card shows it.
            result["chat_settings"] = self._current_chat_settings(task.get("chat_settings") or self._default_chat_settings())
            result["turns"] = self._task_turns(task)
            result["history_incomplete"] = task.get("history_incomplete", "turns" not in task)
            if not private:
                for record in [result, *result["turns"]]:
                    if isinstance(record.get("verification"), list):
                        record["verification"] = [self._public_check(check) for check in record["verification"]]
        # Present only in the last days before the chat is deleted: {"deletes_at": ISO time in UTC, "days_left": n}.
        # A chat that waits on the owner is not deleted, so it has none.
        result["deletion_warning"] = (
            retention.deletion_warning(task, *deletion) if deletion and not self._task_waits_on_owner(task) else None)
        result["can_continue"] = bool(task.get("session_id")) and task.get("status") in self._continuable_statuses()
        result["permission_required"] = task.get("status") == "running" and any(
            item.get("status") == "pending" for item in task.get("approvals") or []
        )
        return result

    def update_task(self, task_id: str, **updates: Any) -> bool:
        """Apply changes to a task, creating it if needed, and save it to task.json and the task index.

        Once cancellation was requested, nothing is changed and False is returned,
        unless the update sets the cancelled status or clears the request.
        """
        return self._store().update(task_id, updates, touch=True)

    def normalize_title(self, value: Any) -> str:
        """Keep a renamed chat on one line and within the sidebar's limits."""
        if not isinstance(value, str):
            raise ValueError("title must be text")
        title = " ".join(value.split())
        if not title:
            raise ValueError("title is required")
        if len(title) > self._title_max_length():
            raise ValueError(f"title must be at most {self._title_max_length()} characters")
        return title

    def save_task_fields(self, task_id: str, **fields: Any) -> tuple[dict[str, Any] | None, str | None]:
        """Persist sidebar metadata in place without touching updated_at or the current turn.

        Pinning or renaming must neither move a chat in the recent list nor rewrite
        the outcome of an exchange, so this bypasses update_task on purpose. The
        task dict is mutated under the lock so a running task's later writes keep
        the new values.
        """
        missing = object()
        with self._lock():
            task = self._tasks().get(task_id)
            if task is None:
                return None, "task not found"
            previous = {key: task.get(key, missing) for key in fields}
            task.update(fields)
            try:
                task_dir = self._get_task_dir(task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                task_store.atomic_json_write(task_dir / "task.json", task)
            except OSError:
                for key, value in previous.items():
                    if value is missing:
                        task.pop(key, None)
                    else:
                        task[key] = value
                return None, "Could not save the conversation. Try again."
            self._save_task_index()
            return task, None

    def remove_session_files(self, session_id: str) -> None:
        """Best-effort removal of the Codex session a deleted chat could resume."""
        if not session_id:
            return
        rollout = self._session_rollout_path(session_id)
        targets = [rollout] if rollout else []
        images = self._generated_images_dir(session_id)
        if self._uuid_re().fullmatch(session_id) and images.is_dir():
            targets.append(images)
        for target in targets:
            try:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            except OSError as exc:
                print(f"Could not remove session data {target}: {exc}", flush=True)

    def task_cancellation_requested(self, task_id: str) -> bool:
        """Return whether cancellation won the task's terminal-state race."""
        return self._store().cancellation_requested(task_id)

    def _active_task_ids_locked(self) -> set[str]:
        """Return the ids of tasks that are queued or running or still hold a runner or process; call with the lock held."""
        active = set(self._active_task_runners())
        active.update(self._running_processes())
        active.update(
            task_id
            for task_id, task in self._tasks().items()
            if task.get("status") in {"queued", "running"}
        )
        return active

    def _ordered_active_ids_locked(self) -> list[str]:
        """Return the ids of the active tasks, the oldest chat first; call with the lock held."""
        active = self._active_task_ids_locked_fn()
        known = [task_id for task_id in self._tasks() if task_id in active]
        return known + sorted(active.difference(known))

    def full_locked(self, task_id: str = "", *, reserved: bool = False) -> bool:
        """Whether no turn can start in this chat now; call with the lock held.

        True when as many chats work as the simultaneous_chats option allows, or when this chat works itself: one
        chat never runs two turns. Without a chat it says whether a chat that does not work would have to wait.
        With reserved, the caller has already taken the place of this chat, so only the other chats count.
        """
        active = self._active_task_ids_locked_fn()
        if reserved:
            active.discard(task_id)
        return task_id in active or len(active) >= self._simultaneous_chats()

    def working_chats_locked(self) -> dict[str, Any]:
        """Return the fields that tell a client which chats work and whether one more can; call with the lock held.

        active_task_id is the oldest chat that works. The Home Assistant integration reads only that one.
        """
        working = self._ordered_active_ids_locked_fn()
        return {"active_task_id": working[0] if working else None, "active_task_ids": working, "full": self._full_locked()}

    def active_task_id(self) -> str | None:
        """Return the id of the oldest chat that works, or None when no chat works."""
        with self._lock():
            return next(iter(self._ordered_active_ids_locked_fn()), None)

    def active_task_count(self) -> int:
        """Return how many tasks are active."""
        with self._lock():
            return len(self._active_task_ids_locked_fn())

    def file_hash(self, path: Path) -> str:
        """Return the SHA-256 hex digest of a file's content."""
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    def config_entries(self, root_path: Path, own_dir: str) -> list[tuple[str, Path, os.stat_result]]:
        """List the files that a full snapshot may hold: no links, no excluded folders or types, no task files, no big files."""
        own_prefix = own_dir + os.sep
        entries: list[tuple[str, Path, os.stat_result]] = []
        root_str = str(root_path)
        for folder, dirs, names in os.walk(root_str, followlinks=False):
            if folder == own_dir or (folder + os.sep).startswith(own_prefix):
                dirs.clear()
                continue
            dirs[:] = [
                name for name in dirs
                if name not in self._excluded_parts()
                and not os.path.islink(os.path.join(folder, name))
                and os.path.join(folder, name) != own_dir
            ]
            rel_dir = "" if folder == root_str else os.path.relpath(folder, root_str).replace(os.sep, "/")
            for name in names:
                lower = name.lower()
                if lower.startswith("home-assistant_v2.db") or os.path.splitext(lower)[1] in self._excluded_suffixes():
                    continue
                full = os.path.join(folder, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > self._snapshot_max_bytes():
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                entries.append((rel, Path(full), st))
        return entries

    def create_snapshot(self, task_id: str) -> dict[str, Any]:
        """Archive the configuration files before an exchange; only done when full snapshots are turned on."""
        task_dir = self._get_run_dir(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        snapshot_path = task_dir / self._snapshot_file()
        file_count = 0
        descriptor, temporary = tempfile.mkstemp(prefix=f".{self._snapshot_file()}-", dir=task_dir)
        try:
            with os.fdopen(descriptor, "wb") as raw:
                os.fchmod(raw.fileno(), 0o600)
                with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                    for rel, path, _stat in sorted(self._config_entries(self._config_root(), str(self._task_root())), key=lambda entry: entry[0]):
                        if not self._secret_file_path(rel) and path.exists():
                            tar.add(path, arcname=rel, recursive=False)
                            file_count += 1
            os.replace(temporary, snapshot_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return {"path": str(snapshot_path), "file_count": file_count, "created_at": self._utc_now()}

    def secret_file_path(self, relative: str) -> bool:
        """Whether a path under CONFIG_ROOT is a secret file, of which the add-on never keeps a readable copy.

        These are every secrets.yaml (or secrets.yml), in any folder, and every file
        under .storage, where Home Assistant keeps sign-ins, tokens and integration
        credentials beside dashboards and other state. The full snapshot leaves them
        out, and a copy in the backup folder is
        deleted when the exchange ends, whoever made it.
        """
        path = Path(relative)
        if path.name in {"secrets.yaml", "secrets.yml"}:
            return True
        return bool(path.parts) and path.parts[0] == ".storage"

    def codex_backup_dir(self, run_dir: Path, sandbox: str) -> Path | None:
        """The folder Codex copies files into before changing them, or None when it cannot write there."""
        if sandbox == "read-only":
            return None
        folder = run_dir / self._backup_dir()
        # In workspace-write, the exchange's own backup folder is added to the writable roots
        # (private_writable_root); a folder outside the task folder is never one.
        if sandbox != "danger-full-access" and not folder.resolve().is_relative_to(self._task_root().resolve()):
            return None
        return folder

    def private_writable_root(self, folder: Path) -> list[str]:
        """A folder of this chat under the app's private /data as an extra writable root for workspace-write.

        Used for the exchange's backup folder and the chat's files folder, when the worker made them. Only that one
        folder is opened for writing; the rest of /data stays read-only and its hidden files stay hidden (codex-bwrap
        masks them after Codex's binds).
        """
        if folder.is_symlink() or not folder.is_dir() or not folder.resolve().is_relative_to(self._task_root().resolve()):
            return []
        return [str(folder)]

    def chat_files_dir(self, task_id: str) -> Path:
        """Return the folder that holds the files Codex made for the person in this chat."""
        return self._get_task_dir(task_id) / self._chat_files_dir_name()

    def prepare_chat_files_dir(self, task_id: str) -> bool:
        """Create the chat's files folder before a message runs; False when it cannot be used."""
        folder = self._chat_files_dir(task_id)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._write_task_log(task_id, "worker", f"Could not create the files folder: {exc}")
            return False
        return bool(self._private_writable_root(folder))

    def _visible_part(self, name: str) -> bool:
        """Whether one part of a path in the files folder may be listed or served: hidden names never are."""
        return bool(name) and not name.startswith(".")

    def chat_files(self, task_id: str) -> dict[str, Any] | None:
        """List the files in the chat's files folder for the chat page: {"folder", "files": [{"path", "size"}]}.

        Codex can write in this folder, so links are neither listed nor followed. None when there is no folder.
        """
        folder = self._chat_files_dir(task_id)
        if folder.is_symlink() or not folder.is_dir():
            return None
        found: list[dict[str, Any]] = []
        for current, folders, names in os.walk(folder):
            folders[:] = sorted(name for name in folders if self._visible_part_fn(name))
            for name in sorted(filter(self._visible_part_fn, names)):
                path = Path(current) / name
                if len(found) >= self._chat_files_list_max():
                    return {"folder": str(folder), "files": found}
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    found.append({"path": path.relative_to(folder).as_posix(), "size": info.st_size})
        return {"folder": str(folder), "files": found}

    def open_chat_file(self, task_id: str, relative: str) -> tuple[BinaryIO, str] | None:
        """Open one file of the chat's files folder for download: (binary file, its name), or None.

        The path must stay inside the folder with no hidden part, and the file is opened without following a link;
        the opened file's real path is checked again, since Codex may change the folder while the worker reads it.
        """
        folder = self._chat_files_dir(task_id)
        parts = Path(relative).parts
        if not self._safe_relative_path(relative) or not parts or not all(map(self._visible_part_fn, parts)) or folder.is_symlink():
            return None
        try:
            base = folder.resolve(strict=True)
            # O_NONBLOCK: a named pipe would otherwise block this thread until a writer appears; fstat refuses it below.
            descriptor = os.open(folder / relative, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        try:
            real = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
            if stat.S_ISREG(os.fstat(descriptor).st_mode) and real.is_relative_to(base):
                return os.fdopen(descriptor, "rb"), parts[-1]
        except OSError:
            pass
        os.close(descriptor)
        return None

    def safe_relative_path(self, rel: str) -> bool:
        """Whether a path from a task result stays inside the folder it is joined to."""
        return bool(rel) and not rel.startswith("/") and ".." not in Path(rel).parts

    def copied_files(self, run_dir: Path) -> dict[str, Path]:
        """The files in an exchange's backup folder by their path under CONFIG_ROOT.

        Codex can write in this folder, so links to folders are not followed.
        """
        root = run_dir / self._backup_dir()
        if root.is_symlink() or not root.is_dir():
            return {}
        return {
            Path(folder, name).relative_to(root).as_posix(): Path(folder, name)
            for folder, _, names in os.walk(root) for name in names
        }

    def drop_credential_backups(self, run_dir: Path) -> None:
        """Delete copies of secret files (secret_file_path), which Codex is told not to make."""
        for rel, path in self._copied_files(run_dir).items():
            if self._secret_file_path(rel):
                try:
                    path.unlink()
                except OSError:
                    pass

    def secret_config_path(self, path: Any) -> bool:
        """Whether a path Codex names is a secret file under CONFIG_ROOT.

        A relative path is read both against CONFIG_ROOT and against Codex's working folder, and either
        reading that names a secret file counts: a diff is blanked once too often, never once too few.
        """
        text = str(path or "")
        if not text:
            return False
        prefix = self._config_root().as_posix() + "/"
        for base in (self._config_root().as_posix(), self._codex_workdir()):
            full = os.path.normpath(os.path.join(base, text))
            if full.startswith(prefix) and self._secret_file_path(full[len(prefix):]):
                return True
        return False

    def forget_secret_diffs(self, records: list[dict[str, Any]]) -> None:
        """Empty the diff of a change to a secret file once its permission request no longer waits.

        The card shows the diff while the person decides; after the answer the app has no use
        for it, and the chat's task.json must not keep the changed lines of a secret file.
        """
        for record in records:
            if record.get("status") == "pending":
                continue
            for change in record.get("changes") or []:
                if self._secret_config_path(change.get("path")) or self._secret_config_path(change.get("move_path")):
                    change["diff"] = ""
