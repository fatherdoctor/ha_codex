"""The running exchange of each chat: which one it is, and the notes that its exchange_info tool returns."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import socketserver
import sys
import threading
from typing import Any, Callable

import tool_threads
from task_store import TaskStore


class DataError(ValueError):
    """Carry a controlled, credential-free explanation suitable for a tool response."""


class HomeAssistantData:
    """Know each chat's running exchange and answer its exchange_info calls; it reads nothing from Home Assistant."""

    def __init__(self, store: TaskStore, export_root: str | Path, *, ha_token: Callable[[], str],
                 api_token: Callable[[], str], read_options: Callable[[], dict[str, Any]],
                 redact: Callable[[str], str], diagnostics: Any = None) -> None:
        """Bind the chat store and the folder in which versions before 0.7.1 saved history for a message.

        The worker passes the other arguments as it did for the recorder reads. No request uses them now.
        """
        self.store = store
        self.ha_token = ha_token
        self.api_token = api_token
        self.read_options = read_options
        self.redact = redact
        self.diagnostics = diagnostics
        self.lock = threading.RLock()
        # One private exchange id per running task. A chat's tool request no longer carries it (it names its
        # thread, tool_threads.py); the name is kept from earlier versions.
        self.capabilities = {}
        self.turns = {}
        self.export_root = Path(export_root).absolute()
        self.exchange_notes = {}
        # The notes Codex read in each exchange (read_exchange_info), so the worker can record what a thread knows.
        self.exchange_reads = {}

    def begin(self, task_id: str) -> str:
        """Start the exchange's tool state: a new exchange id and the turn.

        The exchange id stays in the worker. A request names its chat by thread id (tool_threads).
        """
        with self.store.lock:
            turn = self.store.tasks.get(task_id, {}).get("current_turn_id")
            with self.lock:
                self.end(task_id)
                capability = secrets.token_urlsafe(32)
                self.capabilities[task_id] = capability
                self.turns[task_id] = turn
        return capability

    def end(self, task_id: str) -> None:
        """Revoke access and forget the exchange's notes, including on cancellation."""
        with self.lock:
            for records in (self.capabilities, self.turns, self.exchange_notes, self.exchange_reads):
                records.pop(task_id, None)

    def set_exchange_info(self, task_id: str, info: dict[str, Any]) -> None:
        """Keep what exchange_info returns for the task's running exchange; end() removes it."""
        with self.lock:
            self.exchange_notes[task_id] = dict(info)
            self.exchange_reads.pop(task_id, None)

    def exchange_info_read(self, task_id: str) -> dict[str, Any] | None:
        """The notes Codex read in the running exchange, or None when it did not call exchange_info."""
        with self.lock:
            read = self.exchange_reads.get(task_id)
        return None if read is None else dict(read)

    def remove_exports(self, directory: Path) -> None:
        """Delete one left-over export directory; never follow a symlink in its place."""
        try:
            if directory.is_symlink():
                directory.unlink()
            else:
                shutil.rmtree(directory)
        except FileNotFoundError:
            pass
        except OSError:
            # The next start tries again; the worker must start all the same.
            print("Could not remove temporary historical data files", file=sys.stderr, flush=True)

    def cleanup(self) -> None:
        """Remove the history that a worker before 0.7.1 left when it stopped in the middle of a message."""
        if self.export_root.is_symlink():
            # Keep the worker available, but delete nothing through the link.
            print("Historical data storage was replaced; skipping cleanup", file=sys.stderr, flush=True)
            return
        if not self.export_root.exists():
            return
        for directory in self.export_root.glob("turn-*"):
            if directory.is_dir() or directory.is_symlink():
                self.remove_exports(directory)

    def exchange_for(self, thread_id: str) -> tuple[str | None, str | None]:
        """Return (task, exchange id) for the chat that the thread belongs to, or (None, None).

        The chat must have a running exchange that is not canceled. The exchange id never leaves the worker.
        """
        task_id = tool_threads.CHATS.task_for(thread_id)
        if task_id is None:
            return None, None
        with self.lock:
            exchange = self.capabilities.get(task_id)
        if exchange is None or not self.active(task_id, exchange):
            return None, None
        return task_id, exchange

    def active(self, task_id: str, capability: str | None) -> bool:
        """Require the original running turn and refuse cancellation or a replaced credential."""
        with self.store.lock:
            with self.lock:
                current, turn = self.capabilities.get(task_id), self.turns.get(task_id)
                task = self.store.tasks.get(task_id, {})
                return bool(current == capability and turn and task.get("current_turn_id") == turn
                            and task.get("status") == "running" and not task.get("cancellation_requested"))

    def dispatch(self, payload: Any) -> dict[str, Any]:
        """Answer exchange_info for the running exchange of the chat that asks, and refuse every other operation."""
        if not isinstance(payload, dict):
            raise DataError("Expected a data request")
        task_id, _exchange = self.exchange_for(payload.get("thread_id"))
        if task_id is None:
            raise DataError("No running exchange for this chat")
        if payload.get("operation") != "exchange_info":
            return {"status": "unavailable", "message": "Only exchange_info is supported"}
        return self.read_exchange_info(task_id, payload)

    def read_exchange_info(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Return the running exchange's notes. It reads no Home Assistant data."""
        if set(payload) - {"operation", "thread_id"}:
            raise DataError("exchange_info takes no arguments")
        with self.lock:
            info = self.exchange_notes.get(task_id)
            if info is not None:
                self.exchange_reads[task_id] = dict(info)
        if info is None:
            return {"status": "unavailable", "message": "No details are recorded for this exchange"}
        return {"status": "observed", "operation": "exchange_info", **info}

    def serve(self, path: str | Path) -> socketserver.BaseServer:
        """Start an owner-only Unix socket serving one bounded request per connection for a running exchange."""
        engine = self

        class Handler(socketserver.StreamRequestHandler):
            """Read one JSON line and return one JSON line."""

            def handle(self):
                """Refuse oversized/malformed requests and keep raw transport failures out of responses."""
                self.request.settimeout(60)
                try:
                    raw = self.rfile.readline(16385)
                    if len(raw) > 16384:
                        raise ValueError("Request too large")
                    result = engine.dispatch(json.loads(raw))
                except (OSError, ValueError):
                    result = {"status": "unavailable", "message": "Invalid or expired data request"}
                try:
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass

        Path(path).unlink(missing_ok=True)
        service = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        service.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        return service
