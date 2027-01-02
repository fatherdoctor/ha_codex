"""What the warm Codex host shares: its limits, its records and the two groups of methods CodexHost inherits.

codex_host.py keeps the host class, the process it starts, the exchanges that run in it, the reply of a host
request and the stop of the helpers. This file holds what both halves need, and the two groups of host methods that
belong together:

- HostChats: waking and pausing the chats, and the cap on how many of them are live at once.
- HostReader: the two reader threads of the process, and where each line of its output goes.

CodexHost inherits both groups, so every name a caller imports still comes from codex_host. This file imports
nothing of it, so either of the two modules may be imported first.
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The largest number of live chats. Each live chat holds its own tool programs in memory, so this is the one
# resource rule of the host. Every use of the value goes through CodexHost.live_max.
LIVE_CHATS_MAX = 3

# Added to the process arguments: a thread unloads as soon as the host unsubscribes from it.
UNLOAD_ARGS = ["--config", "thread_unload_delay_secs=0"]

REPLY_TIMEOUT = 30.0  # Time to wait for a host request before handling a timeout.
READY_TIMEOUT = 60.0  # A woken chat's tool programs must be ready in this time, or the wake fails.
INTERRUPT_TIMEOUT = 10.0  # A canceled turn must complete in this time, or a restart is due.
ENDED_POLL = 1.0  # How often wait_ended looks again at a turn that nothing has reported as ended.
THREAD_JOIN_TIMEOUT = 2.0 # How long a stop waits for the reader threads of the process it reaped.
CRASH_LIMIT = 3
CRASH_WINDOW = 600.0
CRASH_PAUSE = 3600.0
START_PAUSE = 30.0  # After a start that failed, the next one waits this long; messages use their own process meanwhile.
STDERR_LINES = 50

TRANSPORT_FAILURE_PREFIX = "Codex permission connection failed: "

UNSUPPORTED = {"code": -32601, "message": "Unsupported worker request"}


class HostError(RuntimeError):
    """The host could not do what was asked. The caller uses the start path of today instead."""


class ExchangeStartError(ValueError):
    """An exchange could not start for a reason the user can see."""


class AllChatsBusy(HostError):
    """Every live chat has a running exchange, so no chat can be paused to make room."""


def fingerprint(rows: dict[str, Any]) -> dict[str, str]:
    """Hash each row of the fingerprint on its own, so a change can be named without its value."""
    return {name: hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()
            for name, value in rows.items()}


def changed_rows(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """Return the names of the rows whose hash differs, or that only one side has, in sorted order."""
    return sorted(name for name in set(old) | set(new) if old.get(name) != new.get(name))


def spawned_threads(method: Any, item: Any, parents: tuple[str, ...]) -> list[str]:
    """Return the helper threads that a completed spawn item of one of the parent threads names.

    It is the only collab item whose ids Codex made. In the other collab tools (send_input, wait, resume_agent,
    close_agent and the rest) the model writes the receiver, so those ids may name the thread of another chat.
    """
    if (method != "item/completed" or not isinstance(item, dict) or item.get("type") != "collabAgentToolCall"
            or item.get("tool") != "spawnAgent" or item.get("senderThreadId") not in parents):
        return []
    receivers = item.get("receiverThreadIds")
    if not isinstance(receivers, list):
        return []
    return [child for child in receivers if isinstance(child, str) and child and child not in parents]


def file_signature(path: Path | None) -> tuple[int, int] | None:
    """Return the size and change time of a file, or None when there is no file."""
    if path is None:
        return None
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


def standing(thread: threading.Thread | None) -> str:
    """Say whether a thread is alive and, when it is, the function in which it stands now, as "module.function".

    The function is the innermost Python one: a thread that waits for a lock stands in the function that asked for
    it, and a thread that waits for the socket stands in the function that reads it. No argument and no value of the
    function is read, so no content of a chat can reach the answer.
    """
    if thread is None or not thread.is_alive():
        return "ended"
    frame = sys._current_frames().get(thread.ident)
    if frame is None:
        return "alive"
    return f"alive in {Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}"


def _thread_of(params: dict[str, Any]) -> Any:
    """The thread id a line names: params.threadId, or params.thread.id for a thread notice."""
    if "threadId" in params:
        return params["threadId"]
    thread = params.get("thread")
    return thread.get("id") if isinstance(thread, dict) else None


@dataclass
class Chat:
    """What the host knows about one chat."""

    chat_id: str
    thread_id: str = ""
    live: bool = False
    last_used: float = 0.0
    session: Any = None  # The AppServerSession of the running exchange, or None.
    thread_params: dict[str, Any] = field(default_factory=dict)
    tool_names: tuple[str, ...] = ()
    file_signature: tuple[int, int] | None = None
    turn_running: bool = False  # Set by turn/started, cleared by turn/completed, for this chat's own thread.
    # Set when the turn of the exchange completed, or its process was stopped and waited for. Each exchange has its own.
    turn_done: threading.Event = field(default_factory=threading.Event)
    turn_lost: bool = False  # The process was taken during the exchange; turn_done follows once it is gone.
    overdue: bool = False  # The turn was stopped and did not end in time; it may still write.
    # The helper threads that the chat's spawn items named. Each session of the chat uses this same set.
    child_threads: set[str] = field(default_factory=set)
    # The turn each helper thread runs now, by its thread id, from its turn/started; the session of the chat sends the
    # interrupt for these too, because a helper can outlive the message of the exchange.
    child_turns: dict[str, str] = field(default_factory=dict)
    # A stop was asked for this chat: a helper turn that starts from now on ends at once.
    stopping: bool = False

    @property
    def working(self) -> bool:
        """A chat works while an exchange is attached or its turn has not completed."""
        return self.session is not None or self.turn_running or self.overdue or (self.stopping and bool(self.child_turns))


@dataclass
class _Taken:
    """A process that a stop or a crash took from the host, with what must be ended outside the lock."""

    process: Any
    sessions: list[Any]
    readers: list[threading.Thread]
    turns: list[threading.Event]  # turn_done of each chat that worked, to set once the process is gone.


class HostChats:
    """The chats of the host: what one chat holds, and waking, pausing and the cap on the live chats.

    CodexHost inherits this; every method here works on the state its __init__ sets (the chats, the lock, the
    process, the notice and the wake lock).
    """

    # Chats ----------------------------------------------------------------------------------------------------

    def chat(self, chat_id: str) -> Chat:
        """Return the record of a chat, made on first use."""
        with self.lock:
            return self.chats.setdefault(chat_id, Chat(chat_id))

    def live_chats(self) -> list[str]:
        """Return the ids of the live chats."""
        with self.lock:
            return sorted(chat.chat_id for chat in self.chats.values() if chat.live)

    def chat_for_thread(self, thread_id: Any) -> str:
        """Return the chat a thread belongs to (its own thread or a sub-agent's), or an empty string."""
        with self.lock:
            return self._threads.get(thread_id, "") if isinstance(thread_id, str) else ""

    def select(self, chat_id: str, thread_params: dict[str, Any], tool_names: list[str]) -> bool:
        """A person opened a chat: remember the selection and wake the chat.

        When every live chat works, the chat stays paused and wakes at its next message, which waits in the queue
        (False). A failed wake is also False; the message then takes the start path.
        """
        with self.lock:
            self.selected = chat_id
        try:
            self.wake(chat_id, thread_params, tool_names)
        except HostError:
            return False
        return True

    def _wake_selected(self) -> None:
        """After a start or restart, wake the selected chat at once, when the host knows its thread."""
        with self.lock:
            chat = self.chats.get(self.selected)
            if chat is None or not chat.thread_id or not chat.tool_names:
                return
            params, names = dict(chat.thread_params), list(chat.tool_names)
        try:
            self.wake(chat.chat_id, params, names)
        except HostError as exc:
            self.log(self.redact(f"Codex host: the selected chat did not wake: {exc}"))

    def wake(self, chat_id: str, thread_params: dict[str, Any], tool_names: list[str]) -> str:
        """Make a chat live and return its thread id. Raise AllChatsBusy or HostError when that cannot be done.

        thread_params are those of thread/start, or of thread/resume when the chat has a thread. tool_names are the
        tool programs that must be ready before the chat is live. A wake holds the wake lock for up to
        reply_timeout (plus a short probe on timeout) plus ready_timeout (the tool programs), and longer when it first pauses
        another chat, so a page request that calls it (select) can wait that long.

        When the thread loaded but its tool programs failed or were not ready in time, the thread is paused again
        before the error is raised, so that every thread that holds tool programs is a live chat inside the cap.
        """
        with self._wake_lock:
            with self.lock:
                if self.process is None:
                    raise HostError("no Codex process")
                generation = self._generation
                chat = self.chats.setdefault(chat_id, Chat(chat_id))
                chat.last_used = self.clock()
                if chat.live:
                    return chat.thread_id
                victim = self._victim_for(chat_id)
            if victim:
                self._pause_locked_out(victim, idle_only=True)
            with self.lock:
                self._chat_activity += 1
                self._tool_status = {}
                params = dict(thread_params)
                if chat.thread_id:
                    params["threadId"] = chat.thread_id
                method = "thread/resume" if params.get("threadId") else "thread/start"
            result = self._call(method, params)
            thread_id = (result.get("thread") or {}).get("id")
            if not isinstance(thread_id, str) or not thread_id or (params.get("threadId") not in (None, thread_id)):
                # Codex may now hold a thread that no chat owns; a fresh process frees it.
                with self.lock:
                    if self.process is not None:
                        self.restart_due = True
                self.log("Codex host: Codex gave another thread than the one asked for; restart due.")
                raise HostError(f"{method}: Codex gave another thread")
            with self.lock:
                chat.thread_id = thread_id
                chat.thread_params = {key: value for key, value in params.items() if key != "threadId"}
                chat.tool_names = tuple(tool_names)
                self._threads[thread_id] = chat_id
                self._closed_threads.discard(thread_id)

                def settled() -> bool:
                    failed, waiting = self._tool_report(tool_names, thread_id)
                    return self._generation != generation or self.process is None or bool(failed) or not waiting

                self._notice.wait_for(settled, self.ready_timeout)
                if self._generation != generation or self.process is None:
                    raise HostError("the Codex process stopped while the chat woke")
                failed, waiting = self._tool_report(tool_names, thread_id)
                if not failed and not waiting:
                    chat.live = True
                    chat.file_signature = file_signature(self.session_file(thread_id))
                    self._apply_helper_notes(self.helpers.parent(
                        chat_id, thread_id, connection=self, owner_of=self.chat_for_thread))
                    return thread_id
            self._unload_after_failed_wake(chat_id, thread_id)
            if failed:
                raise HostError("tool programs failed: " + ", ".join(failed))
            raise HostError("tool programs not ready in time: " + ", ".join(waiting))

    def _tool_report(self, names: list[str], thread_id: str) -> tuple[list[str], list[str]]:
        """Return the named tool programs that failed and those not ready yet, for one thread. Lock held.

        A notice counts when it names this thread or names no thread. A notice of any other thread (a sub-agent
        that the host does not know yet, or another chat) is not about this wake.
        """
        failed, waiting = [], []
        for name in names:
            status = self._tool_status.get((thread_id, name), self._tool_status.get((None, name)))
            if status == "ready":
                continue
            if status in (None, "starting"):
                waiting.append(name)
            else:
                failed.append(name)
        return sorted(failed), sorted(waiting)

    def _unload_after_failed_wake(self, chat_id: str, thread_id: str) -> None:
        """Unload a thread that loaded but did not become a live chat; when that fails, a restart is due."""
        try:
            closed = self._unload(thread_id)
        except HostError:
            closed = False
        with self.lock:
            self._forget_sub_agents(chat_id, thread_id)
            if not closed and self.process is not None:
                self.restart_due = True
                self.log("Codex host: a chat that did not wake did not unload; restart due.")

    def _can_idle_unload(self, chat: Chat) -> bool:
        """Whether a live chat is idle enough to unload: no exchange runs and no known helper is live.

        Kept separate from chat.working (parent-turn admission), so an ordinary follow-up can attach while a
        helper runs, and separate from _anyone_working() (stop/restart policy). Lock held.
        """
        return not chat.working and not self.helpers.live(chat.chat_id)

    def _victim_for(self, chat_id: str) -> str:
        """Return the chat to pause so that one more can be live, or "" when there is room. Lock held.

        The idle live chat used longest ago goes first, the selected chat last, a working chat or one with a live
        helper never.
        """
        live = [chat for chat in self.chats.values() if chat.live and chat.chat_id != chat_id]
        if len(live) < self.live_max:
            return ""
        idle = [chat for chat in live if self._can_idle_unload(chat)]
        if not idle:
            raise AllChatsBusy("every live chat is working")
        idle.sort(key=lambda chat: (chat.chat_id == self.selected, chat.last_used))
        return idle[0].chat_id

    def follow(self, chat_id: str, thread_id: str | None) -> None:
        """Let go of a thread the host holds for a chat when it is not the chat's conversation (thread_id).

        That happens after a wake that loaded a thread and then failed, or a cancel while a new chat loaded: the
        message then ran without the live process, so the chat went on in another thread. The host's thread is
        unloaded when it is live, and forgotten, so the next wake resumes the chat's own thread. Raise HostError
        when that thread is working or does not unload.
        """
        with self._wake_lock:
            with self.lock:
                chat = self.chats.get(chat_id)
                if chat is None or not chat.thread_id or chat.thread_id == thread_id:
                    return
                old = chat.thread_id
            self.log("Codex host: a chat went on in another thread; letting go of the one loaded here.")
            self._pause_locked_out(chat_id)
            with self.lock:
                self._threads.pop(old, None)
                chat.thread_id = ""
                chat.thread_params = {}
                chat.tool_names = ()
                chat.file_signature = None

    def pause(self, chat_id: str, *, idle_only: bool = False) -> None:
        """Unload a live chat that does not work. Its history stays in its session file.

        With idle_only=True, a chat with a live helper is also kept loaded (eviction and Remote Control release).
        """
        with self._wake_lock:
            self._pause_locked_out(chat_id, idle_only=idle_only)

    def _pause_locked_out(self, chat_id: str, *, idle_only: bool = False) -> None:
        """Pause a chat; the caller holds the wake lock, not the worker lock.

        The chat stops being live in the same step as the check that it does not work, before the unload lets go
        of the lock. So an exchange that arrives during the unload finds the chat paused (attach refuses it) and
        takes the queue or the start path; it never runs on a thread that Codex unloads.
        """
        with self.lock:
            chat = self.chats.get(chat_id)
            if chat is None or not chat.live:
                return
            if chat.working:
                raise HostError("a working chat is never paused")
            if idle_only and self.helpers.live(chat_id):
                raise HostError("a chat with a live helper is not unloaded as idle")
            thread_id = chat.thread_id
            generation = self._generation
            chat.live = False
        try:
            closed = self._unload(thread_id)
        except HostError:
            with self.lock:
                # Codex did not take the unload: the thread is still loaded, so the chat is live again.
                if self._generation == generation and self.process is not None:
                    chat.live = True
            raise
        with self.lock:
            self._forget_sub_agents(chat_id, thread_id)
            if not closed:
                # The thread may still hold memory; a fresh process frees it.
                self.restart_due = True
                self.log("Codex host: a paused chat did not unload; restart due.")

    def _unload(self, thread_id: str) -> bool:
        """Send thread/unsubscribe and wait for thread/closed. True when the thread closed or the process is gone."""
        self._call("thread/unsubscribe", {"threadId": thread_id})
        with self.lock:
            return self._notice.wait_for(lambda: thread_id in self._closed_threads or self.process is None,
                                         self.reply_timeout)

    def _forget_sub_agents(self, chat_id: str, thread_id: str) -> None:
        """Drop the sub-agent threads of a chat that is no longer loaded, and settle its helpers. Lock held."""
        self.helpers.forget(chat_id, connection=self)
        for sub, owner in list(self._threads.items()):
            if owner == chat_id and sub != thread_id:
                del self._threads[sub]
        self.chats[chat_id].child_threads.clear()
        self.chats[chat_id].child_turns.clear()


class HostReader:
    """The two reader threads of the process and where each line of its output goes.

    CodexHost inherits this. What a reader reaches on the host and stays in codex_host: the reply of a host
    request (`_reply_owner`), the host's own requests (`_call`) and the crash that the end of the output makes.
    """

    # The reader ------------------------------------------------------------------------------------------------

    def _read(self, handle: Any, generation: int) -> None:
        """Read the process output for its whole life. The end of the output is a crash."""
        try:
            for line in iter(handle.readline, ""):
                # For the log line of a load that gets no answer. Not the host's clock: a caller may count its calls.
                self._last_output = time.monotonic()
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._route(message, generation)
        except (OSError, ValueError):
            pass
        self._crash(generation, "the output ended")

    def _read_errors(self, handle: Any) -> None:
        """Keep the last lines of the process's error output, redacted, for the log of a failed exchange."""
        try:
            for line in iter(handle.readline, ""):
                with self.lock:
                    self.stderr_tail.append(self.redact(line.rstrip("\n")))
                    self._stderr_count += 1
        except (OSError, ValueError):
            pass

    def _route(self, message: dict[str, Any], generation: int) -> None:
        """Give one line to one place: the host, the session of the chat it names, an error reply, or nowhere."""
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
            else:
                self._note(method, params)
                chat = self.chats.get(self.chat_for_thread(_thread_of(params)))
                session = chat.session if chat else None
                if session is None:
                    if request_id is not None:
                        # Nobody is at that chat to answer a question from Codex.
                        self._write({"id": request_id, "error": UNSUPPORTED})
                    return
        try:
            session.receive(message)
        except ExchangeStartError as exc:
            session.fail(str(exc))
        except Exception as exc:  # any error of one session ends that exchange, never the reader.
            session.fail(f"{TRANSPORT_FAILURE_PREFIX}{exc}")

    def _apply_helper_notes(self, notes: Any) -> None:
        """Apply validated helper registrations and the net turn state per helper to this host. Lock held."""
        for chat_id, child in notes.registered:
            chat = self.chats.get(chat_id)
            if chat is not None:
                self._threads[child] = chat_id
                chat.child_threads.add(child)
        final_turns: dict[tuple[str, str], tuple[str, str]] = {}
        for chat_id, helper_thread, turn_method, turn_id in notes.turns:
            final_turns[(chat_id, helper_thread)] = (turn_method, turn_id)
        for (chat_id, helper_thread), (turn_method, turn_id) in final_turns.items():
            chat = self.chats.get(chat_id)
            if chat is not None:
                self._helper_turn(chat, helper_thread, turn_method, {"turn": {"id": turn_id}})

    def _note(self, method: Any, params: dict[str, Any]) -> None:
        """Record what the host itself follows: tool status, closed threads, chat turns and helpers. Lock held.

        The helper bookkeeping belongs to helper_activity.HelperTracker, which is fed first: it validates each
        spawn, replays early notices in arrival order and reports reserved threads and helper turns. This host
        then puts reserved ids into its own routing map and applies its stop policy to each helper turn.
        """
        thread_id = _thread_of(params)
        notes = self.helpers.note(method, params, connection=self, owner_of=self.chat_for_thread)
        if method == "mcpServer/startupStatus/updated":
            name = params.get("name")
            if isinstance(name, str):
                # Kept by thread, so a wake reads only its own thread's notices (see _tool_report).
                key = thread_id if isinstance(thread_id, str) else None
                self._tool_status[(key, name)] = str(params.get("status") or "")
        elif method == "thread/closed" and isinstance(thread_id, str):
            self._closed_threads.add(thread_id)
            owner = self.chats.get(self.chat_for_thread(thread_id))
            if owner is not None:  # A thread that closed runs no turn, so a stop waits for none of its turns.
                owner.child_turns.pop(thread_id, None)
        elif method in ("turn/started", "turn/completed"):
            chat = self.chats.get(self.chat_for_thread(thread_id))
            if chat is not None and chat.thread_id == thread_id:
                chat.turn_running = method == "turn/started"
                if method == "turn/completed":
                    chat.overdue = chat.overdue and bool(chat.child_turns)  # A helper's turn can still need the restart.
                    chat.turn_done.set()
        self._apply_helper_notes(notes)
        self._notice.notify_all()
