"""Task records, snapshots, chat files, active-chat state, and secret-backup guards.

This module never imports server: TaskRecords calls its own methods directly, uses the module-level helpers
for rollout lookup, file hash, log line, the turn's command, active task ids, secret-backup guards, the chat's files
folder, and the private writable root, reads task turns through task_store.task_turns, and reads model settings through the worker's ModelSettings instance. The task store,
redaction, clock, dismissal callback, start folder, and policy inputs are passed as readers, and the paths and
state stay with the worker. The current exchange of a chat and whether it waits on its owner are plain
functions of notices.py.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import Any, BinaryIO, Callable

import notices
import retention
import task_store
from exchange_types import LaunchRefused
from model_settings import ModelSettings
from worker_constants import (
    BACKUP_DIR, CHAT_FILES_DIR, CHAT_FILES_LIST_MAX, COMMAND_STEPS, CONTINUABLE_STATUSES,
    DEFAULT_CHAT_SETTINGS, EMPTY_CONFIG_CHECK, EXCLUDED_PARTS, EXCLUDED_SUFFIXES, REVIEW_READ_ONLY,
    SNAPSHOT_FILE, SNAPSHOT_MAX_BYTES, TITLE_MAX_LENGTH, UUID_RE,
)
from worker_state import WorkerPaths, WorkerState

# The summary of a turn that a restart cut off; routes_chats_parts.py knows a lost turn by it.
RESTART_SUMMARY = "Worker restarted while this task was active."
# A turn of the Remote Control host goes on without the worker. This field of such a turn says where its one result
# event stands: it waits for the end of the turn on the host, or it went out as failed and the chat stays with that.
RESTART_RESULT = "restart_result"
RESULT_WAITING = "waiting"
RESULT_FAILED = "failed"


def file_hash(path: Path) -> str:
    """Return the SHA-256 hex digest of a file's content."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def session_rollout_path(codex_home: Path, session_id: str) -> Path | None:
    """Locate the rollout file in which Codex records a session's items."""
    sessions = codex_home / "sessions"
    if UUID_RE.fullmatch(session_id) is None or not sessions.is_dir():
        return None
    return next(iter(sessions.rglob(f"*-{session_id}.jsonl")), None)


def write_task_log(task_dir: Path, stream: str, text: str, *, clock: Callable[[], str], redact: Callable[[str], str]) -> None:
    """Append a redacted, timestamped line to the codex.log in the task's folder."""
    task_dir.mkdir(parents=True, exist_ok=True)
    path = task_dir / "codex.log"
    line = f"[{clock()}] {stream}: {redact(text.rstrip())}\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def turn_command(state: WorkerState, task_id: str) -> str | None:
    """Return the Codex command that the chat's current exchange runs, or None for a plain message."""
    with state.lock:
        return notices.current_turn(state.tasks.get(task_id, {})).get("command")


def active_task_ids_locked(state: WorkerState) -> set[str]:
    """Return the ids of tasks that are queued or running or still hold a runner or process; call with the lock held."""
    active = set(state.active_task_runners)
    active.update(state.running_processes)
    active.update(
        task_id
        for task_id, task in state.tasks.items()
        if task.get("status") in {"queued", "running"}
    )
    return active


def secret_file_path(relative: str) -> bool:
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


def copied_files(run_dir: Path) -> dict[str, Path]:
    """The files in an exchange's backup folder by their path under CONFIG_ROOT.

    Codex can write in this folder, so links to folders are not followed.
    """
    root = run_dir / BACKUP_DIR
    if root.is_symlink() or not root.is_dir():
        return {}
    return {
        Path(folder, name).relative_to(root).as_posix(): Path(folder, name)
        for folder, _, names in os.walk(root) for name in names
    }


def drop_credential_backups(run_dir: Path) -> None:
    """Delete copies of secret files (secret_file_path), which Codex is told not to make."""
    for rel, path in copied_files(run_dir).items():
        if secret_file_path(rel):
            try:
                path.unlink()
            except OSError:
                pass


def private_writable_root(folder: Path, task_root: Callable[[], Path]) -> list[str]:
    """A folder of a chat under the app's private /data as an extra writable root for workspace-write.

    Used for the exchange's backup folder and the chat's files folder, when the worker made them. Only that one
    folder is opened for writing; the rest of /data stays read-only and its hidden files stay hidden (codex-bwrap
    masks them after Codex's binds). task_root is read only for a real folder that is not a link.
    """
    if folder.is_symlink() or not folder.is_dir() or not folder.resolve().is_relative_to(task_root().resolve()):
        return []
    return [str(folder)]


def chat_files_dir(task_dir: Path) -> Path:
    """Return the folder in a task's folder that holds the files Codex made for the person in this chat."""
    return task_dir / CHAT_FILES_DIR


class TaskRecords:
    """Task record persistence, snapshots, chat files, active-chat state, and secret-backup guards."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        store: Callable[[], Any],
        utc_now: Callable[[], str],
        redact: Callable[[str], str],
        redact_fn: Callable[[], Callable[[str], str]],
        dismiss_wait_notice_async: Callable[[str], None],
        model_settings: ModelSettings,
        task_root: Callable[[], Path],
        codex_workdir: Callable[[], str],
    ) -> None:
        """Keep the worker collaborators and lazy readers used by TaskRecords."""
        self._paths = paths
        self._state = state
        self._store = store
        self._utc_now = utc_now
        self._redact = redact
        self._redact_fn = redact_fn
        self._dismiss_wait_notice_async = dismiss_wait_notice_async
        self._model_settings = model_settings
        self._task_root = task_root
        self._codex_workdir = codex_workdir

    def save_task_index(self) -> None:
        """Write every task, without its prompt, reply history, and turns, to the task index file."""
        self._store().save_index()

    def load_task_index(self) -> list[str]:
        """Load the saved tasks into memory at startup, marking any that were still active as failed.

        Returns the ids of the tasks that this start marked as failed and saved so, for their result events.
        """
        interrupted: list[str] = []

        def restore(task_id: str, task: dict[str, Any]) -> bool:
            """Restore one task, and note it when the restart cut it off."""
            active = task.get("status") in {"queued", "running"}
            secrets_forgotten = self.restore_saved_task(task_id, task)
            if active:
                interrupted.append(task_id)
            return secrets_forgotten

        self._store().load(restore, self.stored_secret_diff, self._redact_fn())
        return self._save_interrupted_tasks(list(dict.fromkeys(interrupted)))

    def _save_interrupted_tasks(self, task_ids: list[str]) -> list[str]:
        """Save the tasks a restart cut off, so the next start does not find them active; return the saved ones.

        A task whose save fails is left out: the next start finds it active again and reports it then.
        """
        if not task_ids:
            return []
        store = self._store()
        saved: list[str] = []
        index_only: list[str] = []
        for task_id in task_ids:
            try:
                json.loads((store.task_dir(task_id) / "task.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # This task came from the index, which has no turns: it must not replace a task.json we cannot read.
                index_only.append(task_id)
                continue
            try:
                store.write_task(task_id, store.tasks[task_id])
                saved.append(task_id)
            except OSError as exc:
                print(f"Could not save interrupted task {task_id}: {self._redact(str(exc))}", flush=True)
        try:
            store.save_index()
            saved.extend(index_only)
        except OSError as exc:
            print(f"Could not save the task index: {self._redact(str(exc))}", flush=True)
        return saved

    def restore_saved_task(self, task_id: str, task: dict[str, Any]) -> bool:
        """Restore a saved task after a restart: its prompts expire and a task that was active has failed.

        A task that was active ends here, and its record and the result event of this start carry the time it
        stopped, since open_turn leaves the task level completed_at empty while a turn has not finished.
        A turn that the Remote Control host knows can still finish there, so it is marked: its event waits
        (MessageStop.report_interrupted_tasks). The mark is saved, so another restart does not lose the event.

        A task that waited for a permission decision no longer waits, so its notice
        is dismissed. A question still waits for its answer and keeps its notice.
        An expired card keeps no changed lines of a secret file. Returns whether such
        a diff was emptied, so that the caller writes the saved record again.
        """
        waited = notices.task_waits_on_owner(task)
        self.expire_saved_approvals(task)
        secrets_forgotten = False
        for record in [task, *(task.get("turns") or [])]:
            approvals = record.get("approvals") or []
            if self.stored_secret_diff(record):
                self.forget_secret_diffs(approvals)
                secrets_forgotten = True
        if task.get("status") in {"queued", "running"}:
            message = RESTART_SUMMARY
            # The turn ended here. It takes the time of its last saved update, or this start's time when the saved
            # record holds none, so neither the record nor the event of this start carries an empty completed_at.
            ended_at = str(task.get("updated_at") or self._utc_now())
            task_store.record_result(task, {"status": "failed", "summary": message, "error": message,
                                            "completed_at": ended_at}, ended_at)
            turn = task_store.current_turn(task)
            if turn is not None and turn.get("codex_turn_id") and not turn.get("joined_remote_turn"):
                turn[RESTART_RESULT] = RESULT_WAITING
        if waited and not notices.task_waits_on_owner(task):
            self._dismiss_wait_notice_async(task_id)
        return secrets_forgotten

    def stored_secret_diff(self, record: dict[str, Any]) -> bool:
        """Whether a saved record's answered or expired permission cards still hold changed lines of a secret file."""
        return any(
            change.get("diff") and (
                self.secret_config_path(change.get("path"))
                or self.secret_config_path(change.get("move_path"))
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
        write_task_log(self.get_task_dir(task_id), stream, text, clock=self._utc_now, redact=self._redact)

    def get_task_dir(self, task_id: str) -> Path:
        """Return the folder that holds a task's files."""
        return self._store().task_dir(task_id)

    def no_turn_checks(self) -> dict[str, Any]:
        """The check fields of a finished turn, all empty: the app runs no check of its own after a turn.

        The task API and the task result event keep these fields, so a reader of either finds them as before.
        """
        return {"validation_errors": [], "config_check": dict(EMPTY_CONFIG_CHECK), "recovery_files": [], "lovelace_results": []}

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
        if not isinstance(command, str) or command not in COMMAND_STEPS:
            raise ValueError("command must be compact or review")
        if payload.get("choice") is not None or payload.get("attachments"):
            raise ValueError("A command takes no choice and no attached files.")
        return command

    def turn_command(self, task_id: str) -> str | None:
        """Return the Codex command that the chat's current exchange runs, or None for a plain message."""
        return turn_command(self._state, task_id)

    def command_fields(self, command: str, message: str) -> dict[str, Any]:
        """Return the fields of a command's request besides the thread: none for compact, the target for review."""
        if command == "compact":
            return {}
        text = message.strip().removeprefix("/review").strip()
        return {"target": {"type": "custom", "instructions": text} if text else {"type": "uncommittedChanges"}}

    def check_command(self, task_id: str, options: dict[str, Any]) -> None:
        """Refuse a review that would run read-only now; a queued one may have been accepted under other settings."""
        if self.turn_command(task_id) == "review" and self._model_settings.task_mode_settings(task_id, options)["sandbox"] == "read-only":
            raise LaunchRefused(ValueError(REVIEW_READ_ONLY), REVIEW_READ_ONLY, "Review")

    def get_run_dir(self, task_id: str) -> Path:
        """Keep each exchange's prompts, output and snapshot in its own directory."""
        return self._store().run_dir(task_id)

    def session_rollout_path(self, session_id: str) -> Path | None:
        """Locate the rollout file in which Codex records a session's items."""
        return session_rollout_path(self._paths.codex_home, session_id)

    def session_available(self, session_id: str) -> bool:
        """Avoid CLI fallback to a fresh conversation when a rollout is missing."""
        return self.session_rollout_path(session_id) is not None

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
            result["chat_settings"] = self._model_settings.current_chat_settings(task.get("chat_settings") or DEFAULT_CHAT_SETTINGS)
            result["turns"] = task_store.task_turns(task)
            result["history_incomplete"] = task.get("history_incomplete", "turns" not in task)
            if not private:
                for record in [result, *result["turns"]]:
                    if isinstance(record.get("verification"), list):
                        record["verification"] = [self.public_check(check) for check in record["verification"]]
        # Present only in the last days before the chat is deleted: {"deletes_at": ISO time in UTC, "days_left": n}.
        # A chat that waits on the owner is not deleted, so it has none.
        result["deletion_warning"] = (
            retention.deletion_warning(task, *deletion) if deletion and not notices.task_waits_on_owner(task) else None)
        result["can_continue"] = bool(task.get("session_id")) and task.get("status") in CONTINUABLE_STATUSES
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
        if len(title) > TITLE_MAX_LENGTH:
            raise ValueError(f"title must be at most {TITLE_MAX_LENGTH} characters")
        return title

    def save_task_fields(self, task_id: str, **fields: Any) -> tuple[dict[str, Any] | None, str | None]:
        """Persist sidebar metadata in place without touching updated_at or the current turn.

        Pinning or renaming must neither move a chat in the recent list nor rewrite
        the outcome of an exchange, so this bypasses update_task on purpose. The
        task dict is mutated under the lock so a running task's later writes keep
        the new values.
        """
        missing = object()
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return None, "task not found"
            previous = {key: task.get(key, missing) for key in fields}
            task.update(fields)
            try:
                task_dir = self.get_task_dir(task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                task_store.atomic_json_write(task_dir / "task.json", task)
            except OSError:
                for key, value in previous.items():
                    if value is missing:
                        task.pop(key, None)
                    else:
                        task[key] = value
                return None, "Could not save the conversation. Try again."
            # task.json and memory already hold the move: a failed index write is not a failed move, and the next
            # index write carries it.
            try:
                self.save_task_index()
            except OSError as exc:
                print(f"Could not save the task index for {task_id}: {self._redact(str(exc))}", flush=True)
            return task, None

    def task_cancellation_requested(self, task_id: str) -> bool:
        """Return whether cancellation won the task's terminal-state race."""
        return self._store().cancellation_requested(task_id)

    def _active_task_ids_locked(self) -> set[str]:
        """Return the ids of tasks that are queued or running or still hold a runner or process; call with the lock held."""
        return active_task_ids_locked(self._state)

    def _ordered_active_ids_locked(self) -> list[str]:
        """Return the ids of the active tasks, the oldest chat first; call with the lock held."""
        active = self._active_task_ids_locked()
        known = [task_id for task_id in self._state.tasks if task_id in active]
        return known + sorted(active.difference(known))

    def full_locked(self, task_id: str = "", *, reserved: bool = False) -> bool:
        """Whether no turn can start in this chat now; call with the lock held.

        True when as many chats work as the simultaneous_chats option allows, or when this chat works itself: one
        chat never runs two turns. Without a chat it says whether a chat that does not work would have to wait.
        With reserved, the caller has already taken the place of this chat, so only the other chats count.
        """
        active = self._active_task_ids_locked()
        if reserved:
            active.discard(task_id)
        return task_id in active or len(active) >= self._model_settings.simultaneous_chats()

    def working_chats_locked(self) -> dict[str, Any]:
        """Return the fields that tell a client which chats work and whether one more can; call with the lock held.

        active_task_id is the oldest chat that works. The Home Assistant integration reads only that one.
        """
        working = self._ordered_active_ids_locked()
        return {"active_task_id": working[0] if working else None, "active_task_ids": working, "full": self.full_locked()}

    def active_task_id(self) -> str | None:
        """Return the id of the oldest chat that works, or None when no chat works."""
        with self._state.lock:
            return next(iter(self._ordered_active_ids_locked()), None)

    def active_task_count(self) -> int:
        """Return how many tasks are active."""
        with self._state.lock:
            return len(self._active_task_ids_locked())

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
                if name not in EXCLUDED_PARTS
                and not os.path.islink(os.path.join(folder, name))
                and os.path.join(folder, name) != own_dir
            ]
            rel_dir = "" if folder == root_str else os.path.relpath(folder, root_str).replace(os.sep, "/")
            for name in names:
                lower = name.lower()
                if lower.startswith("home-assistant_v2.db") or os.path.splitext(lower)[1] in EXCLUDED_SUFFIXES:
                    continue
                full = os.path.join(folder, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > SNAPSHOT_MAX_BYTES:
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                entries.append((rel, Path(full), st))
        return entries

    def create_snapshot(self, task_id: str) -> dict[str, Any]:
        """Archive the configuration files before an exchange; only done when full snapshots are turned on."""
        task_dir = self.get_run_dir(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        snapshot_path = task_dir / SNAPSHOT_FILE
        file_count = 0
        descriptor, temporary = tempfile.mkstemp(prefix=f".{SNAPSHOT_FILE}-", dir=task_dir)
        try:
            with os.fdopen(descriptor, "wb") as raw:
                os.fchmod(raw.fileno(), 0o600)
                with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                    for rel, path, _stat in sorted(self.config_entries(self._paths.config_root, str(self._task_root())), key=lambda entry: entry[0]):
                        if not secret_file_path(rel) and path.exists():
                            tar.add(path, arcname=rel, recursive=False)
                            file_count += 1
            os.replace(temporary, snapshot_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return {"path": str(snapshot_path), "file_count": file_count, "created_at": self._utc_now()}

    def codex_backup_dir(self, run_dir: Path, sandbox: str) -> Path | None:
        """The folder Codex copies files into before changing them, or None when it cannot write there."""
        if sandbox == "read-only":
            return None
        folder = run_dir / BACKUP_DIR
        # In workspace-write, the exchange's own backup folder is added to the writable roots
        # (private_writable_root); a folder outside the task folder is never one.
        if sandbox != "danger-full-access" and not folder.resolve().is_relative_to(self._task_root().resolve()):
            return None
        return folder

    def private_writable_root(self, folder: Path) -> list[str]:
        """A folder of this chat as an extra writable root for workspace-write (the plain function of this module)."""
        return private_writable_root(folder, self._task_root)

    def chat_files_dir(self, task_id: str) -> Path:
        """Return the folder that holds the files Codex made for the person in this chat."""
        return chat_files_dir(self.get_task_dir(task_id))

    def prepare_chat_files_dir(self, task_id: str) -> bool:
        """Create the chat's files folder before a message runs; False when it cannot be used."""
        folder = self.chat_files_dir(task_id)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.write_task_log(task_id, "worker", f"Could not create the files folder: {exc}")
            return False
        return bool(self.private_writable_root(folder))

    def _visible_part(self, name: str) -> bool:
        """Whether one part of a path in the files folder may be listed or served: hidden names never are."""
        return bool(name) and not name.startswith(".")

    def chat_files(self, task_id: str) -> dict[str, Any] | None:
        """List the files in the chat's files folder for the chat page: {"folder", "files": [{"path", "size"}], "complete"}.

        Codex can write in this folder, so links are neither listed nor followed. None when there is no folder.
        The list stops at CHAT_FILES_LIST_MAX files in its order; `complete` says whether an eligible file was left
        out of it. The page shows the line about it when `complete` is False, since a link to a later file then
        stays plain text. Hidden names and links never count as eligible, at any size of the list.
        """
        folder = self.chat_files_dir(task_id)
        if folder.is_symlink() or not folder.is_dir():
            return None
        found: list[dict[str, Any]] = []
        complete = True
        for current, folders, names in os.walk(folder):
            folders[:] = sorted(name for name in folders if self._visible_part(name))
            for name in sorted(filter(self._visible_part, names)):
                path = Path(current) / name
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if len(found) >= CHAT_FILES_LIST_MAX:
                    # An eligible file sorts after the cap, so its link would stay plain text: the list is not complete.
                    complete = False
                    break
                found.append({"path": path.relative_to(folder).as_posix(), "size": info.st_size})
            if not complete:
                # Speed only: the list cannot grow past its cap, so the walk need not go on.
                break
        return {"folder": str(folder), "files": found, "complete": complete}

    def open_chat_file(self, task_id: str, relative: str) -> tuple[BinaryIO, str] | None:
        """Open one file of the chat's files folder for download: (binary file, its name), or None.

        The path must stay inside the folder with no hidden part, and the file is opened without following a link;
        the opened file's real path is checked again, since Codex may change the folder while the worker reads it.
        """
        folder = self.chat_files_dir(task_id)
        parts = Path(relative).parts
        if not self.safe_relative_path(relative) or not parts or not all(map(self._visible_part, parts)) or folder.is_symlink():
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

    def secret_config_path(self, path: Any) -> bool:
        """Whether a path Codex names is a secret file under CONFIG_ROOT.

        A relative path is read both against CONFIG_ROOT and against Codex's working folder, and either
        reading that names a secret file counts: a diff is blanked once too often, never once too few.
        """
        text = str(path or "")
        if not text:
            return False
        prefix = self._paths.config_root.as_posix() + "/"
        for base in (self._paths.config_root.as_posix(), self._codex_workdir()):
            full = os.path.normpath(os.path.join(base, text))
            if full.startswith(prefix) and secret_file_path(full[len(prefix):]):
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
                if self.secret_config_path(change.get("path")) or self.secret_config_path(change.get("move_path")):
                    change["diff"] = ""
