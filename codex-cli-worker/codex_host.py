"""Keep one `codex app-server` process alive and run each chat as a thread in it.

This module is the host of that process. The worker asks it first for each exchange (server.py,
run_live_exchange) while the owner's warm_start option is on, and starts a Codex process for the exchange, as
before, when the host cannot take it.

What the host does:

- It starts the process with `thread_unload_delay_secs=0` and sends `initialize` once.
- A chat is live (its thread is loaded, with its tool programs) or paused (unloaded; its history stays in its session
  file). `wake` loads a chat with `thread/start` or `thread/resume` and waits until each named tool program is ready.
  `pause` sends `thread/unsubscribe` and waits for `thread/closed`.
- At most `LIVE_CHATS_MAX` chats are live. To wake one more, the host pauses the idle live chat that was used longest
  ago, and the selected chat last. A chat with a running exchange is never paused. When every live chat works, `wake`
  raises `AllChatsBusy` and the caller keeps the message in its queue.
- One reader thread reads the process output for its whole life and gives each line to one place, by the thread id
  in the line (see `_route`). A Codex sub-agent (a helper) is its own thread; which chat reserves it, the notices
  that arrive before that and the row the chat shows are kept by helper_activity.HelperTracker, which the reader
  feeds. The host keeps the turn each helper runs now, so a stop ends those turns too.
- A fingerprint of everything that reaches Codex at its start is compared at each message (`ready_for_message`).
  When it differs, a restart is due. A due restart waits until no exchange runs; new messages wait in the queue.
- A stopped turn that does not end in time makes a restart due, and its chat keeps working (`wait_ended`) until its
  turn and the turns of its helpers complete, or the process is gone. A restart does not wait for such a turn, only
  for the other chats.
- A crash fails every running exchange and starts a new process. It comes from the end of the output, and from a
  request that gets no answer; a load of a chat is the one request that spares the other chats (below). After
  `CRASH_LIMIT` crashes in `CRASH_WINDOW` seconds the host starts none for `CRASH_PAUSE` seconds.
- A load of a chat that gets no answer writes one log line first: how long ago the last line came and where the two
  reader threads stand (`_log_silent_load`). Then a short read-only request decides whether the process still
  answers; when it answers nothing either, the load gives up alone, and only its own message, while another chat
  works on a process that still lives, for a crash would end the exchange of every other chat on the connection too.
  A load on a process that has gone, a load with no other chat, and any request that is not a load and gets no
  answer, are crashes.
- A process that fails before it is ready counts as one crash, and no new one starts by itself: the first message
  after `START_PAUSE` seconds tries again.
- Before a turn, the host compares the chat's session file with what it recorded at the end of the last exchange.
  When another process (remote control) wrote to it, the host pauses and wakes the chat, so Codex reads it again.

The host never decides what Codex may do. The permission mode, the sandbox and the approval questions belong to the
turn and to approvals.AppServerSession, as on the start path.

The limits, the records and the two groups of the host's methods (the chats and the reader) stand in
codex_host_parts.py, and CodexHost inherits them; every name a caller imports from this module stays here.
"""

from __future__ import annotations

import collections
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from auto_review import AUTO_REVIEW_RATIONALE_LIMIT  # noqa: F401  (the tests read it here)
# codex_host_parts holds the limits, the records and the two groups of methods. This module keeps every name it had
# before the split, whether its own code uses it or a caller imports it from here.
from codex_host_parts import (AllChatsBusy, CRASH_LIMIT, CRASH_PAUSE, CRASH_WINDOW, ENDED_POLL, HostChats,  # noqa: F401
                              HostError, HostReader, INTERRUPT_TIMEOUT, LIVE_CHATS_MAX, REPLY_TIMEOUT, READY_TIMEOUT,
                              START_PAUSE, STDERR_LINES, THREAD_JOIN_TIMEOUT, UNLOAD_ARGS, Chat, UNSUPPORTED, _Taken,
                              _thread_of, changed_rows, file_signature, fingerprint, spawned_threads, standing)
from helper_activity import STOP_REQUEST, HelperTracker


class ThreadLoadTimeout(HostError):
    """A load of a chat got no answer while the host still answers a small check, or while another chat keeps working
    on a process that lives. Not a crash: that one load gives up, and its caller retries it or fails that one message.
    """


class CodexHost(HostChats, HostReader):
    """One long-lived app-server process and the chats that live in it.

    Arguments are what the worker supplies; the host imports nothing from server.py:

    - spawn(args, env) starts the process and returns it, with text stdin, stdout and stderr.
    - reap(process) stops it and waits for it (server.terminate_and_reap_process).
    - args() and env() give the process arguments and environment (build_app_server_args, codex_env).
    - fingerprint_rows() gives the raw rows of the fingerprint: the environment, the arguments, the sign-in, the
      versions, the rule files. A row whose value is None means "signed out" only for the row named "sign_in".
    - enabled() is the owner's switch. Off: the host starts nothing, and every call says so.
    - session_file(thread_id) gives the path of the thread's session file, or None.
    - redact(text) hides credentials in text that goes to a log.
    - log(line) writes one line to the worker log. The host never logs a fingerprint value.
    - lock is the worker's reentrant lock, the one that AppServerSession uses.
    - helpers is the runtime tracker of the helpers (helper_activity.HelperTracker). One tracker serves every host
      of a worker and the exchanges that run on a process of their own, so the page reads the same rows.

    The chats of a process (HostChats) and its reader (HostReader) stand in codex_host_parts.py; what stays here is
    the process itself, the exchanges that run in it, the reply of a host request and the stop of the helpers.

    A caller of wake, pause, select, attach, detach, cancel, wait_ended, ready_for_message, stop or close must not
    hold that lock: these methods wait for replies that the reader thread delivers, and the reader needs the lock to do it.
    """

    def __init__(
        self, *, spawn: Callable[[list[str], dict[str, str]], Any], reap: Callable[[Any], Any],
        args: Callable[[], list[str]], env: Callable[[], dict[str, str]],
        fingerprint_rows: Callable[[], dict[str, Any]], enabled: Callable[[], bool],
        session_file: Callable[[str], Path | None], redact: Callable[[str], str], log: Callable[[str], None],
        lock: Any, live_max: int = LIVE_CHATS_MAX, clock: Callable[[], float] = time.monotonic,
        reply_timeout: float = REPLY_TIMEOUT, ready_timeout: float = READY_TIMEOUT,
        helpers: HelperTracker | None = None,
    ) -> None:
        self.spawn = spawn
        self.reap = reap
        self.args = args
        self.env = env
        self.fingerprint_rows = fingerprint_rows
        self.enabled = enabled
        self.session_file = session_file
        self.redact = redact
        self.log = log
        self.lock = lock
        self.live_max = live_max
        self.clock = clock
        self.reply_timeout = reply_timeout
        self.ready_timeout = ready_timeout
        self.process: Any = None
        self.writer: Any = None
        self.restart_due = False
        self.selected = ""
        self.chats: dict[str, Chat] = {}
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self._stderr_count = 0  # Lines read from the error output so far, so an exchange copies only its own.
        self._fingerprint: dict[str, str] = {}
        self._threads: dict[str, str] = {}  # thread id -> chat id, for each chat's thread and its sub-agents
        self.helpers = helpers if helpers is not None else HelperTracker(
            clock=self.clock, redact=self.redact, lock=self.lock)
        self._replies: dict[str, dict[str, Any]] = {}
        self._waiting: dict[str, threading.Event] = {}
        self._reply_count = 0
        self._chat_activity = 0
        self._next_id = 0
        self._generation = 0  # Counts processes, so a reader of an old process cannot touch a new one.
        self._ready = False  # The current process has answered initialize; before that, its end is a failed start.
        self._crashes: list[float] = []
        self._paused_until = 0.0
        # The status of each tool program by (thread id or None, name), from the notices since the last wake began.
        self._tool_status: dict[tuple[str | None, str], str] = {}
        self._closed_threads: set[str] = set()
        self._readers: list[threading.Thread] = []  # The two reader threads of the current process.
        self._last_output = time.monotonic()  # When the reader last took a line, or when the process started.
        self._restart_thread: threading.Thread | None = None
        self._closed = False  # Set by close(): no process starts again.
        self.stop_due = ""  # The reason of a stop that waits for the running exchanges (switch off, sign-out).
        self._notice = threading.Condition(self.lock)
        self._wake_lock = threading.Lock()  # One wake or pause at a time, so ready notices belong to it.

    # The process ---------------------------------------------------------------------------------------------

    def running(self) -> bool:
        """Return True while a process is up."""
        with self.lock:
            return self.process is not None

    def ready_for_message(self) -> bool:
        """Compare the fingerprint, restart when due and possible, and say whether a new exchange may start here.

        False means: use the start path of today, or (when a restart is due) keep the message in the queue. The
        caller tells the two apart with `restart_due`. A restart, the owner switch off and a sign-out never cut a
        running exchange off: the process goes away only when no chat works, and the check and the stop are one
        step under the lock, so an exchange cannot start between them.
        """
        if self._closed:
            return False
        if not self.enabled():
            return self._stop_when_idle("the owner switch is off")
        rows = self.fingerprint_rows()
        if rows.get("sign_in") is None:
            return self._stop_when_idle("signed out")
        taken = None
        with self.lock:
            self.stop_due = ""
            if self.clock() < self._paused_until:
                return False
            new = fingerprint(rows)
            if self.process is not None and new != self._fingerprint:
                names = changed_rows(self._fingerprint, new)
                self.log(f"Codex host: restart due, changed: {', '.join(names)}.")
                self.restart_due = True
            if self.process is not None and not self.restart_due:
                return True
            if self.process is not None:
                if self._anyone_working():
                    return False
                taken = self._take_process()
        if taken is not None:
            self._finish_stop(taken, "restart")
        return self._start(new, count_failure=True)

    def _stop_when_idle(self, reason: str) -> bool:
        """Stop the process now when no chat works, else when the last exchange ends (detach). Return False."""
        with self.lock:
            if self.process is None:
                self.stop_due = ""
                return False
            if self._anyone_working():
                self.stop_due = reason
                return False
            self.stop_due = ""
            taken = self._take_process()
        self._finish_stop(taken, reason)
        return False

    def _anyone_working(self) -> bool:
        """True while any chat has a running exchange. Lock held.

        A stopped turn that did not end in time does not count: a restart is what ends it.
        """
        return any(chat.working and not chat.overdue for chat in self.chats.values())

    def _start(self, new_fingerprint: dict[str, str], *, count_failure: bool = False) -> bool:
        """Start a process and initialize it. On failure, stop that process again and return False.

        With count_failure, a failed initialize counts toward CRASH_LIMIT and is followed by a pause (_crash). The
        shared line of Remote Control leaves it off: it joins again by its own rules.
        """
        with self.lock:
            if self._closed:
                return False
            if self.process is not None:
                return True
            try:
                process = self.spawn([*self.args(), *UNLOAD_ARGS], self.env())
            except OSError as exc:
                self.log(self.redact(f"Codex host: the process did not start: {exc}"))
                return False
            self._generation += 1
            generation = self._generation
            self.process = process
            self._ready = False
            self.writer = process.stdin
            self._fingerprint = new_fingerprint
            self.restart_due = False
            self._last_output = time.monotonic()
            self._readers = [
                threading.Thread(target=self._read, args=(process.stdout, generation), daemon=True,
                                 name="codex-host-reader"),
                threading.Thread(target=self._read_errors, args=(process.stderr,), daemon=True,
                                 name="codex-host-stderr"),
            ]
            for reader in self._readers:
                reader.start()
        try:
            self._call("initialize", {"clientInfo": {
                "name": "home_assistant_worker", "title": "Home Assistant", "version": "1"}})
            with self.lock:
                self._write({"method": "initialized"})
                self._ready = True
        except (HostError, OSError, ValueError) as exc:
            # Only this start's process, and only once: the reader may have seen its end first and counted it.
            reason = self.redact(f"initialize failed: {exc}")
            if count_failure:
                self._crash(generation, reason)
            else:
                self.stop(reason, generation=generation)
            return False
        self.log("Codex host: the process started.")
        self._wake_selected()
        return True

    def stop(self, reason: str, generation: int | None = None) -> None:
        """Stop the process at once. Every chat is paused, and a running exchange is failed.

        The routine stops (restart, switch off, sign-out) go through ready_for_message, which waits for work. This
        is for a failed start and for close(). With a generation, it stops only the process of that generation.
        """
        with self.lock:
            if self.process is None or generation not in (None, self._generation):
                return
            taken = self._take_process()
        self._finish_stop(taken, reason)

    def close(self) -> None:
        """Stop for good, as the worker shuts down: no process starts after this."""
        with self.lock:
            self._closed = True
            restart = self._restart_thread
        if restart is not None and restart is not threading.current_thread():
            restart.join(THREAD_JOIN_TIMEOUT)
        self.stop("the worker stops")

    def _take_process(self) -> _Taken:
        """Take the process away from the host: every chat is paused, every waiter wakes. Lock held."""
        turns = [chat.turn_done for chat in self.chats.values() if chat.working]
        taken = _Taken(self.process, self._forget_all(), self._readers, turns)
        self.process = None
        self.writer = None
        self._readers = []
        return taken

    def _finish_stop(self, taken: _Taken, reason: str | None,
                     failure: str = "The Codex process stopped before the exchange finished.") -> None:
        """Fail the taken sessions, reap the process and wait a short time for its readers; log unless reason is None.

        The lock is not held. A reader that calls this (the end of the output) does not wait for itself.
        """
        try:
            for session in taken.sessions:
                session.fail(failure)
        finally:
            try:
                self.reap(taken.process)
            finally:
                for done in taken.turns:
                    done.set()
                with self.lock:  # A cancel that waits for the turns of one chat can look at them now.
                    self._notice.notify_all()
        for reader in taken.readers:
            if reader is not threading.current_thread():
                reader.join(THREAD_JOIN_TIMEOUT)
        if reason is not None:
            self.log(f"Codex host: the process stopped ({reason}).")

    def _forget_all(self) -> list[Any]:
        """Mark every chat paused and wake every waiter; return the sessions to fail. Lock held.

        The session of an overdue turn is left out: its exchange was stopped already and has its own outcome.
        """
        sessions = [chat.session for chat in self.chats.values() if chat.session is not None and not chat.overdue]
        for chat in self.chats.values():
            chat.turn_lost = chat.working
            chat.live = False
            chat.session = None
            chat.turn_running = False
            chat.overdue = False
            chat.child_threads.clear()
            chat.child_turns.clear()
            chat.stopping = False
        # This host's connection is gone, so its helpers end here and its unmatched notices are dropped.
        # Any chat that runs on another connection keeps its rows, threads and notices intact.
        self.helpers.teardown(None, connection=self)
        self._threads = {chat.thread_id: chat.chat_id for chat in self.chats.values() if chat.thread_id}
        for event in self._waiting.values():
            event.set()
        self._notice.notify_all()
        return sessions

    def _crash(self, generation: int, reason: str) -> None:
        """Fail each running exchange, reap the process, and start a new one unless crashes repeat.

        A process that was not ready yet is a failed start: it counts once, and the next start waits START_PAUSE.
        """
        with self.lock:
            if generation != self._generation or self.process is None:
                return
            failed_start = not self._ready
            taken = self._take_process()
            now = self.clock()
            self._crashes = [moment for moment in self._crashes if now - moment < CRASH_WINDOW] + [now]
            too_many = len(self._crashes) >= CRASH_LIMIT
            if too_many:
                self._paused_until = now + CRASH_PAUSE
                self._crashes = []
            elif failed_start:
                self._paused_until = now + START_PAUSE
            if failed_start:
                self.restart_due = False  # No process is left to restart, so no message waits for that.
        self._finish_stop(taken, None, failure="Codex stopped before the exchange finished.")
        if too_many:
            self.log(f"Codex host: {CRASH_LIMIT} crashes in {int(CRASH_WINDOW // 60)} minutes ({reason}); no live "
                     f"process for {int(CRASH_PAUSE // 60)} minutes. Each message starts its own Codex process.")
            return
        if failed_start:
            self.log(f"Codex host: the process did not get ready ({reason}); the next start waits "
                     f"{int(START_PAUSE)} seconds. Until then each message starts its own Codex process.")
            return
        self.log(f"Codex host: the process crashed ({reason}); starting a new one.")
        with self.lock:
            if self._closed:
                return
            self._restart_thread = threading.Thread(target=self.ready_for_message, daemon=True,
                                                    name="codex-host-restart")
            self._restart_thread.start()

    # Requests of the host ------------------------------------------------------------------------------------

    def _write(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC line. Lock held."""
        if self.writer is None:
            raise OSError("no Codex process")
        self.writer.write(json.dumps(message) + "\n")
        self.writer.flush()

    def _write_interrupt(self, thread_id: str, turn_id: str, request_id: str = "") -> bool:
        """Write one turn/interrupt for one turn; False when the write failed, which means the process is gone. Lock held."""
        try:
            self._write({"id": request_id or f"host-stop-{thread_id}", "method": "turn/interrupt",
                         "params": {"threadId": thread_id, "turnId": turn_id}})
        except (OSError, ValueError):
            return False
        return True

    def _interrupt_thread(self, thread_id: str, turn_id: str) -> None:
        """Ask Codex to stop one running turn; when the write fails, the process is gone and the turn with it. Lock held."""
        self._write_interrupt(thread_id, turn_id)

    def interrupt_turn(self, thread_id: str, turn_id: str, request_id: str) -> bool:
        """Ask Codex to stop the one running turn a caller named, and say whether the request went out. Lock held.

        This is the one turn the caller named, on this host's connection: the whole-chat stop keeps its own path. A
        False means the write did not reach the process, so no interrupt was sent for it. The caller's request_id
        starts with STOP_REQUEST, so the reply goes to the helper tracker (_reply_owner), with or without a session.
        """
        with self.lock:
            return self._write_interrupt(thread_id, turn_id, request_id)

    @property
    def generation(self) -> int:
        """The number of the process the host writes to now, or -1 when it writes to none."""
        with self.lock:
            return self._generation if self.process is not None else -1

    def drop_line(self, generation: int, reason: str) -> bool:
        """Give up the connection of this number when no chat works on it; False when one does, and it stays.

        This is for a shared connection that holds back the reply to the load of a chat (ThreadLoadTimeout), whether
        it answers a small request or answers nothing while another chat works on it: the load can then be tried on a
        new connection, as after a connection that answers nothing, or on this one while a chat is using it. The end
        of a connection fails every exchange that runs on it, so a connection with a running exchange is kept. A
        connection that is gone already, or has another number by now, counts as given up.

        Keep the connection during a wake or pause, too. The idle check and the removal hold the same host lock.
        If the removal wins, the arriving exchange finds its chat paused before sending a turn and can reload it.
        The caller makes that new connection; nothing joins by itself here.
        """
        with self.lock:
            if generation != self._generation or self.process is None:
                return True
            if self._wake_lock.locked() or self._anyone_working():
                return False
            taken = self._take_process()
        self.log(f"Codex host: giving up the connection ({reason}).")
        self._finish_stop(taken, None)
        return True

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Check for other replies before treating a slow thread load as a crash.

        A thread/resume leaves out the turns: nothing here reads them, and those of a long chat can take many
        megabytes, so the answer came too late.
        """
        if method == "thread/resume":
            params = {**params, "excludeTurns": True}
        with self.lock:
            generation = self._generation
            replies = self._reply_count
        reply = self._request(method, params, generation, self.reply_timeout)
        if reply is None:
            load = method in ("thread/start", "thread/resume")
            if load:
                self._log_silent_load(method, generation)
            if load and (self._responding(generation, replies) or self._another_chat_works(generation)):
                raise ThreadLoadTimeout(f"{method}: no reply")
            self._crash(generation, f"no reply to {method}")
            raise HostError(f"{method}: no reply")
        if reply.get("error"):
            raise HostError(f"{method}: {self.redact(str(reply['error'].get('message') or 'failed'))}")
        return reply.get("result") or {}

    def _line_facts(self) -> tuple[float, list[tuple[str, Any]]]:
        """The time since the process's last line, and its two reader threads with a name for each. Lock held."""
        readers = [*self._readers, None, None]
        return time.monotonic() - self._last_output, [("output reader", readers[0]), ("error reader", readers[1])]

    def _log_silent_load(self, method: str, generation: int) -> None:
        """Write one log line about the connection when a load got no answer, before the probe and the crash.

        It says how long ago the last frame came, whether each of the two reader threads is alive, and the function
        in which each stands: a reader that waits for a lock and a host that sends nothing look the same from the
        caller. The line holds the method and these facts only: no content of a request and no id of a chat.
        """
        with self.lock:
            if generation != self._generation or self.process is None:
                return
            quiet, readers = self._line_facts()
        threads = "; ".join(f"the {name} is {standing(thread)}" for name, thread in readers)
        self.log(f"Codex host: no answer to {method} in {self.reply_timeout:.0f} seconds; the last frame came "
                 f"{quiet:.0f} seconds ago; {threads}.")

    def _responding(self, generation: int, replies: int) -> bool:
        """Any reply counts, including a refusal of the read-only probe. A process that is gone answers nothing."""
        with self.lock:
            answered = self._reply_count != replies
        if not answered:
            try:
                self._request("thread/loaded/list", {"limit": 1}, generation, min(3.0, self.reply_timeout))
            except HostError:
                return False
        with self.lock:  # The reply to the probe is in the count too.
            return self._reply_count != replies and self._generation == generation and self.process is not None

    def _another_chat_works(self, generation: int) -> bool:
        """Whether another chat's exchange runs on a process that still lives, so a load with no answer ends that
        load alone and not the exchanges of the other chats.

        A crash fails every running exchange of the connection, which is right for a connection that is gone: those
        exchanges end with it. A load that hangs on a living process is not: the other chats keep their turns and
        this one message gives up, so its caller retries the load or fails that one message. A process that cannot
        say whether it lives is not spared, for the host cannot then tell a hung daemon from a gone one.
        """
        with self.lock:  # The state of the host; the process is asked outside the lock.
            if generation != self._generation or self.process is None or not self._anyone_working():
                return False
            process = self.process
        poll = getattr(process, "poll", None)
        try:
            return poll is not None and poll() is None  # A process that has gone is a crash, whichever chat works.
        except OSError:
            return False

    def _request(self, method: str, params: dict[str, Any], generation: int,
                 timeout: float) -> dict[str, Any] | None:
        """Return the raw reply or None on timeout. Never send to a replacement process."""
        with self.lock:
            if self._generation != generation or self.process is None:
                raise HostError(f"{method}: no Codex process")
            self._next_id += 1
            request_id = f"host-{self._next_id}"
            event = self._waiting[request_id] = threading.Event()
            try:
                self._write({"id": request_id, "method": method, "params": params})
            except (OSError, ValueError) as exc:
                self._waiting.pop(request_id, None)
                raise HostError(f"{method}: {exc}") from None
        event.wait(timeout)
        with self.lock:
            self._waiting.pop(request_id, None)
            return self._replies.pop(request_id, None)

    # Exchanges -------------------------------------------------------------------------------------------------

    def attach(self, chat_id: str, session: Any) -> None:
        """Give a live chat's output to the session of its exchange, after the session file check.

        The session must be on the shared connection (AppServerSession with owns_connection=False). When another
        process wrote to the chat's session file since the last exchange, the chat is paused and woken first, so
        Codex reads the file again.
        """
        with self.lock:
            chat = self.chats.get(chat_id)
            if chat is None or not chat.live or self.process is None:
                raise HostError("the chat is not live")
            if chat.working:
                raise HostError("the chat already has a running exchange")
            foreign = chat.file_signature != file_signature(self.session_file(chat.thread_id))
            params, names = dict(chat.thread_params), list(chat.tool_names)
        if foreign:
            self.log("Codex host: the chat's session file changed outside this process; waking it again.")
            self.pause(chat_id)
            self.wake(chat_id, params, names)
        with self.lock:
            if not chat.live or self.process is None:
                raise HostError("the chat is not live")
            self._chat_activity += 1
            chat.session = session
            session.child_threads = chat.child_threads  # A helper of an earlier message can still ask.
            session.child_turns = chat.child_turns  # The turns of those helpers: a stop ends them too.
            self._apply_helper_notes(self.helpers.parent(
                chat.chat_id, chat.thread_id, connection=self, owner_of=self.chat_for_thread))
            chat.turn_done = threading.Event()  # A new one: a process that is still stopping sets the old one.
            chat.turn_lost = False
            chat.stopping = False
            chat.last_used = self.clock()

    def detach(self, chat_id: str) -> None:
        """End an exchange: the chat stays live. Record its session file.

        When a restart or a stop waits and this was the last running exchange, it runs now, on the caller's thread:
        a restart can take as long as a start (reply_timeout for initialize, then a wake of the selected chat).
        """
        with self.lock:
            chat = self.chats.get(chat_id)
            if chat is None:
                return
            chat.stopping = chat.stopping or getattr(chat.session, "stopped", False)
            chat.session = None
            chat.last_used = self.clock()
            if chat.live:
                chat.file_signature = file_signature(self.session_file(chat.thread_id))
            restart = (self.restart_due or bool(self.stop_due)) and not self._anyone_working()
        if restart:
            self.ready_for_message()

    def cancel(self, chat_id: str, timeout: float = INTERRUPT_TIMEOUT) -> bool:
        """Stop the running exchange of one chat and the turns of its helpers; the other chats go on.

        The session's close sends turn/interrupt for this chat's thread and for each turn of its helpers; a helper
        that starts after the stop gets its own from the host. When one of those turns does not end in time, a
        restart is due and the chat keeps working (False): the caller then calls wait_ended before it lets the chat go.

        The session stays with the chat until its turns have ended: when close came before the reply to turn/start,
        that reply must still reach the session, which then sends the interrupt.
        """
        with self.lock:
            chat = self.chats.get(chat_id)
            if chat is None:
                return True
            session = chat.session
            chat.stopping = True  # A helper turn that starts from now on ends at once.
        if session is not None:
            try:
                session.close()
            except OSError as exc:
                # Its records could not be saved; the interrupt was sent before that.
                self.log(self.redact(f"Codex host: a stopped exchange was not saved: {exc}"))
        with self.lock:
            if not getattr(session, "stopped", False):  # It had ended by itself, so its close interrupted no helper.
                for thread_id, turn_id in chat.child_turns.items():
                    self._interrupt_thread(thread_id, turn_id)
            if not self._turns_over(chat, session):
                self._notice.wait_for(lambda: self._turns_over(chat, session), timeout)
            if self._turns_over(chat, session):
                if chat.session is session:
                    chat.session = None
                return True
            if chat.turn_lost:
                return False  # Its process is being stopped already.
            chat.overdue = True
            self.restart_due = True
        self.log("Codex host: a canceled turn did not end; restart due.")
        return False

    def _turn_open(self, chat: Chat, session: Any) -> bool:
        """Whether a turn of this exchange can still run, by what is known without turn_done. Lock held."""
        return chat.turn_running or chat.turn_lost or bool(getattr(session, "turn_running", False))

    def _turns_over(self, chat: Chat, session: Any) -> bool:
        """Whether every turn of this exchange has ended: its own, and each of the turns of its helpers. Lock held."""
        return (chat.turn_done.is_set() or not self._turn_open(chat, session)) and not chat.child_turns

    def wait_ended(self, chat_id: str) -> None:
        """After cancel returned False: wait until the turns of this chat complete or its process is gone.

        The other chats of the process go on. When none of them works, the process is stopped here; the caller's
        detach then starts a new one.
        """
        while True:
            taken = None
            with self.lock:
                chat = self.chats.get(chat_id)
                if chat is None:
                    return
                if self._turns_over(chat, chat.session):
                    chat.session = None
                    chat.overdue = False
                    return
                if chat.overdue and self.process is not None and not self._anyone_working():
                    taken = self._take_process()
            if taken is not None:
                self._finish_stop(taken, "a stopped turn did not end")
            else:
                # The notice, not the chat's turn event: its own turn can be over while a turn of its helpers still
                # runs, and that event is already set then, so waiting on it would spin on the worker's lock.
                with self.lock:
                    self._notice.wait(ENDED_POLL)

    def stderr_mark(self) -> tuple[int, int]:
        """Remember existing overlap as well as chats that wake or attach after this mark."""
        with self.lock:
            active = sum(1 for chat in self.chats.values() if chat.working or chat.child_turns)
            shared = active > 1 or self._wake_lock.locked()
            return self._stderr_count, -1 if shared else self._chat_activity

    def stderr_since(self, mark: tuple[int, int]) -> list[str]:
        """Only an exchange that ran alone can claim the process's error output."""
        with self.lock:
            count, activity = mark
            new = self._stderr_count - count
            if new <= 0:
                return []
            if activity != self._chat_activity:
                return ["The shared process wrote errors while several chats ran."]
            return list(self.stderr_tail)[-new:]

    def request_restart(self, reason: str) -> None:
        """Mark a restart due, for example after a sign-in or an options save. It waits for running exchanges."""
        with self.lock:
            if self.process is None:
                return
            self.restart_due = True
        self.log(f"Codex host: restart due ({reason}).")

    # The reader: the reply of a host request ------------------------------------------------------------------

    def _reply_owner(self, request_id: Any) -> Any:
        """Take a reply for the host or for the stop of one helper, or return the session that sent the request (None:
        drop it). Lock held."""
        self._reply_count += 1
        if isinstance(request_id, str) and request_id in self._waiting:
            return _HostReply(self, request_id)
        if isinstance(request_id, str) and request_id.startswith(STOP_REQUEST):
            return _HelperStopReply(self, request_id)
        for chat in self.chats.values():
            if chat.session is not None and chat.session.owns_request(request_id):
                return chat.session
        return None

    # The stop of the helpers ---------------------------------------------------------------------------------

    # These two stay in this module. _helper_turn reads INTERRUPT_TIMEOUT from here when it starts the timer, and
    # a test replaces codex_host.INTERRUPT_TIMEOUT, so the code must run from the module the test patches.
    # _late_interrupt_expired is that timer's callback, so it stays next to it.
    def _helper_turn(self, chat: Chat, thread_id: str, method: Any, params: dict[str, Any]) -> None:
        """Track a helper turn in the session's shared map and interrupt it if the chat is stopping. Lock held."""
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = turn.get("id")
        if method == "thread/closed":
            chat.child_turns.pop(thread_id, None)
        elif method == "turn/completed":
            if not turn_id or chat.child_turns.get(thread_id) == turn_id:
                chat.child_turns.pop(thread_id, None)
        elif isinstance(turn_id, str) and turn_id:
            chat.child_turns[thread_id] = turn_id
            if chat.stopping or getattr(chat.session, "stopped", False):  # The Stop route closes the session first.
                self._interrupt_thread(thread_id, turn_id)
                timer = threading.Timer(INTERRUPT_TIMEOUT, self._late_interrupt_expired,
                                        args=(chat, thread_id, turn_id, self._generation))
                timer.daemon = True
                timer.start()

    def _late_interrupt_expired(self, chat: Chat, thread_id: str, turn_id: str, generation: int) -> None:
        """Use the normal restart path if a late helper ignores its interrupt."""
        with self.lock:
            if self._generation != generation or chat.child_turns.get(thread_id) != turn_id:
                return
            chat.overdue = self.restart_due = True
            taken = self._take_process() if not self._anyone_working() else None
        if taken is not None:
            self._finish_stop(taken, "a stopped helper turn did not end")


class _HostReply:
    """Stands in for a session when a reply answers a request of the host: it files the reply and wakes the call."""

    def __init__(self, host: CodexHost, request_id: str) -> None:
        self.host = host
        self.request_id = request_id

    def receive(self, message: dict[str, Any]) -> None:
        with self.host.lock:
            event = self.host._waiting.get(self.request_id)
            if event is not None:
                self.host._replies[self.request_id] = message
                event.set()

    def fail(self, _message: str) -> None:
        """A reply cannot fail; nothing to do."""


class _HelperStopReply(_HostReply):
    """Stands in for a session when a reply answers the interrupt of one helper: the tracker holds the stop that waits,
    so the reply finds it also when no session is attached to the chat any more."""

    def receive(self, message: dict[str, Any]) -> None:
        self.host.helpers.stop_answered(self.request_id, failed=bool(message.get("error")), connection=self.host)
