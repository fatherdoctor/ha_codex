"""The folders and start files the worker makes and refreshes at start-up.

This module handles task folder migration, workspace instructions (AGENTS.md), the built-in instructions, Codex's working
folder, Git identity defaults, the launch arguments of the worker's own MCP servers, and Codex's runtime configuration.
It never imports server: StartFiles receives small reader functions that read the worker's names at the moment of the
call. What this module defines itself, it calls directly: a test replaces it here or on the StartFiles instance.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import stat
import sqlite3
import subprocess
import sys
import tempfile
import errno
from html import escape
from pathlib import Path
from typing import Any, BinaryIO, Callable

from app_paths import from_old_config_path
import github_mcp
import hass_mcp
import memory_home
import policy as protected_policy
import scheduling
import task_store
import terminal_door
from worker_constants import AGENTS_MAX_BYTES, LEGACY_STARTER_MARKER, OLD_AUTH_QR_GLOB
from worker_state import WorkerPaths, WorkerState

# Every chat's files: prompts, logs, per-turn backups, attachments. They live in the app's private /data, out of
# Home Assistant's configuration folder (not in the file editor, Samba or a backup of that folder). The app's own
# backup still holds them. Versions before 0.4 kept them in CONFIG_ROOT/codex_tasks or the folder the removed
# task_root option named; migrate_task_folders() moves them here at start.
TASK_FOLDER_NAME = "codex_tasks"
# A task folder is copied to this folder in /data first and renamed into the task root only when the copy is whole.
TASK_MOVE_STAGING_NAME = "codex_tasks.moving"
# The folder the old Remote Control engine made under /data for its control sockets (its prepare_control_parent,
# gone with the engine). Nothing uses it since, so the first start of this version removes it. A folder that is
# not empty, or a link, may hold something of the owner's: it stays, and one line says so.
OLD_CONTROL_FOLDER_NAME = "remote_control_control"
# Each tool is bounded by its own rules (see docs/app-reference.md): a proposal stays disabled until the
# owner approves it on the page, and the list leaves out each schedule's chat and model.
# Without an approval mode, Codex asks for each call, and the chat page cannot show that request.
SCHEDULING_TOOLS = ('propose_schedule', 'list_schedules')


DISK_FULL_NOTICE = "The disk is full. Free space, then restart the app."
# A failed step gives back its partial files before the check, so a full disk can show a few free blocks again.
DISK_FULL_BELOW_BYTES = 1024 * 1024


def data_disk_full(data_root: Path, error: Exception) -> bool:
    """Check space available to the worker, including when a subprocess cannot report the cause."""
    try:
        disk = os.statvfs(data_root)
    except OSError:
        return False
    if disk.f_bavail == 0:
        return True
    # Git can release its temporary directory and one config file before we check.
    if isinstance(error, subprocess.CalledProcessError):
        return disk.f_bavail <= 2
    if isinstance(error, sqlite3.OperationalError):
        code = getattr(error, "sqlite_errorcode", None)
        return code == sqlite3.SQLITE_FULL or (code is None and disk.f_bavail * disk.f_frsize < DISK_FULL_BELOW_BYTES)
    return isinstance(error, OSError) and error.errno == errno.ENOSPC and (
        disk.f_bavail * disk.f_frsize < DISK_FULL_BELOW_BYTES or disk.f_favail == 0
    )


def compact_index(store: task_store.TaskStore) -> None:
    """Keep only chats that cannot be restored from their own files. The caller holds the store lock."""
    fallback = {}
    for task_id, task in store.tasks.items():
        try:
            saved = json.loads((store.task_dir(task_id) / "task.json").read_text(encoding="utf-8"))
            if isinstance(saved, dict) and (saved.get("task_id") or task_id) == task_id:
                continue
        except (OSError, ValueError):
            pass
        fallback[task_id] = {k: v for k, v in task.items() if k not in task_store.INDEX_EXCLUDED_FIELDS}
    if fallback:
        task_store.atomic_json_write(store.index_file(), fallback)
    else:
        store.index_file().unlink(missing_ok=True)


def save_index_after_delete(save: Callable[[], None], store: task_store.TaskStore, notice: str) -> None:
    """Save the task index; in the recovery state a failed write must not stop the rest of a chat's deletion."""
    try:
        save()
    except OSError:
        if not notice:
            raise
        # The partial copy would keep the space that the deleted chat has just freed.
        partial = store.index_file().with_suffix(".tmp")
        partial.unlink(missing_ok=True)
        try:
            compact_index(store)
        except OSError as error:
            partial.unlink(missing_ok=True)
            print(f"Could not save the task index: {error}", flush=True)


def with_startup_notice(page: str, notice: str) -> str:
    """Show the recovery instruction before the chat interface."""
    if not notice:
        return page
    banner = f'<section class="page-banner" role="alert"><p>{escape(notice)}</p></section>'
    return page.replace("<main>", f"<main>{banner}", 1)


def prepare_worker(
    data_root: Path,
    *,
    files: tuple[Callable[[], Any], ...],
    interactions: Callable[[], None],
    close_abandoned: Callable[[], None],
    version_status: Callable[[], dict[str, Any]],
    sandbox_readiness: Callable[[], dict[str, Any]],
    load_chats: tuple[Callable[[], None], ...],
    open_schedules: Callable[[], Any],
    cleanup: tuple[Callable[[], Any], ...],
    redact: Callable[[str], str],
) -> str:
    """Prepare the worker in order, or load chats and attempt retention once for disk recovery."""
    chats_loaded = False
    try:
        # Write starter instructions before config.toml marks the install, and link them after runtime setup.
        # Move the task folders before runtime setup creates the destination and before reading saved chats.
        for step in files:
            step()
        interactions()
        close_abandoned()
        version = version_status()
        sandbox = sandbox_readiness()
        if version["version"]:
            print(f"Codex runtime version: {version['version']}", flush=True)
        else:
            print(f"Codex version probe failed: {version['error']}", flush=True)
        print(f"Codex sandbox preflight: {sandbox['message']}", flush=True)
        for load in load_chats:
            load()
        chats_loaded = True
        open_schedules()
    except Exception as error:
        if not data_disk_full(data_root, error):
            raise
    else:
        return ""

    print(DISK_FULL_NOTICE, flush=True)
    if not chats_loaded:
        for load in load_chats:
            load()
    for clean in cleanup:
        try:
            clean()
        except Exception as exc:
            print(f"Startup cleanup failed: {redact(str(exc))}", flush=True)
    return DISK_FULL_NOTICE


def retire_tool_sockets(data_root: Path) -> None:
    """Remove socket files left by retired tools and Remote Control."""
    for name in ("ha-call.sock", "ha-call-relay.sock", "relay-read.sock", "verification.sock"):
        try:
            (data_root / name).unlink(missing_ok=True)
        except OSError as exc:
            print(f"Could not remove the old socket {name}: {exc}", flush=True)


def prepare_local_docs(ha_docs: Any) -> None:
    """Remove interrupted downloads before preparing the local documentation."""
    for leftover in ("download", "old"):
        shutil.rmtree(ha_docs.sibling(leftover), ignore_errors=True)
    ha_docs.prepare()


def data_mcp_args() -> list[str]:
    """Register the page exchange tools used by chats, schedules and GitHub."""
    settings = {
        "command": sys.executable,
        "args": [str(Path(__file__).with_name("ha_data_mcp.py"))],
        "enabled": True,
        "required": True,
        "startup_timeout_sec": hass_mcp.TOOL_START_SECONDS,
        "tool_timeout_sec": 90,
        "enabled_tools": ["exchange_info", "ask_owner", "report_failure"],
        "tools.exchange_info.approval_mode": "approve",
        "tools.ask_owner.approval_mode": "approve",
        "tools.report_failure.approval_mode": "approve",
    }
    return [argument for name, value in settings.items()
            for argument in ("--config", f"mcp_servers.home_assistant_data.{name}={json.dumps(value)}")]


def scheduling_mcp_args() -> list[str]:
    """Expose owner-reviewed proposals and the schedule list, with no approval tool.

    While scheduled runs are switched off (scheduling.SCHEDULED_RUNS), Codex is offered no scheduling tool.
    """
    if not scheduling.SCHEDULED_RUNS:
        return []
    settings = {
        'command': sys.executable,
        'args': [str(Path(__file__).with_name('scheduling_mcp.py'))],
        'enabled': True, 'required': True,
        'startup_timeout_sec': hass_mcp.TOOL_START_SECONDS, 'tool_timeout_sec': 15,
    }
    for tool in SCHEDULING_TOOLS:
        settings[f'tools.{tool}.approval_mode'] = 'approve'
    return [argument for name, value in settings.items()
            for argument in ('--config', f'mcp_servers.codex_scheduling.{name}={json.dumps(value)}')]


def github_mcp_args() -> list[str]:
    """The GitHub tools: the worker does the git work with the add-on's sign-in, so Codex never holds it.

    github_git is approved ahead. github_push and github_write are "auto" and marked as tools that change something,
    so Codex asks before them according to the chat's mode: the person in Ask for approval, its
    own reviewer in Approve for me, nobody in Full access. Unlike "prompt", "auto" also keeps the answer "Allow for
    this chat" while the thread stays loaded (codex-rs/core/src/mcp_tool_call.rs, requires_mcp_tool_approval_for_mode
    and session_mcp_tool_approval_key, at rust-v0.179.0).

    Not required: a GitHub socket that fails to start must never stop a chat from starting.
    """
    settings = {
        'command': sys.executable,
        'args': [str(Path(__file__).with_name('github_mcp.py'))],
        'enabled': True, 'required': False,
        'startup_timeout_sec': hass_mcp.TOOL_START_SECONDS, 'tool_timeout_sec': 700,
        f'tools.{github_mcp.GIT_TOOL}.approval_mode': 'approve',
        **{f'tools.{name}.approval_mode': 'auto' for name in github_mcp.ASKING_TOOLS},
    }
    return [argument for name, value in settings.items()
            for argument in ('--config', f'mcp_servers.{github_mcp.SERVER_NAME}.{name}={json.dumps(value)}')]


def open_plain_file(path: Path) -> BinaryIO:
    """Open a regular file for reading; raises OSError for a link, a named pipe, a folder or a missing file.

    Codex can write in the folder of the instructions file, so the type is checked on the opened file, not on the path.
    """
    try:
        # O_NONBLOCK: a named pipe would otherwise block this thread until a writer appears; fstat refuses it below.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
        raise OSError(errno.ELOOP, "A link is not read here; put a regular file in its place", str(path)) from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", str(path))
        return os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        raise


class StartFiles:
    """The worker's start-up folders, instruction files, working folder, and runtime configuration."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        task_writable_roots_base: Callable[[], tuple[str, ...]],
        read_options: Callable[[], dict[str, Any]],
        create_persistent_notification: Callable[..., Any],
        api_token: Callable[[], str],
        set_api_token: Callable[[str], Any],
        make_remote_host: Callable[[], Any],
        github_service: Callable[[], Any],
        builtin_instructions_text: Callable[[], str],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._task_writable_roots_base = task_writable_roots_base
        self._read_options = read_options
        self._create_persistent_notification = create_persistent_notification
        self._api_token = api_token
        self._set_api_token = set_api_token
        self._make_remote_host = make_remote_host
        self._github_service = github_service
        self._builtin_instructions_text = builtin_instructions_text

    def task_root(self) -> Path:
        """Return the folder under which every task keeps its files: DATA_ROOT/codex_tasks."""
        return self._paths.data_root / TASK_FOLDER_NAME

    def old_task_roots(self, options: dict[str, Any]) -> list[Path]:
        """The folders that versions before 0.4 kept task files in, which the first start of 0.4 empties."""
        new_root = self.task_root()
        roots = [self._paths.config_root / TASK_FOLDER_NAME]
        saved = str(options.get("task_root") or "").strip()
        if saved.startswith("/") and ".." not in Path(saved).parts:
            # Saved by a version that mapped the configuration folder at OLD_CONFIG_ROOT: it is CONFIG_ROOT now.
            roots.append(Path(from_old_config_path(saved, self._paths.config_root)))
        found: list[Path] = []
        for root in roots:
            # Never the new root, a folder that holds it (such as /data), or one inside it.
            if root in found or root == new_root or new_root.is_relative_to(root) or root.is_relative_to(new_root):
                continue
            found.append(root)
        return found

    def _move_tree(self, source: Path, target: Path) -> None:
        """Move one task folder or file to target: rename on the same file system, else copy whole, then delete.

        The copy goes to a staging name first and is renamed into place only when complete, so an interrupted
        start leaves either the old folder or the moved one, never a half copy under task_root(). The source is
        deleted only after that rename: no copy is kept on either side.
        """
        try:
            os.rename(source, target)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
        staging = self._paths.data_root / TASK_MOVE_STAGING_NAME
        staging.mkdir(parents=True, exist_ok=True)
        staged = staging / target.name
        if staged.is_dir() and not staged.is_symlink():
            shutil.rmtree(staged)
        elif staged.exists() or staged.is_symlink():
            staged.unlink()
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, staged, symlinks=True)
        else:
            shutil.copy2(source, staged, follow_symlinks=False)
        os.rename(staged, target)
        if source.is_dir() and not source.is_symlink():
            shutil.rmtree(source)
        else:
            source.unlink()

    def _is_task_entry(self, entry: Path) -> bool:
        """True for what this app kept in a task folder: the auth folder, or a chat folder that holds a task.json."""
        if entry.is_symlink() or not entry.is_dir():
            return False
        if entry.name == "auth":
            return True
        task_file = entry / "task.json"
        return task_file.is_file() and not task_file.is_symlink()

    def migrate_task_folders(self, options: dict[str, Any] | None = None) -> dict[str, int]:
        """Move every chat's files from the folders older versions used into task_root(), then remove those folders.

        Moves, never copies: each entry is renamed, or copied whole and its source deleted. An entry whose name
        is already taken under task_root() is a chat moved by an earlier, interrupted start: the moved one is kept
        and the old one deleted. From a folder saved in the removed task_root option only the auth folder and chat
        folders (those with a task.json) are taken. A folder is removed only when it is then empty, and a folder that
        cannot be read is logged and counted as failed; the start goes on. Returns the counts.
        """
        options = self._read_options() if options is None else options
        result = {"moved": 0, "kept": 0, "removed_folders": 0, "failed": 0}
        new_root = self.task_root()
        new_root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(new_root, 0o700)
        except OSError:
            pass
        default_root = self._paths.config_root / TASK_FOLDER_NAME
        for root in self.old_task_roots(options):
            if root.is_symlink() or not root.is_dir():
                continue
            try:
                entries = sorted(root.iterdir())
            except OSError as exc:
                result["failed"] += 1
                print(f"Could not list {root} to move the chats out of it: {exc.strerror or exc}", flush=True)
                continue
            for entry in entries:
                # A folder a person saved in the removed task_root option may be shared with other files (even the
                # configuration folder itself): from it take only the sign-in folder and real chat folders.
                if root != default_root and not self._is_task_entry(entry):
                    continue
                target = new_root / entry.name
                try:
                    if target.exists() or target.is_symlink():
                        if entry.is_dir() and not entry.is_symlink():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink()
                        result["kept"] += 1
                    else:
                        self._move_tree(entry, target)
                        result["moved"] += 1
                except OSError as exc:
                    result["failed"] += 1
                    print(f"Could not move {entry.name} out of {root}: {exc.strerror or exc}", flush=True)
            try:
                root.rmdir()
                result["removed_folders"] += 1
            except OSError as exc:
                print(f"Could not remove {root} after moving the chats out of it: {exc.strerror or exc}", flush=True)
        shutil.rmtree(self._paths.data_root / TASK_MOVE_STAGING_NAME, ignore_errors=True)
        if result["moved"] or result["kept"] or result["removed_folders"]:
            print(f"Moved {result['moved']} chat folders to {new_root}; removed {result['removed_folders']} old folders.",
                  flush=True)
        return result

    def retire_public_sign_in_images(self) -> int:
        """Delete the sign-in QR images versions before 0.4 left under www/, then the folder if nothing else is in it.

        Home Assistant serves www/ at /local/ to anyone who can reach it, with no sign-in. Only files this app named
        codex_login_*.svg are deleted; a file someone else put in the folder stays, and so does the folder then.
        Returns how many images were deleted.
        """
        folder = self._paths.old_auth_qr_dir
        if folder.is_symlink() or not folder.is_dir():
            return 0
        deleted = 0
        for path in folder.glob(OLD_AUTH_QR_GLOB):
            try:
                if path.is_file() or path.is_symlink():
                    path.unlink()
                    deleted += 1
            except OSError as exc:
                print(f"Could not delete an old sign-in image: {exc.strerror or exc}", flush=True)
        try:
            folder.rmdir()
        except OSError:
            print(f"Left {folder}: it holds files this app did not write.", flush=True)
        return deleted

    def retire_old_control_folder(self) -> None:
        """Remove the old engine's empty control folder at the start; only an empty plain folder goes, and one line
        says why anything else stayed."""
        folder = self._paths.data_root / OLD_CONTROL_FOLDER_NAME
        if folder.is_symlink():
            print(f"Left {folder}: it is a link, not the old Remote Control's folder.", flush=True)
            return
        if not folder.is_dir():
            return  # Missing, or never made here: nothing to remove and nothing to say.
        try:
            folder.rmdir()  # rmdir removes only an empty folder; anything it cannot remove stays.
        except OSError as exc:
            print(f"Left {folder}: it stays ({exc.strerror or exc}).", flush=True)

    def read_agents_file(self) -> str:
        """Return the text of the workspace instructions file (AGENTS_PATH), empty when there is none.

        Raises ValueError when it is too large and OSError when it is not a regular file.
        """
        try:
            with open_plain_file(self._paths.agents_path) as stream:
                data = stream.read(AGENTS_MAX_BYTES + 1)
        except FileNotFoundError:
            return ""
        if len(data) > AGENTS_MAX_BYTES:
            raise ValueError(f"{self._paths.agents_path} is larger than {AGENTS_MAX_BYTES} bytes")
        return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

    def write_agents_file(self, content: str) -> int:
        """Replace the workspace instructions file (AGENTS_PATH), with a single trailing newline; return its size in bytes.

        The text goes to a new file in the same folder, which then takes the name in one step. So a link with that name is
        replaced, never followed. Raises ValueError when the content is too large.
        """
        if len(content.encode("utf-8")) > AGENTS_MAX_BYTES:
            raise ValueError(f"{self._paths.agents_path} is larger than {AGENTS_MAX_BYTES} bytes")
        encoded = (content.rstrip() + "\n").encode("utf-8")
        mode = 0o644
        try:
            current = self._paths.agents_path.lstat()
            if stat.S_ISREG(current.st_mode):
                mode = current.st_mode & 0o777
        except FileNotFoundError:
            pass
        descriptor, temporary = tempfile.mkstemp(prefix=f".{self._paths.agents_path.name}-", dir=self._paths.agents_path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(encoded)
            os.replace(temporary, self._paths.agents_path)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise
        return len(encoded)

    def write_starter_agents_file(self) -> bool:
        """On the app's first start, give a home with no AGENTS.md the starter text; return True when written.

        The file is created only when nothing has that name, so an owner's file, a
        link or a folder is never replaced. A later start writes nothing, so an
        owner who deletes the starter does not get it back. A failure is logged and
        never stops the start.
        """
        # ensure_runtime_files() writes Codex's config on every start, so the app has started before when it exists.
        if self._paths.codex_config_path.exists():
            return False
        try:
            # The app's own older file in CONFIG_ROOT is moved by migrate_agents_file() first; when that move failed, the
            # owner's rules are still there, so no starter is added beside them. Another tool's file does not count.
            if self.legacy_agents_file_is_ours():
                return False
            self._paths.agents_path.parent.mkdir(parents=True, exist_ok=True)
            starter = self._paths.starter_agents_path.read_bytes()
            # O_EXCL refuses any existing name, a dangling link included, in the same step that creates the file.
            descriptor = os.open(self._paths.agents_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return False
        except OSError as error:
            print(f"Could not write the starter {self._paths.agents_path}: {error}", flush=True)
            return False
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(starter)
        except OSError as error:
            print(f"Could not write the starter {self._paths.agents_path}: {error}", flush=True)
            # O_EXCL above means this call created the file. An empty or cut-off file would block the next try.
            try:
                self._paths.agents_path.unlink()
            except OSError as unlink_error:
                print(f"Could not remove the unfinished {self._paths.agents_path}: {unlink_error}", flush=True)
            return False
        print(f"Wrote the starter workspace instructions to {self._paths.agents_path}.", flush=True)
        return True

    def legacy_agents_file_is_ours(self) -> bool:
        """Return True when /homeassistant/AGENTS.md is a regular file with the starter marker of an older version of this app.

        A link or folder is the owner's own arrangement, and a file without the marker belongs to the owner or to
        another tool, for example a tool that tracks AGENTS.md in git. A file that cannot be read counts as not the
        app's, so it stays where it is.
        """
        try:
            info = self._paths.legacy_agents_path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > AGENTS_MAX_BYTES:
                return False
            return LEGACY_STARTER_MARKER in self._paths.legacy_agents_path.read_bytes()
        except OSError:
            return False

    def migrate_agents_file(self) -> bool:
        """Move this app's older AGENTS.md from HA's config folder into the app's own folder once; True when moved.

        Only a file that legacy_agents_file_is_ours() accepts moves. Any other file stays in /homeassistant, a line goes to
        the log, and the chat page shows legacy_agents_notice(). The app's file is MOVED after a backup copy in the
        app's data folder, never copied: when Codex works from /homeassistant it would read both. Nothing moves when the new
        place already has a file, so neither is overwritten; that case is logged. A failure is logged and never stops
        the start.
        """
        if not os.path.lexists(self._paths.legacy_agents_path):
            return False
        if not self.legacy_agents_file_is_ours():
            print(f"Left {self._paths.legacy_agents_path} in place: this app did not write it. "
                  f"The app's own instructions are {self._paths.agents_path}.", flush=True)
            return False
        if os.path.lexists(self._paths.agents_path):
            print(f"Both {self._paths.legacy_agents_path} and {self._paths.agents_path} exist; left {self._paths.legacy_agents_path} alone. "
                  f"Merge it into {self._paths.agents_path} by hand, then delete it.", flush=True)
            return False
        try:
            self._paths.agents_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self._paths.legacy_agents_path, self._paths.agents_move_backup)
            # O_EXCL: the new place is created only when nothing took the name since the check above.
            descriptor = os.open(self._paths.agents_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(self._paths.agents_move_backup.read_bytes())
            except OSError:
                self._paths.agents_path.unlink(missing_ok=True)
                raise
            self._paths.legacy_agents_path.unlink()
        except OSError as error:
            print(f"Could not move {self._paths.legacy_agents_path} to {self._paths.agents_path}: {error}", flush=True)
            return False
        print(f"Moved the workspace instructions from {self._paths.legacy_agents_path} to {self._paths.agents_path} "
              f"(a backup copy is at {self._paths.agents_move_backup}).", flush=True)
        return True

    def legacy_agents_notice(self) -> str:
        """Return the chat page's notice about AGENTS.md in /homeassistant and the backup of a move; empty when neither exists.

        The page shows the notice until the owner dismisses it. The backup part also tells an owner whose older version
        moved another tool's file where that text went.
        """
        parts = []
        if os.path.lexists(self._paths.legacy_agents_path):
            if self.legacy_agents_file_is_ours():
                parts.append(f"An older copy of this app's instructions is still at {self._paths.legacy_agents_path}, because "
                             f"{self._paths.agents_path} also exists. Merge the two in Workspace instructions, then delete the "
                             f"one in /homeassistant.")
            else:
                parts.append(f"This app did not write {self._paths.legacy_agents_path}, so it stays there. It is not this app's "
                             "workspace instructions. To use its rules here, copy them into Workspace instructions.")
        if self._paths.agents_move_backup.is_file():
            parts.append(f"An earlier start moved {self._paths.legacy_agents_path} into this app's folder, and its text went to "
                         f"Workspace instructions (a backup copy is at {self._paths.agents_move_backup}). If another tool used that "
                         f"file, copy the text back to {self._paths.legacy_agents_path}.")
        return " ".join(parts)

    def link_agents_file(self) -> bool:
        """Make Codex load AGENTS_PATH as its global instructions: a link at CODEX_HOME/AGENTS.md; True when set.

        Codex reads $CODEX_HOME/AGENTS.md (default ~/.codex/AGENTS.md) as its global instructions
        (https://developers.openai.com/codex/guides/agents-md, "Global scope"). A regular file already there
        is never replaced; a link to somewhere else is repointed.
        """
        try:
            self._paths.codex_home.mkdir(parents=True, exist_ok=True)
            if self._paths.codex_agents_link.is_symlink():
                if os.readlink(self._paths.codex_agents_link) == str(self._paths.agents_path):
                    return False
                self._paths.codex_agents_link.unlink()
            elif os.path.lexists(self._paths.codex_agents_link):
                print(f"{self._paths.codex_agents_link} is not a link; left alone, so Codex does not load {self._paths.agents_path}.",
                      flush=True)
                return False
            self._paths.codex_agents_link.symlink_to(self._paths.agents_path)
        except OSError as error:
            print(f"Could not link {self._paths.codex_agents_link} to {self._paths.agents_path}: {error}", flush=True)
            return False
        return True

    def ensure_codex_workdir(self) -> None:
        """Read the working_folder option and make its folder, and always make the default folder too.

        The default folder holds the generated pictures, and Codex works there when the chosen folder cannot be used. The
        owner then gets one log line and one notice with the reason.
        """
        self._state.working_folder_choice["folder"] = None
        problem = ""
        text = str(self._read_options().get("working_folder") or "").strip()
        if text:
            try:
                self._state.working_folder_choice["folder"] = self.make_chosen_folder(text)
            except (OSError, ValueError) as err:
                problem = str(err)
        self._ensure_default_workdir()
        if problem:
            message = f"The working folder {text} is not used: {problem}. Codex works from {self.codex_workdir()}."
            print(message, flush=True)
            self._create_persistent_notification("Codex: the working folder is not used", message, "codex_cli_working_folder")

    def make_chosen_folder(self, text: str) -> Path:
        """Return the folder that the working_folder option names, made when it is missing.

        Raises ValueError or OSError with the reason when it cannot be used. The folders are made one at a time from the
        mapped folder on, and a link stops the walk, so nothing is made behind a link.
        """
        folder = Path(text)
        if not folder.is_absolute() or ".." in folder.parts:
            raise ValueError("it must be a full path without '..'")
        roots = (self._paths.config_root, self._paths.share_root, self._paths.media_root, self._paths.addon_config_root)
        root = next((root for root in roots if folder.is_relative_to(root)), None)
        if root is None:
            raise ValueError(f"it must be one of {', '.join(map(str, roots))}, or a folder inside one")
        if not self.is_plain_folder(root):
            raise ValueError(f"{root} is missing or is not a plain folder")
        for part in self._folders_below(root, folder):
            if part.is_symlink():
                raise ValueError(f"{part} is a link")
            part.mkdir(exist_ok=True)
        return folder

    def _ensure_default_workdir(self) -> None:
        """Create CODEX_WORKDIR if it is missing; log one line when it cannot be used.

        A folder that is there already is left as it is. /media itself is never created, so a missing /media
        leaves Codex in CONFIG_ROOT, unless the option names a good folder. The app does not check that /media is the
        mapped folder: config.yaml maps it (tests/test_codex_workdir.py checks the map). Below /media the folders are
        made one at a time and a link stops the walk, so the start never creates a folder through a link below /media.
        """
        if self._paths.media_root.is_dir():
            try:
                self._make_workdir_below_media()
            except OSError as err:
                print(f"Cannot create {self._paths.codex_workdir}; Codex works from {self.codex_workdir()}: {err}", flush=True)
                return
        if not self.is_plain_folder(self._paths.codex_workdir):
            print(self.workdir_fallback_line(), flush=True)

    def ensure_codex_memory(self) -> None:
        """Make Codex's memory folder and move the notes of versions before 0.6 into it (memory_home); never stop the start."""
        try:
            if not memory_home.prepare(self._paths.config_root):
                return
            workdir = self._paths.codex_workdir if self.is_plain_folder(self._paths.codex_workdir) else None
            moves = memory_home.move_old(self._paths.config_root, workdir)
            if moves:
                self._create_persistent_notification("Codex: the memory has moved",
                                                     memory_home.notice(moves, self._paths.config_root),
                                                     "codex_cli_memory_moved")
        except Exception as error:  # noqa: BLE001 - the app works without the folder; Codex then asks before each note.
            print(f"Codex's memory folder could not be prepared: {error}", flush=True)

    def ensure_terminal_folder(self) -> None:
        """Make the folder of the terminal's sockets before any sandbox starts: codex-bwrap hides only a folder that exists."""
        try:
            terminal_door.prepare_folder(self._paths.terminal_folder)
        except (OSError, terminal_door.FolderError) as error:
            print(f"The terminal's folder cannot be used: {error}", flush=True)

    def workdir_fallback_line(self) -> str:
        """The start's log line when CODEX_WORKDIR cannot be used: the link in the path, or that the folder is missing."""
        link = self._first_link_below_media()
        if link is None:
            return f"{self._paths.codex_workdir} is missing or is not a plain folder; Codex works from {self.codex_workdir()}."
        line = f"{self._paths.codex_workdir} has a link in its path, at {link}; Codex works from {self.codex_workdir()}."
        if link == self._paths.codex_workdir.parent:
            # Codex keeps a folder named .agents read-only inside a writable root. When that name is a link (to
            # anything, or to nothing) it refuses to build the workspace-write sandbox ("crosses writable symlink"), so
            # every command in Ask for approval and Approve for me fails. Read only still runs. Only the owner can remove
            # the link.
            line += (f" Until the link {link} is removed, Codex cannot run commands in Ask for approval or Approve for"
                     " me; Read only still works.")
        return line

    def _first_link_below_media(self) -> Path | None:
        """The first part of the path from /media down to CODEX_WORKDIR that is a link, or None."""
        return next((folder for folder in self._folders_below(self._paths.media_root, self._paths.codex_workdir)
                     if folder.is_symlink()), None)

    def _make_workdir_below_media(self) -> None:
        """Make each missing folder from /media down to CODEX_WORKDIR; stop at the first link."""
        for folder in self._folders_below(self._paths.media_root, self._paths.codex_workdir):
            if folder.is_symlink():
                return
            folder.mkdir(exist_ok=True)

    def _folders_below(self, root: Path, target: Path) -> list[Path]:
        """Each folder from root down to target, root itself left out: for the default, /media/.agents, then its codex."""
        folders = []
        folder = root
        for part in target.relative_to(root).parts:
            folder = folder / part
            folders.append(folder)
        return folders

    def is_plain_folder(self, folder: Path) -> bool:
        """Whether folder exists with no link in any part of its path, so a link cannot point Codex somewhere else."""
        return folder.is_dir() and folder.resolve() == folder

    def working_folder(self) -> Path:
        """The folder that Codex's texts name: the chosen one while it is a real folder, else the default CODEX_WORKDIR."""
        chosen = self._state.working_folder_choice["folder"]
        return chosen if chosen is not None and self.is_plain_folder(chosen) else self._paths.codex_workdir

    def codex_workdir(self) -> str:
        """The folder each Codex process starts in: working_folder(), or CONFIG_ROOT when the default is not a real folder."""
        folder = self.working_folder()
        return str(folder if self.is_plain_folder(folder) else self._paths.config_root)

    def task_writable_roots(self) -> list[str]:
        """TASK_WRITABLE_ROOTS, and the chosen working folder at the end while it is a real folder.

        A project below a folder named .agents is read-only without a root of its own. A root that does not exist makes
        every command fail, so each turn calls this again.
        """
        folder = str(self.working_folder())
        known = folder in self._task_writable_roots_base() or folder == str(self._paths.codex_workdir)
        return [*self._task_writable_roots_base(), *([] if known else [folder])]

    def relay_writable_roots(self) -> list[str]:
        """Return the chat page's writable folders for a chat from the ChatGPT app, the memory folder last.

        The page sends task_writable_roots() with each turn; a chat from the app has only the process's config. Without
        these folders it may write only its start folder (codex_workdir) and asks before each change in CONFIG_ROOT.
        """
        return [*self.task_writable_roots(), *memory_home.root(self._paths.config_root)]

    def builtin_instructions(self) -> str:
        """The built-in layer as Codex and the Settings page get it, with the name of the working folder filled in."""
        return self._builtin_instructions_text().replace("@@WORKDIR@@", str(self.working_folder()))

    def write_git_identity_defaults(self, options: dict[str, Any]) -> None:
        """Give Git a system-level fallback. Each checkout can still set its own name and email."""
        name = str(options.get("git_author_name") or "").strip() or "ChatGPT Codex"
        email = str(options.get("git_author_email") or "").strip() or "noreply@openai.com"
        destination = self._paths.data_root / "codex-git-defaults"
        # Let Git quote option values. Replace the complete file so a restart cannot leave half an identity.
        with tempfile.TemporaryDirectory(dir=self._paths.data_root) as folder:
            config = Path(folder) / "gitconfig"
            for key, value in (("include.path", "/etc/gitconfig"), ("user.name", name), ("user.email", email)):
                subprocess.run(["git", "config", "--file", str(config), "--", key, value], check=True)
            config.replace(destination)

    def ensure_runtime_files(self) -> None:
        """Create the worker's folders, make an API token if there is none, and write Codex's config."""
        self._paths.codex_home.mkdir(parents=True, exist_ok=True)
        self._paths.data_root.mkdir(parents=True, exist_ok=True)
        self.write_git_identity_defaults(self._read_options())
        # The folders of the Remote Control host's socket, before any chat can start: codex-bwrap hides only what exists.
        self._make_remote_host().prepare()
        self.task_root().mkdir(parents=True, exist_ok=True)
        self.ensure_codex_workdir()
        self.ensure_codex_memory()
        # The GitHub sign-in's private folder: 0700, masked in every sandbox (codex-bwrap).
        self._github_service().store.ensure()
        # Earlier versions wrote new options to this name first; write_local_option now uses the private folder above.
        self._paths.options_path.with_suffix(".tmp").unlink(missing_ok=True)
        if not self._api_token():
            self._set_api_token(secrets.token_urlsafe(32))
        self._paths.codex_config_path.write_text(self.runtime_config_text(), encoding="utf-8")

    def runtime_config_text(self) -> str:
        """Return the config.toml of Codex for the options and the working folder of now."""
        # Default's settings; each chat turn passes its own mode's settings (mode_settings).
        default = protected_policy.MODES[protected_policy.DEFAULT_MODE]
        return "\n".join(
            [
                "check_for_update_on_startup = false",
                f'approval_policy = "{default["approval_policy"]}"',
                # Always named: since 0.180.0 Codex picks its own reviewer for a workspace-write chat that names none.
                f'approvals_reviewer = "{default["approvals_reviewer"]}"',
                f'sandbox_mode = "{default["sandbox"]}"',
                'web_search = "cached"',
                # Enrollment is in Codex's SQLite state, not in the image or
                # the transient local control socket. Pin it to durable data.
                f'sqlite_home = {json.dumps(str(self._paths.codex_home))}',
                f"developer_instructions = {json.dumps(self.builtin_instructions(), ensure_ascii=False)}",
                # The Remote Control host unloads a chat once every client let go of it, as the page's own process does
                # (codex_host.UNLOAD_ARGS). Codex waits 60 seconds otherwise, and a chat would keep its old folder.
                "thread_unload_delay_secs = 0",
                *self.remote_host_config_lines(),
                "",
            ]
        )

    def mcp_config_lines(self, args: list[str], *, optional: bool = False) -> list[str]:
        """Return config.toml lines for the "--config mcp_servers.<server>.<key>=<value>" pairs of one launch.

        The Remote Control host takes no command line options, so each pair becomes a line with the same key and value.
        With `optional`, a server the launch marks required is made optional for the host instead: a tool program that
        cannot start must never stop the host from starting, and the page checks the tools it needs at wake.
        """
        lines = []
        for flag, entry in zip(args[::2], args[1::2]):
            if flag != "--config" or not entry.startswith("mcp_servers."):
                continue
            key, value = entry.split("=", 1)
            lines.append(f"{key} = false" if optional and key.endswith(".required") else f"{key} = {value}")
        return lines

    def remote_host_config_lines(self) -> list[str]:
        """Return the config.toml lines that the Remote Control host needs, since it takes no command line options.

        The data, scheduling and GitHub tool servers get the settings that build_app_server_args passes to the page's
        process, made optional for the host (mcp_config_lines). The Home Assistant MCP server, when its option is on,
        has the name and the values that the terminal and each chat of the page pass as options, so no chat gets it
        twice. No credential is in any of them: hass_mcp_launch.py reads it. The writable folders are a table, so they
        come last: a plain line after a table would belong to that table.
        """
        server_lines = []
        if hass_mcp.enabled(self._read_options()):
            server_lines = [f"mcp_servers.{hass_mcp.SERVER_NAME}.{name} = {json.dumps(value)}"
                            for name, value in hass_mcp.settings(sys.executable).items()]
        server_lines += [*self.mcp_config_lines(data_mcp_args(), optional=True),
                         *self.mcp_config_lines(scheduling_mcp_args(), optional=True),
                         *self.mcp_config_lines(github_mcp_args(), optional=True)]
        # A TOML text refuses the surrogate pairs that json.dumps writes for some letters, so the letters stay as they are.
        roots = json.dumps(self.relay_writable_roots(), ensure_ascii=False)
        return [*server_lines, "", "[sandbox_workspace_write]", f"writable_roots = {roots}"]
