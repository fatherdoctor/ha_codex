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
PENDING_LIMIT = 20  # The notices kept for a thread that no spawn has reserved yet.
TURNS_KEPT = 256  # The app-server turns the tracker remembers; the oldest goes first past this.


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
    revision: int = 1


class HelperTracker:
    """The helpers a chat started: who owns each thread, the notices that arrived too early, and the rows."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, redact: Callable[[str], str] | None = None,
                 owner_of: Callable[[str], str] | None = None, label_limit: int = LABEL_LIMIT) -> None:
        self.lock = threading.RLock()
        self.clock = clock
        self.redact = redact if redact is not None else (lambda text: text)
        # Who holds a thread already, from the reader that feeds this tracker (the host's map of its threads), or
        # None when only this tracker's own records say. A thread another chat holds is never reserved again.
        self.owner_of = owner_of
        self.label_limit = label_limit
        self.threads: dict[str, str] = {}  # Helper thread id -> chat id, held by its first valid owner.
        self.parents: dict[str, str] = {}  # Chat id -> the thread that chat runs, the parent of its helpers.
        self.open: dict[str, dict[str, str]] = {}  # Chat id -> the exchange that is running now.
        self.turn_of: dict[str, str] = {}  # App-server turn id -> worker turn id.
        self.rows: list[HelperRow] = []
        self.pending: dict[str, list[dict[str, Any]]] = {}
        self.revisions: dict[str, int] = {}

    # The exchange ------------------------------------------------------------------------------------------

    def begin(self, chat_id: str, turn_id: str, thread_id: str = "") -> None:
        """Record the exchange that starts: which worker turn owns the chat's parent thread now.

        The app-server turn of that message is not known yet; the notice or reply that starts it fills the
        association in, and a spawn binds its row to that message by the parent turn context it carries.
        """
        with self.lock:
            self.open[chat_id] = {"turn_id": turn_id, "thread_id": thread_id}
            self.parent(chat_id, thread_id)

    def parent(self, chat_id: str, thread_id: str) -> None:
        """Remember which thread a chat runs, and replay what was kept for it; its helpers are reserved under it."""
        with self.lock:
            if not isinstance(thread_id, str) or not thread_id:
                return
            for chat, thread in list(self.parents.items()):
                if chat != chat_id and thread == thread_id:
                    del self.parents[chat]
            self.parents[chat_id] = thread_id
            self._replay(HelperNotes(), thread_id)  # A spawn of this thread that arrived before it was named.

    def parent_turn(self, chat_id: str, turn_id: str) -> None:
        """Record the app-server parent turn id for the chat's current exchange."""
        with self.lock:
            if not isinstance(turn_id, str) or not turn_id:
                return
            worker_turn = self.origin_for_row(chat_id)
            if worker_turn:
                self._remember_turn(turn_id, worker_turn)

    def origin_for_row(self, chat_id: str, parent_turn: str = "", sender: str = "") -> str:
        """The worker turn a helper of this chat works for: the message whose parent turn this is. Lock held."""
        if parent_turn and parent_turn in self.turn_of:
            return self.turn_of[parent_turn]
        if sender and sender in self.threads:
            sender_row = self._row(chat_id, sender)
            if sender_row is not None and sender_row.turn_id:
                return sender_row.turn_id
        exchange = self.open.get(chat_id) or {}
        return str(exchange.get("turn_id") or "")

    # One notice ------------------------------------------------------------------------------------------------

    def note(self, method: Any, params: Any, *, connection: Any = None) -> HelperNotes:
        """Follow one notice of the app server and return what it changed. Anything else changes nothing."""
        notes = HelperNotes()
        if not isinstance(params, dict):
            return notes
        thread_id = _thread_of(params)
        with self.lock:
            if method in ("turn/started", "turn/completed") and isinstance(thread_id, str):
                self._turn(notes, thread_id, method, params, connection)
            elif method == "thread/closed" and isinstance(thread_id, str):
                self._closed(notes, thread_id, connection)
            elif method in ("item/started", "item/completed"):
                self._item(notes, method, params, connection)
            return notes

    def _turn(self, notes: HelperNotes, thread_id: str, method: str, params: dict[str, Any],
              connection: Any = None) -> None:
        """A turn of a thread: the run of a helper when it is reserved, the parent's association otherwise."""
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = turn.get("id") if isinstance(turn.get("id"), str) else ""
        status = turn.get("status") if isinstance(turn.get("status"), str) else ""
        if thread_id in self.threads:
            self._child_turn(notes, thread_id, method, turn_id, status)
            return
        chat_id = self._parent_of(thread_id)
        if chat_id:
            # The chat's own thread: this app-server turn belongs to the message that is running now.
            if method == "turn/started" and turn_id:
                self.parent_turn(chat_id, turn_id)
            return
        self._keep(thread_id, {"method": method, "turn_id": turn_id, "status": status, "connection": connection})

    def _closed(self, notes: HelperNotes, thread_id: str, connection: Any = None) -> None:
        """The close of a thread: a helper that closed without a result ends as Ended, and nothing else changes."""
        if thread_id not in self.threads:
            if not self._parent_of(thread_id):
                self._keep(thread_id, {"method": "thread/closed", "turn_id": "", "status": "",
                                       "connection": connection})
            return
        chat_id = self.threads[thread_id]
        row = self._row(chat_id, thread_id)
        if row is not None and row.status == RUNNING:
            row.status = ENDED
            row.ended = self.clock()
            row.turn = ""
            row.revision += 1
            self._touch(chat_id)

    def _item(self, notes: HelperNotes, method: str, params: dict[str, Any], connection: Any = None) -> None:
        """A collab item: a completed spawn reserves its receivers, and any other item changes nothing."""
        item = params.get("item")
        if not isinstance(item, dict):
            return
        sender = item.get("senderThreadId")
        if not isinstance(sender, str) or not sender:
            return
        if not spawned_threads(method, item, (sender,)):
            return
        chat_id = self.owner(sender)
        if chat_id == "":
            # The spawn names a thread this tracker does not own yet: keep it, with the turn it carried, until that
            # thread is reserved, so a nested spawn stays under the message that started it.
            self._keep(sender, {"method": method, "item": item, "turn_id": "", "status": "",
                                "parent_turn": str(params.get("turnId") or ""), "connection": connection})
            return
        self._reserve(notes, chat_id, sender, method, item, str(params.get("turnId") or ""))

    def _reserve(self, notes: HelperNotes, chat_id: str, sender: str, method: str, item: dict[str, Any],
                 parent_turn: str) -> None:
        """Reserve each id the item names for its first valid owner, make its row, then replay what came early."""
        reserved: list[str] = []
        for child in spawned_threads(method, item, (sender,)):
            held = self.owner(child)
            if child in reserved or self._parent_of(child) or (held and held != chat_id):
                continue  # The id names a parent thread, or a thread another chat holds already.
            reserved.append(child)
            self.threads[child] = chat_id
            notes.registered.append((chat_id, child))
        self._rows_for(chat_id, sender, reserved, item, parent_turn)
        for child in reserved:
            self._replay(notes, child)

    def _replay(self, notes: HelperNotes, thread_id: str) -> None:
        """Replay the notices that arrived before this thread was reserved, in arrival order."""
        for entry in self.pending.pop(thread_id, list()):
            kind = entry["method"]
            if kind in ("turn/started", "turn/completed"):
                self._child_turn(notes, thread_id, kind, str(entry.get("turn_id") or ""), str(entry.get("status") or ""))
            elif kind == "thread/closed":
                self._closed(notes, thread_id, entry.get("connection"))
            else:
                # A kept spawn carries the turn it was issued under, so the row it makes keeps that message.
                self._item(notes, kind, {"item": entry["item"], "turnId": entry.get("parent_turn", "")},
                           entry.get("connection"))

    def _keep(self, thread_id: str, entry: dict[str, Any]) -> None:
        """Keep a notice of a thread no spawn has reserved yet, in arrival order; a full list keeps no more."""
        kept = self.pending.get(thread_id)
        if kept is not None and len(kept) >= PENDING_LIMIT:
            return
        self.pending.setdefault(thread_id, list()).append(entry)

    def _rows_for(self, chat_id: str, sender: str, reserved: list[str], item: dict[str, Any],
                  parent_turn: str) -> None:
        """Make the row of each helper this spawn named, under the message that started it."""
        for child in reserved:
            origin = self.origin_for_row(chat_id, parent_turn, sender=sender)
            existing = self._row(chat_id, child)
            if existing is not None:
                # A later spawn of the same child refreshes the row and its timer.
                existing.label, existing.turn = self._label(item, child), ""
                existing.started, existing.ended, existing.status = self.clock(), None, RUNNING
                existing.turn_id, existing.parent_turn = origin, parent_turn
                existing.revision += 1
                self._touch(chat_id)
                continue
            self.rows.append(HelperRow(chat_id=chat_id, child_id=child, label=self._label(item, child),
                                       turn_id=origin, parent_turn=parent_turn, started=self.clock()))
            self._touch(chat_id)

    def _child_turn(self, notes: HelperNotes, thread_id: str, method: str, turn_id: str, status: str) -> None:
        """One turn of a reserved helper: a start refreshes the run, a completion settles it."""
        row = self._row(self.threads.get(thread_id, ""), thread_id)
        if row is None:
            return
        chat_id = row.chat_id
        if method == "turn/started":
            if not turn_id or (row.turn, row.status) == (turn_id, RUNNING):
                return  # The same run that is already shown.
            row.turn, row.started, row.ended, row.status = turn_id, self.clock(), None, RUNNING
            self._remember_turn(turn_id, row.turn_id)
            row.revision += 1
            self._touch(chat_id)
            notes.turns.append((chat_id, thread_id, method, turn_id))
        else:
            # A completion without a start still settles the row; one of a superseded turn is stale.
            if not turn_id or (row.turn and row.turn != turn_id) or row.status != RUNNING:
                return
            row.turn, row.status, row.ended = turn_id, TURN_STATUS.get(status, DONE), self.clock()
            row.revision += 1
            self._touch(chat_id)
            notes.turns.append((chat_id, thread_id, method, turn_id))

    def _row(self, chat_id: str, child_id: str) -> HelperRow | None:
        """The row of one helper of one chat, or None. Lock held."""
        return next((row for row in self.rows if row.chat_id == chat_id and row.child_id == child_id), None)

    def _label(self, item: dict[str, Any], child_id: str) -> str:
        """The first line of the spawn prompt, redacted, or the short child id when the spawn carried none."""
        for name in PROMPT_FIELDS:
            value = item.get(name)
            if isinstance(value, str) and value.strip():
                first = self.redact(value.strip().splitlines()[0]).strip()
                if first:
                    return first[: self.label_limit]
        return child_id[:SHORT_ID]

    def _remember_turn(self, turn_id: str, worker_turn: str) -> None:
        """Keep the app-server turn of a message, so a later notice can bind a row to it. Lock held."""
        self.turn_of[turn_id] = worker_turn
        while len(self.turn_of) > TURNS_KEPT:
            del self.turn_of[next(iter(self.turn_of))]

    def _touch(self, chat_id: str) -> None:
        """Advance the revision of a chat, so a change that changed no step still reaches the page. Lock held."""
        self.revisions[chat_id] = self.revisions.get(chat_id, 0) + 1

    def _parent_of(self, thread_id: str) -> str:
        """The chat whose parent thread this is, or "". Lock held."""
        return next((chat for chat, thread in self.parents.items() if thread == thread_id), "")

    def owner(self, thread_id: str) -> str:
        """The chat a thread belongs to: the holder the reader named, else the chat that runs it, else its reserver."""
        with self.lock:
            held = self.owner_of(thread_id) if self.owner_of is not None else ""
            return held or self._parent_of(thread_id) or self.threads.get(thread_id, "")

    def _known_threads(self, chat_id: str) -> set[str]:
        """Every thread this chat holds: its parent and the helpers it reserved. Lock held."""
        known = {thread for thread, chat in self.threads.items() if chat == chat_id}
        thread = self.parents.get(chat_id)
        return known | ({thread} if thread else set())

    def _discard_pending(self, connection: Any) -> None:
        """Discard unmatched notices kept from a connection that ended. Lock held."""
        for thread_id in list(self.pending):
            kept = [entry for entry in self.pending[thread_id] if entry.get("connection") != connection]
            if kept:
                self.pending[thread_id] = kept
            else:
                del self.pending[thread_id]

    def discard_pending(self, connection: Any) -> None:
        """Discard unmatched notices buffered from a connection that ended."""
        with self.lock:
            self._discard_pending(connection)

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

    def settle(self, chat_id: str | None = None, status: str = ENDED) -> None:
        """End the rows that still run, as a connection that is gone ends them, and clear live turn handles."""
        with self.lock:
            touched = set()
            for row in self.rows:
                if chat_id is not None and row.chat_id != chat_id:
                    continue
                if row.status != RUNNING:
                    continue
                row.status, row.ended, row.turn, row.revision = status, self.clock(), "", row.revision + 1
                touched.add(row.chat_id)
            for chat_id_done in sorted(touched):
                self._touch(chat_id_done)

    def forget(self, chat_id: str) -> None:
        """Let go of one chat: settle the helpers that still run, then drop its threads and every notice kept."""
        with self.lock:
            self.settle(chat_id)
            known = self._known_threads(chat_id)
            for thread in known:
                self.threads.pop(thread, None)
                self.pending.pop(thread, None)
            self.parents.pop(chat_id, None)
            self.open.pop(chat_id, None)

    def teardown(self, chat_id: str | None = None, *, connection: Any = None) -> None:
        """End a connection: settle what still runs, then drop every thread, notice and association it kept."""
        with self.lock:
            self.settle(chat_id)
            known = self._known_threads(chat_id) if chat_id is not None else set()
            for thread in [thread for thread, chat in self.threads.items() if chat_id is None or chat == chat_id]:
                del self.threads[thread]
            if chat_id is None and connection is None:
                self.pending.clear()
                self.turn_of.clear()
                self.open.clear()
                self.parents.clear()
                return
            if chat_id is not None:
                for thread in known:
                    self.pending.pop(thread, None)
                self.parents.pop(chat_id, None)
                self.open.pop(chat_id, None)
            if connection is not None:
                self._discard_pending(connection)

    def clear(self, chat_id: str) -> None:
        """Drop the rows and revision of a chat that is deleted; nothing of it is shown any more."""
        with self.lock:
            self.rows[:] = [row for row in self.rows if row.chat_id != chat_id]
            self.revisions.pop(chat_id, None)
            self.forget(chat_id)
