"""The runtime tracker of the helpers (the Codex sub-agents) that a chat started.

One tracker serves both connections of a worker exchange. The shared host connection (codex_host) feeds it from its
reader, and the process of one exchange feeds it from its session (approvals.AppServerSession on a connection it
owns). It keeps three things and nothing else:

- Ownership: which chat reserved each helper thread. Only a completed spawnAgent item of a thread this chat holds
  reserves one. The first valid owner keeps the id; a parent id, an id another chat holds, and an id some other
  collab tool wrote are refused. A helper of a helper stays under the chat that started the family, and under the
  message that started it.
- Replay: the notices of a helper that arrived before its spawn reserved the thread (a turn start, a completion, a
  close, a spawn of its own) are kept in arrival order and replayed when the thread is reserved. What a connection
  that is gone left behind is dropped.
- Rows: one row per helper of one message, with the child id, a redacted label, its status, how long it ran and
  whether its turn can be addressed. A row carries no transcript, no usage, no model and no effort.

The tracker writes no record of the host or of a session: `note` returns what one notice changed, and the caller
puts it in its own records. `snapshot` is the projection the API sends, and the elapsed time is worked out on the
worker, from the start of the child and frozen at the end that was seen.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from codex_host_parts import _thread_of, spawned_threads

RUNNING = "Running"
DONE = "Done"
STOPPED = "Stopped"
FAILED = "Failed"
ENDED = "Ended"

# The status of the turn Codex reported, and the word the row of that helper carries.
TURN_STATUS = {"completed": DONE, "interrupted": STOPPED, "failed": FAILED}
# The item fields that can hold the prompt a spawn gave its helper, read in this order.
PROMPT_FIELDS = ("prompt", "message", "input", "text")
LABEL_LIMIT = 200  # A label is one line of the prompt, and never longer than this.
SHORT_ID = 8  # The child id alone, when the spawn carried no prompt to take a line from.
PENDING_THREADS_LIMIT = 256  # Unregistered children buffered per connection; the oldest goes first past this.
TURNS_KEPT = 256  # Parent turn associations without rows; the oldest goes first past this.


@dataclass
class HelperNotes:
    """What one notice changed: the threads a spawn reserved, and the turns of the helpers it names."""

    registered: list[tuple[str, str]] = field(default_factory=list)  # (chat id, child thread id), in item order.
    turns: list[tuple[str, str, str, str]] = field(default_factory=list)  # (chat id, thread id, method, turn id).


@dataclass
class HelperRow:
    """One helper of one message: what the chat shows, and nothing else."""

    chat_id: str
    child_id: str
    turn_id: str  # The worker turn that started it: the message this helper works for.
    label: str
    status: str = RUNNING
    started: float = 0.0
    ended: float | None = None
    turn: str = ""  # The turn this child runs now, taken from its own notice.
    parent_turn: str = ""  # The app-server turn of the message that started it.
    revision: int = 0
    connection: Any = None  # The connection that owns this helper while live.
    seen_turns: set[str] = field(default_factory=set)  # Child turn ids already observed on this row.


class HelperTracker:
    """The helpers a chat started: who owns each thread, the notices that arrived too early, and the rows."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, redact: Callable[[str], str] | None = None,
                 owner_of: Callable[[str], str] | None = None, label_limit: int = LABEL_LIMIT,
                 lock: Any = None) -> None:
        self.lock = lock if lock is not None else threading.RLock()
        self.clock = clock
        self.redact = redact if redact is not None else (lambda text: text)
        # Who holds a thread already, from the reader that feeds this tracker (the host's map of its threads), or
        # None when only this tracker's own records say. A thread another chat holds is never reserved again.
        self.owner_of = owner_of
        self.label_limit = label_limit
        self.threads: dict[str, str] = {}  # Helper thread id -> chat id, held by its first valid owner.
        self.thread_conn: dict[str, Any] = {}  # Helper thread id -> connection that registered it.
        self.parents: dict[str, str] = {}  # Chat id -> the thread that chat runs, the parent of its helpers.
        self.parent_conn: dict[str, Any] = {}  # Chat id -> connection that last named its parent thread.
        self.open: dict[str, dict[str, str]] = {}  # Chat id -> the exchange that is running now.
        self.turn_of: dict[tuple[str, str], str] = {}  # (chat id, app-server turn id) -> worker turn id.
        self.rows: list[HelperRow] = []
        self.pending: dict[Any, dict[str, list[dict[str, Any]]]] = {}
        self.pending_spawns: dict[Any, dict[tuple[str, str], dict[str, Any]]] = {}
        self._pending_seq = 0
        self.run_revision = 0
        self.revisions: dict[str, int] = {}

    @staticmethod
    def _same_connection(held: Any, incoming: Any) -> bool:
        """Whether an incoming notice belongs to the same connection that holds a thread or row."""
        return held is None or incoming is None or held == incoming

    # The exchange ------------------------------------------------------------------------------------------

    def begin(self, chat_id: str, turn_id: str, thread_id: str = "", *, connection: Any = None,
              owner_of: Callable[[str], str] | None = None) -> HelperNotes:
        """Record the exchange that starts: which worker turn owns the chat's parent thread now.

        The app-server turn of that message is not known yet; the notice or reply that starts it fills the
        association in, and a spawn binds its row to that message by the parent turn context it carries.
        """
        with self.lock:
            self.open[chat_id] = {"turn_id": turn_id, "thread_id": thread_id}
            return self.parent(chat_id, thread_id, connection=connection, owner_of=owner_of)

    def parent(self, chat_id: str, thread_id: str, *, connection: Any = None,
               owner_of: Callable[[str], str] | None = None) -> HelperNotes:
        """Remember which thread a chat runs, and replay what was kept for it; its helpers are reserved under it."""
        notes = HelperNotes()
        with self.lock:
            if not isinstance(thread_id, str) or not thread_id:
                return notes
            for chat, thread in list(self.parents.items()):
                if chat != chat_id and thread == thread_id:
                    del self.parents[chat]
                    self.parent_conn.pop(chat, None)
            self.parents[chat_id] = thread_id
            if connection is not None:
                self.parent_conn[chat_id] = connection
            self._replay(notes, thread_id, connection=connection, owner_of=owner_of)
            return notes

    def parent_turn(self, chat_id: str, turn_id: str, worker_turn: str = "") -> None:
        """Record the app-server parent turn id for the chat's current exchange."""
        with self.lock:
            if not isinstance(turn_id, str) or not turn_id:
                return
            if (chat_id, turn_id) in self.turn_of:
                return
            resolved = worker_turn or str((self.open.get(chat_id) or {}).get("turn_id") or "")
            if resolved:
                self._remember_turn(chat_id, turn_id, resolved)

    def origin_for_row(self, chat_id: str, parent_turn: str = "", sender: str = "") -> str:
        """The worker turn a helper of this chat works for: the message whose parent turn this is. Lock held."""
        if sender and sender in self.threads:
            sender_row = self._row(chat_id, sender)
            if sender_row is not None and sender_row.turn_id:
                return sender_row.turn_id
        if parent_turn and (chat_id, parent_turn) in self.turn_of:
            return self.turn_of[(chat_id, parent_turn)]
        exchange = self.open.get(chat_id) or {}
        return str(exchange.get("turn_id") or "")

    # One notice ------------------------------------------------------------------------------------------------

    def note(self, method: Any, params: Any, *, connection: Any = None,
             owner_of: Callable[[str], str] | None = None) -> HelperNotes:
        """Follow one notice of the app server and return what it changed. Anything else changes nothing."""
        notes = HelperNotes()
        if not isinstance(params, dict):
            return notes
        thread_id = _thread_of(params)
        with self.lock:
            now = self.clock()
            if method in ("turn/started", "turn/completed") and isinstance(thread_id, str):
                self._turn(notes, thread_id, method, params, connection, at=now, owner_of=owner_of)
            elif method == "thread/closed" and isinstance(thread_id, str):
                self._closed(notes, thread_id, connection, at=now, owner_of=owner_of)
            elif method in ("item/started", "item/completed"):
                self._item(notes, method, params, connection, at=now, owner_of=owner_of)
            return notes

    def _turn(self, notes: HelperNotes, thread_id: str, method: str, params: dict[str, Any],
              connection: Any = None, *, at: float, owner_of: Callable[[str], str] | None = None) -> None:
        """A turn of a thread: the run of a helper when it is reserved, the parent's association otherwise."""
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = turn.get("id") if isinstance(turn.get("id"), str) else ""
        status = turn.get("status") if isinstance(turn.get("status"), str) else ""
        if thread_id in self.threads:
            if self._same_connection(self.thread_conn.get(thread_id), connection):
                self._child_turn(notes, thread_id, method, turn_id, status, at=at)
            return
        parent_chat = self._parent_of(thread_id)
        external_chat = "" if parent_chat else self._external_owner(thread_id, owner_of)
        if parent_chat or external_chat:
            chat_id = parent_chat or external_chat
            is_parent = bool(parent_chat) or self.parents.get(chat_id) in (None, "", thread_id)
            # The chat's own thread: this app-server turn belongs to the message that is running now.
            if (is_parent and method == "turn/started" and turn_id
                    and self._same_connection(self.parent_conn.get(chat_id), connection)):
                self.parent_turn(chat_id, turn_id)
            return
        if turn_id:
            self._keep(thread_id, {"method": method, "turn_id": turn_id, "status": status,
                                   "connection": connection, "at": at})

    def _closed(self, notes: HelperNotes, thread_id: str, connection: Any = None, *, at: float,
                owner_of: Callable[[str], str] | None = None) -> None:
        """The close of a thread: a helper that closed without a result ends as Ended, and nothing else changes."""
        if thread_id not in self.threads:
            if not (self._parent_of(thread_id) or self._external_owner(thread_id, owner_of)):
                self._keep(thread_id, {"method": "thread/closed", "turn_id": "", "status": "",
                                       "connection": connection, "at": at})
            return
        if not self._same_connection(self.thread_conn.get(thread_id), connection):
            return
        chat_id = self.threads[thread_id]
        row = self._row(chat_id, thread_id)
        if row is not None and row.status == RUNNING:
            row.status = ENDED
            row.ended = at
            row.turn = ""
            row.revision = self._next_run_revision()
            self._touch(chat_id)
            notes.turns.append((chat_id, thread_id, "thread/closed", ""))

    def _item(self, notes: HelperNotes, method: str, params: dict[str, Any], connection: Any = None, *, at: float,
              owner_of: Callable[[str], str] | None = None) -> None:
        """A collab item: a completed spawn reserves its receivers, and any other item changes nothing."""
        item = params.get("item")
        if not isinstance(item, dict):
            return
        thread_id = _thread_of(params)
        if not isinstance(thread_id, str) or not thread_id:
            return
        children = spawned_threads(method, item, (thread_id,))
        if not children:
            return
        sender = thread_id
        parent_turn = str(params.get("turnId") or "")
        labelled = [(child, self._label(item, child)) for child in children]
        chat_id = self._owner(sender, owner_of)
        if chat_id == "":
            # The spawn names a thread this tracker does not own yet: keep each receiver's redacted label, turn and
            # arrival time until the sender is reserved, so a nested spawn stays under the message that started it.
            for child, label in labelled:
                self._keep_spawn(sender, child, label, parent_turn, connection, at=at)
            return
        expected_conn = self.thread_conn.get(sender) if sender in self.threads else self.parent_conn.get(chat_id)
        if not self._same_connection(expected_conn, connection):
            return
        self._reserve(notes, chat_id, sender, labelled, parent_turn, connection=connection, at=at, owner_of=owner_of)

    def _reserve(self, notes: HelperNotes, chat_id: str, sender: str, children: list[tuple[str, str]],
                 parent_turn: str, *, connection: Any = None, at: float,
                 owner_of: Callable[[str], str] | None = None) -> None:
        """Reserve each id the spawn names for its first valid owner, make its row, then replay what came early."""
        reserved: list[tuple[str, str]] = []
        seen: set[str] = set()
        for child, label in children:
            if child in seen or self._owner(child, owner_of):
                continue  # Already owned as a parent thread or an already-reserved helper of any chat.
            seen.add(child)
            reserved.append((child, label))
            self.threads[child] = chat_id
            if connection is not None:
                self.thread_conn[child] = connection
            notes.registered.append((chat_id, child))
        self._rows_for(chat_id, sender, reserved, parent_turn, connection=connection, at=at)
        for child, _label in reserved:
            self._replay(notes, child, connection=connection, owner_of=owner_of)

    def _replay(self, notes: HelperNotes, thread_id: str, *, connection: Any = None,
                owner_of: Callable[[str], str] | None = None) -> None:
        """Replay the notices that arrived before this thread was reserved, in arrival order, for this connection."""
        to_replay = []
        connections = (tuple(dict.fromkeys((*self.pending, *self.pending_spawns)))
                       if connection is None else (connection,))
        for source in connections:
            kept = self.pending.get(source)
            if kept is not None:
                to_replay.extend(kept.pop(thread_id, ()))
                if not kept:
                    del self.pending[source]
            spawns = self.pending_spawns.get(source)
            if spawns is not None:
                for key in [key for key in spawns if key[0] == thread_id]:
                    to_replay.append(spawns.pop(key))
                if not spawns:
                    del self.pending_spawns[source]
        to_replay.sort(key=lambda entry: (entry.get("seq", 0), entry["at"]))
        is_helper = thread_id in self.threads
        parent_chat = "" if is_helper else self._parent_of(thread_id)
        for entry in to_replay:
            kind = entry["method"]
            at = float(entry["at"]) if "at" in entry else self.clock()
            entry_conn = entry.get("connection")
            if kind in ("turn/started", "turn/completed"):
                if is_helper:
                    self._child_turn(notes, thread_id, kind, str(entry.get("turn_id") or ""),
                                     str(entry.get("status") or ""), at=at)
                elif parent_chat and kind == "turn/started":
                    self.parent_turn(parent_chat, str(entry.get("turn_id") or ""))
            elif kind == "thread/closed":
                if is_helper:
                    self._closed(notes, thread_id, entry_conn, at=at, owner_of=owner_of)
            elif kind == "spawn":
                # A kept spawn carries the thread and turn it was issued under, so the row it makes keeps that message.
                chat_id = self._owner(thread_id, owner_of)
                if chat_id:
                    expected_conn = (self.thread_conn.get(thread_id) if thread_id in self.threads
                                     else self.parent_conn.get(chat_id))
                    if self._same_connection(expected_conn, entry_conn):
                        self._reserve(notes, chat_id, thread_id, [(entry["child"], entry["label"])],
                                      str(entry.get("parent_turn") or ""), connection=entry_conn, at=at,
                                      owner_of=owner_of)

    def _keep(self, thread_id: str, entry: dict[str, Any]) -> None:
        """Keep the latest unregistered run for one child: a new start replaces prior notices, then at most one
        completion and one close stay in arrival order; oldest unregistered child goes first past the limit."""
        pending = self.pending.setdefault(entry["connection"], {})
        if thread_id not in pending and len(pending) >= PENDING_THREADS_LIMIT:
            del pending[next(iter(pending))]
        kept = pending.setdefault(thread_id, [])
        method = entry["method"]
        if method == "turn/started":
            if any(notice["method"] in ("turn/started", "turn/completed") and notice["turn_id"] == entry["turn_id"]
                   for notice in kept):
                return
            kept.clear()
        elif method == "turn/completed":
            if any(notice["method"] == method or
                   (notice["method"] == "turn/started" and notice["turn_id"] != entry["turn_id"])
                   for notice in kept):
                return
        elif method == "thread/closed":
            if any(notice["method"] == method for notice in kept):
                return
        self._pending_seq += 1
        entry["seq"] = self._pending_seq
        kept.append(entry)

    def _keep_spawn(self, sender: str, child: str, label: str, parent_turn: str, connection: Any, *,
                    at: float) -> None:
        """Keep the first early nested spawn of one unregistered child per sender, bounded per connection."""
        spawns = self.pending_spawns.setdefault(connection, {})
        key = (sender, child)
        if key in spawns:
            return
        if len(spawns) >= PENDING_THREADS_LIMIT:
            del spawns[next(iter(spawns))]
        self._pending_seq += 1
        spawns[key] = {"method": "spawn", "child": child, "label": label, "parent_turn": parent_turn,
                       "connection": connection, "at": at, "seq": self._pending_seq}

    def _rows_for(self, chat_id: str, sender: str, reserved: list[tuple[str, str]],
                  parent_turn: str, *, connection: Any = None, at: float) -> None:
        """Make the row of each helper this spawn named, under the message that started it."""
        for child, label in reserved:
            origin = self.origin_for_row(chat_id, parent_turn, sender=sender)
            existing = self._row(chat_id, child)
            if existing is not None and existing.turn_id == origin:
                existing.label, existing.turn = label, ""
                existing.started, existing.ended, existing.status = at, None, RUNNING
                existing.parent_turn, existing.connection = parent_turn, connection
                existing.seen_turns.clear()
                existing.revision = self._next_run_revision()
                self._touch(chat_id)
                continue
            self.rows.append(HelperRow(chat_id=chat_id, child_id=child, label=label,
                                       turn_id=origin, parent_turn=parent_turn, started=at, connection=connection,
                                       revision=self._next_run_revision()))
            self._touch(chat_id)

    def _child_turn(self, notes: HelperNotes, thread_id: str, method: str, turn_id: str, status: str,
                    *, at: float) -> None:
        """One turn of a reserved helper: a start refreshes the run, a completion settles it."""
        row = self._row(self.threads.get(thread_id, ""), thread_id)
        if row is None:
            return
        chat_id = row.chat_id
        if method == "turn/started":
            if not turn_id or turn_id in row.seen_turns:
                return  # The same or an earlier superseded run.
            row.turn, row.started, row.ended, row.status = turn_id, at, None, RUNNING
            row.seen_turns.add(turn_id)
            row.revision = self._next_run_revision()
            self._touch(chat_id)
            notes.turns.append((chat_id, thread_id, method, turn_id))
        else:
            # A completion without a start still settles the row; one of a superseded turn is stale.
            if not turn_id or (row.turn and row.turn != turn_id) or row.status != RUNNING:
                return
            row.turn, row.status, row.ended = turn_id, TURN_STATUS.get(status, DONE), at
            row.seen_turns.add(turn_id)
            row.revision = self._next_run_revision()
            self._touch(chat_id)
            notes.turns.append((chat_id, thread_id, method, turn_id))

    def _row(self, chat_id: str, child_id: str) -> HelperRow | None:
        """The latest row of one helper of one chat, or None. Lock held."""
        for row in reversed(self.rows):
            if row.chat_id == chat_id and row.child_id == child_id:
                return row
        return None

    def _label(self, item: dict[str, Any], child_id: str) -> str:
        """The first line of the spawn prompt, redacted, or the short child id when the spawn carried none."""
        for name in PROMPT_FIELDS:
            value = item.get(name)
            if isinstance(value, str) and value.strip():
                first = self.redact(value.strip().splitlines()[0]).strip()
                if first:
                    return first[: self.label_limit]
        return child_id[:SHORT_ID]

    def _remember_turn(self, chat_id: str, turn_id: str, worker_turn: str) -> None:
        """Keep the app-server turn of a message, so a later notice can bind a row to it. Lock held."""
        if not turn_id or not worker_turn:
            return
        key = (chat_id, turn_id)
        if key in self.turn_of:
            return
        self.turn_of[key] = worker_turn
        origins = {(row.chat_id, row.turn_id) for row in self.rows}
        unbound = [key for key, origin in self.turn_of.items() if (key[0], origin) not in origins]
        for old in unbound[:-TURNS_KEPT]:
            del self.turn_of[old]

    def _next_run_revision(self) -> int:
        """Issue a revision that cannot match an earlier run. Lock held."""
        self.run_revision += 1
        return self.run_revision

    def _touch(self, chat_id: str) -> None:
        """Advance the revision of a chat, so a change that changed no step still reaches the page. Lock held."""
        self.revisions[chat_id] = self.revisions.get(chat_id, 0) + 1

    def _parent_of(self, thread_id: str) -> str:
        """The chat whose parent thread this is, or "". Lock held."""
        return next((chat for chat, thread in self.parents.items() if thread == thread_id), "")

    def _external_owner(self, thread_id: str, owner_of: Callable[[str], str] | None = None) -> str:
        """The chat an external thread map names for this thread, or "". Lock held."""
        if owner_of is not None:
            held = owner_of(thread_id)
            if held:
                return held
        if self.owner_of is not None:
            held = self.owner_of(thread_id)
            if held:
                return held
        return ""

    def _owner(self, thread_id: str, owner_of: Callable[[str], str] | None = None) -> str:
        """The chat a thread belongs to: the external holder, else the chat that runs it, else its reserver. Lock held."""
        return self._external_owner(thread_id, owner_of) or self._parent_of(thread_id) or self.threads.get(thread_id, "")

    def owner(self, thread_id: str) -> str:
        """The chat a thread belongs to: the holder the reader named, else the chat that runs it, else its reserver."""
        with self.lock:
            return self._owner(thread_id)

    def _drop_threads(self, chat_id: str | None, connection: Any) -> set[str]:
        """Remove helper threads matching chat_id and connection; return the dropped ids. Lock held."""
        dropped: set[str] = set()
        for thread, chat in list(self.threads.items()):
            if chat_id is not None and chat != chat_id:
                continue
            if connection is not None and self.thread_conn.get(thread) != connection:
                continue
            del self.threads[thread]
            self.thread_conn.pop(thread, None)
            dropped.add(thread)
        return dropped

    def _drop_pending_for(self, thread_ids: set[str], connection: Any) -> None:
        """Drop buffered notices for the named threads (for connection, or all if connection is None). Lock held."""
        connections = tuple(self.pending) if connection is None else (connection,)
        for source in connections:
            kept = self.pending.get(source)
            if kept is not None:
                for thread_id in thread_ids:
                    kept.pop(thread_id, None)
                if not kept:
                    del self.pending[source]
        spawn_conns = tuple(self.pending_spawns) if connection is None else (connection,)
        for source in spawn_conns:
            spawns = self.pending_spawns.get(source)
            if spawns is not None:
                for key in [key for key in spawns if key[0] in thread_ids or key[1] in thread_ids]:
                    del spawns[key]
                if not spawns:
                    del self.pending_spawns[source]

    def discard_pending(self, connection: Any) -> None:
        """Discard unmatched notices buffered from a connection that ended."""
        with self.lock:
            self.pending.pop(connection, None)
            self.pending_spawns.pop(connection, None)

    # What the API sends ----------------------------------------------------------------------------------

    def elapsed(self, row: HelperRow, now: float | None = None) -> int:
        """How long this helper has run in milliseconds: from its start to the end seen, or to now."""
        end = self.clock() if now is None else now
        return max(0, int(round(((row.ended if row.ended is not None else end) - row.started) * 1000)))

    def live(self, chat_id: str) -> bool:
        """Whether a helper of this chat is still running, so its thread must stay loaded and addressable."""
        with self.lock:
            return any(row.chat_id == chat_id and row.status == RUNNING for row in self.rows)

    def snapshot(self, chat_id: str) -> dict[str, Any]:
        """Return the helper snapshot of one chat: its revision and its rows, keyed by originating worker turn id."""
        with self.lock:
            now = self.clock()
            turns: dict[str, list[dict[str, Any]]] = {}
            for row in self.rows:
                if row.chat_id != chat_id:
                    continue
                turns.setdefault(str(row.turn_id), []).append({
                    "child_id": row.child_id,
                    "label": row.label,
                    "status": row.status,
                    "elapsed_ms": self.elapsed(row, now=now),
                    "addressable": row.status == RUNNING and bool(row.turn),
                    "revision": row.revision,
                })
            return {"revision": self.revisions.get(chat_id, 0), "turns": turns}

    # The end of a connection or of a chat --------------------------------------------------------------------

    def settle(self, chat_id: str | None = None, status: str = ENDED, *, connection: Any = None) -> None:
        """End the rows that still run, as a connection that is gone ends them, and clear live turn handles."""
        with self.lock:
            now = self.clock()
            touched = set()
            for row in self.rows:
                if chat_id is not None and row.chat_id != chat_id:
                    continue
                if connection is not None and row.connection != connection:
                    continue
                if row.status != RUNNING:
                    continue
                row.status, row.ended, row.turn, row.revision = status, now, "", self._next_run_revision()
                touched.add(row.chat_id)
            for chat_id_done in sorted(touched):
                self._touch(chat_id_done)

    def forget(self, chat_id: str, *, connection: Any = None) -> None:
        """Let go of one chat: settle the helpers that still run, then drop its threads and kept notices."""
        with self.lock:
            self.settle(chat_id, connection=connection)
            dropped = self._drop_threads(chat_id, connection)
            parent = self.parents.get(chat_id)
            if parent and (connection is None or self.parent_conn.get(chat_id) == connection):
                dropped.add(parent)
                self.parents.pop(chat_id, None)
                self.parent_conn.pop(chat_id, None)
            # An unload of one connection keeps the exchange: attach can unload and wake a chat before its turn.
            if connection is None:
                self.open.pop(chat_id, None)
            self._drop_pending_for(dropped, connection)

    def teardown(self, chat_id: str | None = None, *, connection: Any = None) -> None:
        """End a connection: settle what still runs, then drop its thread handles and unmatched notices."""
        with self.lock:
            self.settle(chat_id, connection=connection)
            dropped = self._drop_threads(chat_id, connection)
            if chat_id is None and connection is None:
                self.pending.clear()
                self.pending_spawns.clear()
                self.open.clear()
                self.parents.clear()
                self.parent_conn.clear()
                return
            if chat_id is not None:
                parent = self.parents.get(chat_id)
                if parent and (connection is None or self.parent_conn.get(chat_id) == connection):
                    dropped.add(parent)
                    self.parents.pop(chat_id, None)
                    self.parent_conn.pop(chat_id, None)
                    self.open.pop(chat_id, None)
                elif connection is None:
                    self.open.pop(chat_id, None)
                self._drop_pending_for(dropped, connection)
            else:
                for chat in list(self.parents):
                    if self.parent_conn.get(chat) == connection:
                        self.parents.pop(chat, None)
                        self.parent_conn.pop(chat, None)
                        self.open.pop(chat, None)
            if connection is not None:
                self.pending.pop(connection, None)
                self.pending_spawns.pop(connection, None)

    def clear(self, chat_id: str) -> None:
        """Drop the rows and revision of a chat that is deleted; nothing of it is shown any more."""
        with self.lock:
            self.rows[:] = [row for row in self.rows if row.chat_id != chat_id]
            self.revisions.pop(chat_id, None)
            for key in [key for key in self.turn_of if key[0] == chat_id]:
                del self.turn_of[key]
            self.forget(chat_id)
