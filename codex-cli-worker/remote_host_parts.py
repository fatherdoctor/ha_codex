"""The page's connection to the Remote Control host's socket, apart from the host itself.

remote_host.py owns the host: the owner's choice, its commands one at a time, and the state the page shows. This file
owns the two classes that carry the page's own traffic over that socket:

- HostLine: one client's connection, seen as the line reader and line writer codex_host expects.
- SharedHost: a page client on the existing Remote Control process.

Methods look up dependencies through remote_host so callers can replace them there.
Local imports let either module load first.
"""

from __future__ import annotations

import types
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import codex_host

CONNECT_SECONDS = 120.0
# The statuses of a thread that runs no turn (ThreadStatus at rust-v0.179.0); any other one keeps a due restart waiting.
QUIET_STATUS = ("idle", "notLoaded", "systemError")
# A tool program's runtimeStatus (McpServerConnectionStatus) in the words of its startup notice; the others still start.
TOOL_STATUS = {"connected": "ready", "failed": "failed", "cancelled": "cancelled", "disabled": "failed",
               "authenticationRequired": "failed"}
TOOL_POLL_SECONDS = 0.25
# Codex's refusal while a thread unloads; _ask_open sends the request again until the thread has closed.
CLOSING = "is closing; retry"
# How long a close waits for the connection's own close, and then once more after it shut the socket down. A test
# replaces it in this module.
CLOSE_SECONDS = 2.0


class HostLine:
    """One client's connection to the host's socket, seen as the line reader and line writer codex_host expects.

    The host speaks WebSocket over its Unix socket. Each message holds whole JSON-RPC lines, and the host puts no
    newline at the end of one, so the end of a message is the end of a line. Each flush goes out as one message.
    Closing the line closes this connection only: the host goes on for every other client.

    `raw` is the socket below the connection. A close that the connection does not finish in time shuts it down,
    which ends the receive of the frame reader.
    """

    def __init__(self, connection: Any, raw: Any = None) -> None:
        import remote_host
        self.connection = connection
        self._raw = raw if raw is not None else getattr(connection, "sock", None)
        self._pending: deque[str] = remote_host.deque()
        self._condition = remote_host.threading.Condition()
        self._closed = False
        self._closing = False  # close() ran or runs: a second call does nothing.
        self._write_lock = remote_host.threading.Lock()
        self._outbox: list[str] = []
        self._last_frame = remote_host.time.monotonic()  # When the last frame came, or when the line was made.
        self.frame_reader = remote_host.threading.Thread(target=self._read_frames, daemon=True,
                                                         name="shared-host-frame-reader")
        self.frame_reader.start()

    @classmethod
    def connect(cls, path: Path, timeout: float = CONNECT_SECONDS) -> HostLine:
        """Open the host's Unix socket and speak WebSocket on it; a failure raises and leaves no socket behind."""
        import remote_host
        import websocket  # The installed WebSocket library from the proof (websocket-client).
        raw = remote_host.socket.socket(remote_host.socket.AF_UNIX)
        raw.settimeout(timeout)
        try:
            raw.connect(str(path))
            # The library checks the text of a frame byte by byte in Python, which takes seconds for a large one. Its
            # own decode of the text refuses bad bytes too.
            connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=timeout,
                                                     skip_utf8_validation=True)
        except BaseException:
            raw.close()
            raise
        raw.settimeout(None)  # The reader waits for messages until the connection closes, as the proof did.
        return cls(connection, raw)

    def write(self, text: str) -> None:
        """Buffer one written line; flush sends it as one frame. A closed line refuses every write."""
        with self._write_lock:
            if self._closed:
                raise OSError("the shared line is closed")
            self._outbox.append(text)

    def flush(self) -> None:
        """Send every buffered line as one frame; a frame the connection cannot take ends the line."""
        with self._write_lock:
            if not self._outbox:
                return
            text = "".join(self._outbox)
            self._outbox.clear()
        try:
            self.connection.send(text)
        except Exception as exc:
            self.close()
            raise OSError("the shared line broke") from exc

    def _read_frames(self) -> None:
        """Keep the lines of every message until the connection ends; readline hands them out."""
        import remote_host
        try:
            while True:
                frame = self.connection.recv()
                if not frame:
                    break
                text = frame if isinstance(frame, str) else frame.decode("utf-8", "replace")
                self._last_frame = remote_host.time.monotonic()
                with self._condition:
                    self._pending.extend(f"{line}\n" for line in text.split("\n") if line.strip())
                    self._condition.notify_all()
        except Exception:
            pass
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def readline(self) -> str:
        """The next line of the connection, or "" when it has ended."""
        with self._condition:
            self._condition.wait_for(lambda: self._pending or self._closed)
            return self._pending.popleft() if self._pending else ""

    def quiet_seconds(self) -> float:
        """How long ago the last frame came on this line, or the line was made when none has come."""
        import remote_host
        return remote_host.time.monotonic() - self._last_frame

    def close(self) -> None:
        """Close this connection only; the host serves every other client on its own. Done twice is done once.

        The close takes a bounded time, also when the host answers nothing. The WebSocket library reads the host's
        answer to its close under the lock that the frame reader holds while it waits for a frame, so its close does
        not return on a silent line. It runs on a thread of its own for CLOSE_SECONDS; after that the socket below
        is shut down, which ends the frame reader's receive and, with it, the library's close.
        """
        import remote_host
        with self._write_lock:
            first = not self._closing
            self._closing = self._closed = True
        with self._condition:
            self._condition.notify_all()
        if not first:
            return
        closer = remote_host.threading.Thread(target=self._close_connection, daemon=True, name="shared-host-close")
        closer.start()
        closer.join(CLOSE_SECONDS)
        if closer.is_alive():
            if self._raw is not None:
                with remote_host.suppress(Exception):
                    self._raw.shutdown(remote_host.socket.SHUT_RDWR)
            closer.join(CLOSE_SECONDS)

    def _close_connection(self) -> None:
        """The connection's own close, which says goodbye to the host when the host still listens."""
        import remote_host
        with remote_host.suppress(Exception):
            self.connection.close()


class SharedHost(codex_host.CodexHost):
    """A page client on the existing Remote Control process."""

    def __init__(self, socket_path: Path, *, connector: Callable[[Path], HostLine] | None = None, **options: Any) -> None:
        import remote_host
        self.socket_path = remote_host.Path(socket_path)
        self.connector = connector or remote_host.HostLine.connect
        self._join_lock = remote_host.threading.Lock()
        self._join_queue: set[Any] = set()  # The joins that wait for that lock; one of them joins the line next.
        self._leave = False  # The page left on purpose: the line stays closed and nothing joins again.
        self._early: list[tuple[Any, dict[str, Any]]] = []  # (session, notice) kept until the turn is identified.
        self._restart_due = False
        self.old_rules: set[str] = set()  # Threads that still run on an earlier folder or instructions (server.py).
        options["session_file"] = lambda _thread_id: None

        def open_line(_args: list, _env: dict) -> types.SimpleNamespace:
            """The socket join as a start: any failure of it is an OSError the start path retries once."""
            if self._leave:  # Read under the lock, so a leave that came first always wins.
                raise OSError("the page left the shared chat")
            try:
                line = self.connector(self.socket_path)
            except Exception as exc:  # a handshake failure is a start failure, like a dead socket.
                raise OSError(f"the host's socket did not take the connection: {exc}") from exc
            return remote_host.types.SimpleNamespace(line=line, stdin=line, stdout=line, stderr=remote_host.io.StringIO(), poll=lambda: None)

        super().__init__(spawn=open_line, reap=lambda process: process.line.close(), **options)

    @property
    def restart_due(self) -> bool:
        """Whether the host itself has to restart. A new line to the same host changes nothing in it, so this stays
        True until the host has restarted: the page then joins it with a new SharedHost."""
        return self._restart_due

    @restart_due.setter
    def restart_due(self, due: bool) -> None:
        self._restart_due = self._restart_due or due

    def _start(self, new_fingerprint: dict[str, str]) -> bool:
        """Start the line; a join that failed is tried once more, unless the page left on purpose meanwhile."""
        result = super()._start(new_fingerprint)
        if not result and self.process is None and not self._closed and not self._leave:
            result = super()._start(new_fingerprint)
        return result

    def close_line(self) -> None:
        """Close the page's connection without waiting, for good; the host serves the other client on its own."""
        with self.lock:
            self._leave = True
            process = self.process
        if process is not None:
            process.line.close()

    def leave(self) -> None:
        """Close the line, end the page's running exchanges, and disable reconnect."""
        self.close_line()
        with self.lock:
            taken = self._take_process() if self.process is not None and not self._closed else None
        if taken is not None:
            self._finish_stop(taken, "the page left the shared chat", "The page left the shared chat.")

    def _line_facts(self) -> tuple[float, list[tuple[str, Any]]]:
        """The time since the last frame on this line, and the two threads that read it: the one that takes the
        frames from the socket and the one that gives each line to its place. Lock held."""
        line = getattr(self.process, "line", None)
        if not isinstance(line, HostLine):
            return super()._line_facts()
        return line.quiet_seconds(), [("frame reader", line.frame_reader),
                                      ("line reader", self._readers[0] if self._readers else None)]

    def _unload(self, thread_id: str) -> bool:
        """Release this client's subscription even if other clients keep the thread loaded."""
        self._call("thread/unsubscribe", {"threadId": thread_id})
        return True

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request of the host; after the load of a chat, also ask for the state of its tool programs."""
        import remote_host
        generation = self._generation
        result = self._ask_open(method, params)
        if method in ("thread/start", "thread/resume"):
            remote_host.threading.Thread(target=self._watch_tools, args=((result.get("thread") or {}).get("id"), generation),
                             daemon=True, name="shared-host-tools").start()
        return result

    def _ask_open(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request; one that meets a thread which is just unloading is sent again until the thread has closed."""
        import remote_host
        deadline = self.clock() + remote_host.UNLOAD_SECONDS
        while True:
            try:
                return super()._call(method, params)
            except remote_host.codex_host.HostError as exc:
                if remote_host.CLOSING not in str(exc) or self.clock() >= deadline:
                    raise
            remote_host.time.sleep(remote_host.TOOL_POLL_SECONDS)

    def _watch_tools(self, thread_id: Any, generation: int) -> None:
        """Ask for the tool programs that a waking chat waits for: a client that joins a thread which another
        client loaded gets no startup notice (seen in the first card's proof)."""
        import remote_host
        deadline = self.clock() + self.ready_timeout
        while self.clock() < deadline:
            with self.lock:
                chat = self.chats.get(self.chat_for_thread(thread_id))
                names = list(chat.tool_names) if chat is not None else []
                waiting = self._tool_report(names, thread_id)[1]
                over = (chat is not None and chat.live) or (bool(names) and not waiting)
                if over or generation != self._generation or self.process is None:
                    return
            for name in waiting:
                with remote_host.suppress(remote_host.codex_host.HostError):
                    page = self._call("mcpServerStatus/list", {"threadId": thread_id, "serverName": name})
                    for entry in page.get("data") or []:
                        if entry.get("name") == name and entry.get("runtimeStatus") in remote_host.TOOL_STATUS:
                            with self.lock:
                                self._tool_status[(thread_id, name)] = remote_host.TOOL_STATUS[entry["runtimeStatus"]]
                                self._notice.notify_all()
            remote_host.time.sleep(remote_host.TOOL_POLL_SECONDS)

    def apply_settings(self, thread_id: str, settings: dict[str, Any], load: dict[str, Any]) -> bool:
        """Give the host a chat's policy fields for its next turn; True only when the host acknowledged them. A thread
        that nobody has loaded is loaded with `load` for the update and let go again. A lost answer is settled by a
        second update on a new line: the same update twice is the same setting."""
        import remote_host
        for _ in range(2):
            if not self.join():
                continue
            with remote_host.suppress(remote_host.codex_host.HostError, OSError, ValueError), self._wake_lock:
                loaded = thread_id in self.loaded_threads()
                if not loaded:
                    self._ask_open("thread/resume", {**load, "threadId": thread_id})
                try:
                    self._call("thread/settings/update", {"threadId": thread_id, **settings})
                finally:
                    if not loaded:
                        with remote_host.suppress(remote_host.codex_host.HostError):
                            self._call("thread/unsubscribe", {"threadId": thread_id})
                return True
        return False

    def loaded_threads(self) -> list[str]:
        """Every thread the host has loaded, for any client; HostError also for an answer that cannot be read."""
        import remote_host
        threads: list[str] = []
        cursor: Any = None
        while True:
            page = self._call("thread/loaded/list", {"limit": 50, "cursor": cursor})
            data = page.get("data") if isinstance(page, dict) else None
            if not isinstance(data, list) or not all(isinstance(item, str) and item for item in data):
                raise remote_host.codex_host.HostError("the list of loaded threads cannot be read")
            threads.extend(data)
            cursor = page.get("nextCursor")
            if not cursor:
                return threads

    def host_reports_work(self) -> bool:
        """Whether the host reports work on any loaded thread, also on one this page never subscribed to. A query
        that fails and an unknown status count as work: only a quiet host lets a restart through."""
        import remote_host
        try:
            for thread_id in self.loaded_threads():
                read = self._call("thread/read", {"threadId": thread_id, "includeTurns": False})
                thread = read.get("thread")
                status = thread.get("status") if isinstance(thread, dict) else None
                kind = status.get("type") if isinstance(status, dict) else None
                if not isinstance(kind, str) or kind not in remote_host.QUIET_STATUS:
                    return True
            return False
        except (remote_host.codex_host.HostError, OSError, ValueError):
            return True

    def join(self) -> bool:
        """Whether the line is up; join the socket when it is not. A line the page left joins nothing again."""
        waiting = object()  # This join's place in the queue of the joins that wait for the lock a join takes.
        with self.lock:
            self._join_queue.add(waiting)
        try:
            with self._join_lock:  # A second caller waits until the first one has initialized the line.
                with self.lock:
                    self._join_queue.discard(waiting)
                    if self._closed or self._leave or not self.enabled():
                        return False
                    if self.process is not None:
                        return True
                return self._start({})
        finally:
            with self.lock:
                self._join_queue.discard(waiting)

    def ready_for_message(self) -> bool:
        """Whether a new message may start here: never while a restart of the host is due, with or without a line.
        The worker does that restart once nothing works (server.restart_host_when_idle)."""
        return not self.restart_due and self.join() and not self.restart_due

    def _crash(self, generation: int, reason: str) -> None:
        """A broken shared line fails the page's running exchanges and joins again, without charging the crash
        budget of the worker's own process. A line the page closed on purpose stays closed.

        One join waits for the host at a time. A join that waits for the lock a join takes covers a break of the same
        line: it sees the line down and joins it again. A join that runs does not cover one, for it may bring the line
        up while the line ends under it, so a break it does not cover starts a join of its own. A host that takes the
        connection and answers no `initialize` therefore leaves one join running and one waiting, and not one more
        each time it stays silent.
        """
        import remote_host
        with self.lock:
            if generation != self._generation or self.process is None or self._leave:
                return
            taken = self._take_process()
            self._early.clear()
        self._finish_stop(taken, None, failure="The shared connection ended before the exchange finished; the "
                           "message may have run, so check the chat's history before sending it again.")
        with self.lock:
            if self._closed or self._leave or not self.enabled():
                return
            if self._join_queue:
                return  # A join waits for the lock a join takes already: it joins the line again.
            self.log("The shared connection ended; joining the host's socket again.")
            # join, not ready_for_message: the line comes back also while a restart of the host is due.
            self._restart_thread = remote_host.threading.Thread(target=self.join, daemon=True, name="shared-host-restart")
            self._restart_thread.start()

    def _route(self, message: dict[str, Any], generation: int) -> None:
        """Route replies and owned requests, buffering notices until the start reply."""
        import remote_host
        with self.lock:
            if generation != self._generation:
                return
            request_id = message.get("id")
            method = message.get("method")
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if request_id is not None and not method:
                session = self._reply_owner(request_id)
                if session is None:
                    return
            elif request_id is not None:
                if not self._owned_turn(params):
                    return
                session = self._session_for(params)
            else:
                if not self._noted_later(method, params):
                    self._note(method, params)
                session = self._session_for(params)
                if session is None:
                    # _deliver does not see this item, so note it here: a helper can start a helper after the chat was
                    # left. An item on the chat's own thread can be of another client's turn, so it is not noted.
                    thread_id = remote_host.codex_host._thread_of(params)
                    chat = self.chats.get(self.chat_for_thread(thread_id))
                    if method in ("item/started", "item/completed") and (chat is None or chat.thread_id != thread_id):
                        self._note(method, params)
                    return
                if self._early_needed(session, params):
                    self._early.append((session, message))
                    return
        self._deliver(session, message)

    def _deliver(self, session: Any, message: dict[str, Any]) -> None:
        """Deliver the message and drain buffered notices after the start reply identifies the turn."""
        import remote_host
        params = message.get("params") or {}
        turn_id = self._notice_turn_id(params)
        session_turn = getattr(session, "turn_id", "")
        thread_id = remote_host.codex_host._thread_of(params)
        method = message.get("method")
        # A turn that ends before the page's turn has a name (a compaction still waits for it) is another client's.
        if method in ("turn/started", "turn/completed") and not turn_id:
            return  # A turn without an ID cannot be attributed to this session.
        if turn_id and turn_id != session_turn and (session_turn or method == "turn/completed"):
            if thread_id not in getattr(session, "child_threads", ()):
                return
        with self.lock:
            if self._session_for(params) is session and self._noted_later(method, params):
                self._note(method, params)
        if method == "turn/completed" and turn_id and turn_id == session_turn:
            with self.lock:
                task_id = self.chat_for_thread(thread_id)
                if thread_id == getattr(session, "thread_id", None) and self._session_for(params) is session and task_id:
                    remote_host.tool_threads.CHATS.release(task_id)
        try:
            session.receive(message)
        except Exception as exc:  # any error of one session ends that exchange, never the reader.
            with self.lock:
                self._early = [item for item in self._early if item[0] is not session]
            session.fail(f"The shared permission connection failed: {exc}")
            return
        if message.get("id") is not None and getattr(session, "turn_id", ""):
            with self.lock:
                kept = [item for item in self._early if item[0] is session]
                self._early = [item for item in self._early if item[0] is not session]
            for item, buffered in kept:
                self._deliver(item, buffered)

    def _session_for(self, params: dict[str, Any]) -> Any:
        """The session of the chat the message's thread belongs to, or None. Lock held."""
        import remote_host
        thread_id = remote_host.codex_host._thread_of(params)
        chat = self.chats.get(self.chat_for_thread(thread_id))
        if chat is None and isinstance(thread_id, str):
            chat = next((item for item in self.chats.values() if thread_id in item.child_threads
                         or thread_id in getattr(item.session, "child_threads", ())), None)
        return chat.session if chat is not None else None

    def _noted_later(self, method: Any, params: dict[str, Any]) -> bool:
        """Whether _deliver notes this notice, once it is known to belong to the page's turn: an item, and a turn on
        the chat's own thread while a page session is attached. Another client's turn is then never noted. Lock held."""
        import remote_host
        thread_id = remote_host.codex_host._thread_of(params)
        chat = self.chats.get(self.chat_for_thread(thread_id))
        attached = chat is not None and chat.session is not None and chat.thread_id == thread_id
        return method in ("item/started", "item/completed") or (attached and method in ("turn/started", "turn/completed"))

    def _owned_turn(self, params: dict[str, Any]) -> bool:
        """Whether a request of Codex belongs to this page's own turn or its helpers, by RPC and turn ID. Lock held."""
        session = self._session_for(params)
        if session is None:
            return False
        thread_id = params.get("threadId")
        if isinstance(thread_id, str) and thread_id and thread_id in getattr(session, "child_threads", ()):
            return True  # A helper's request: the session answers it without a card of its own.
        turn_id = params.get("turnId")
        return isinstance(turn_id, str) and bool(turn_id) and turn_id == getattr(session, "turn_id", "")

    def _early_needed(self, session: Any, params: dict[str, Any]) -> bool:
        """Buffer early turn notices. Compaction learns its turn ID from a notice."""
        import remote_host
        turn_id = self._notice_turn_id(params)
        return bool(turn_id and not getattr(session, "turn_id", "")
                    and getattr(session, "_turn_method", None) != remote_host.approvals.COMPACT_REQUEST)

    @staticmethod
    def _notice_turn_id(params: dict[str, Any]) -> str:
        turn = params.get("turn")
        value = params.get("turnId") or (turn.get("id") if isinstance(turn, dict) else None)
        return value if isinstance(value, str) else ""
