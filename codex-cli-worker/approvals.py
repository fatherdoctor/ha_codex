"""Bridge Codex app-server turns to explicit, single-action user approvals.

The worker owns the process and authentication. This adapter owns JSON-RPC correlation and live requests; only redacted
display records leave it. Approval responses never install command rules. The one wider answer, "Allow for this chat",
is Codex's own session decision for a command, a file change or a GitHub tool, kept in memory for the loaded thread only.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import threading
import time
import uuid
from contextlib import suppress
from typing import Any, Callable, TextIO
from urllib.parse import urlsplit

# The imports below are unchanged, so every name this module held before the split can still be imported from it. The
# shapes of a request and the card methods that read them are in approvals_parts.py, and the import below hands each of
# those names back to this module.
import github_mcp
import hass_mcp
import policy
from approval_words import CODEX_APPS_SERVER, confirmation
from approvals_parts import (COMMAND_APPROVAL, DISPLAY_LIMIT, EMPTY_FILE, FILE_APPROVAL, PERMISSIONS_APPROVAL,
                             QUESTION_FIELD_LIMIT, QUESTION_LINK_LIMIT, QUESTION_OPTION_LIMIT, REQUEST_LIMIT,
                             SESSION_DECISION, SessionCards, TOOL_APPROVAL, TOOL_CARDS, _APP_TOOL_QUESTION,
                             _DIRECTION_MARKS, _NOT_LOG_NAME, _PLAIN_TITLE, _SERVER_NAME, _TOOL_QUESTION,
                             _check_answer, _elicitation_refusal, _is_form_without_fields, _is_number, _is_tool_question,
                             _looks_like_codex_form, _question_field, _question_fields, _question_link,
                             _question_options, _tool_confirmation, _value_problem, app_tool_request, decision_result,
                             plain_title, show_direction_marks, tool_request)
from auto_review import AUTO_REVIEW_EVENTS, auto_review_event
from codex_host import spawned_threads
from helper_activity import HelperTracker
from turn_answer import ANSWER_MAX_LENGTH
from worker_constants import PASSWORD_LABELS

APPROVAL_GONE = "This permission request is no longer waiting for an answer."
# A plan update with more entries than this is ignored: nobody reads a plan that long.
PLAN_STEP_LIMIT = 50
# What starts the turn of a message (None) or of one of Codex's own commands, and the item that holds a command's answer.
COMPACT_REQUEST = "thread/compact/start"
COMMANDS = {None: ("turn/start", ""), "compact": (COMPACT_REQUEST, "contextCompaction"),
            "review": ("review/start", "exitedReviewMode")}
COMPACT_ANSWER = "This chat is shorter now. Codex goes on with a summary of what came before."
# The answers the page can send. "allow_chat" is the page's word, never a protocol value: the worker alone maps it to
# Codex's session answer (decide), and only for a request that offers it. "answer" is for a tool's question only.
DECISIONS = frozenset({"allow", "allow_chat", "answer", "deny"})
# While this is off, each question that a tool server asks itself is declined; on, the page draws it as a card. It stays
# here with _hold_question, which reads it: the name is replaced on this module, and that must reach the code.
QUESTION_CARDS = True

# turn/steer adds one text to the turn that runs now. It carries the turn's own model and permissions, as its start
# carried them; each reply is tracked on its own, and a refusal is the steer's answer, never an end of the run.
STEER_REQUEST = "turn/steer"
STEER_TAKES = ("model", "approvalPolicy", "approvalsReviewer", "sandboxPolicy")
STEER_TIMEOUT = 30.0  # The wait mirrors codex_host.REPLY_TIMEOUT; no answer within it reads as unconfirmed.
STEER_LOST = "The chat stopped before the added text got an answer."
STEER_NO_ANSWER = "No answer to the added text arrived."

# The characters of a word that the next piece of an answer can still make longer: printable ASCII without the space.
WORD_CHARACTERS = "".join(map(chr, range(0x21, 0x7F)))
# A quoted value after a password label whose closing quote has not arrived; it can hold spaces (TEXT_PASSWORD_RE).
OPEN_QUOTED_VALUE = re.compile(
    rf'''\b{PASSWORD_LABELS}\b["']?(?:\s*+[:=]\s*+|\s++)("[^"\r\n]*|'[^'\r\n]*)\Z''', re.IGNORECASE)


def settled_text(text: str) -> str:
    """Return the start of an unfinished text that the masks can judge now.

    The last word, and a quoted password that is still open, are held back: the masks match whole values only, so a
    value of which one part has arrived would be shown.
    """
    text = text.rstrip(WORD_CHARACTERS)
    opened = OPEN_QUOTED_VALUE.search(text)
    return text[:opened.start(1)] if opened else text


class AppServerSession(SessionCards):
    """Run one app-server turn and correlate each user decision with its request.

    All state and writes use the worker's reentrant lock, including cancellation and the HTTP decision route. A browser
    cannot supply protocol request IDs, commands, permission scopes, or policy amendments.

    The session owns the connection (the default): one new app-server process for one exchange; it sends initialize,
    then thread/start or thread/resume, then turn/start, and close ends the process input. With owns_connection=False
    the process is shared by many chats and the thread in thread_params["threadId"] is already loaded: the session
    sends only turn/start, as the caller built it, and the caller names the chat's model in turn_params, because no
    thread request carries it to a loaded thread. Its request IDs are unique to the session, so a reader of the shared
    output can give each reply to its session (owns_request). Close interrupts this chat's turn and its helpers' turns
    (child_turns), and leaves the input open for the other chats. The caller routes each message by thread id and
    request ID; read is for an owned connection only, because on a shared output it would take the lines of the others.

    On a connection it owns, the session feeds the helper tracker (helper_activity.HelperTracker) and registers the
    helpers of its chat itself, when the caller names that chat (helper_chat). On the shared connection the host does
    both: it feeds the tracker from its reader and names the chat's helpers on attach.

    With unattended=True nobody is there to answer (a scheduled run): each request is recorded as "needs_yes" and
    refused at once, so it can never be allowed later. With a command (COMMANDS) the command's own request goes out
    in place of turn/start, with turn_params as its fields, and only the command's own item gives the answer.

    With steer(text) one more text joins the turn that runs now; each reply is tracked on its own, a refusal is that
    steer's answer and never ends the run, and a stop or a lost connection ends every wait with a refusal, not a block.
    """

    def __init__(
        self, writer: TextIO, *, lock: Any, thread_params: dict[str, Any], turn_params: dict[str, Any],
        on_event: Callable[[dict[str, Any]], None], on_approvals: Callable[[list[dict[str, Any]]], None],
        on_final: Callable[[str], None], is_active: Callable[[], bool], redact: Callable[[str], str],
        owns_connection: bool = True, unattended: bool = False, command: str | None = None, read_only_option: bool = False,
        helpers: HelperTracker | None = None, helper_chat: str = "",
    ) -> None:
        """Bind a live transport to one worker exchange and its persistence callbacks."""
        attached_thread = thread_params.get("threadId")
        if not owns_connection and (not isinstance(attached_thread, str) or not attached_thread):
            raise ValueError("A session on a shared connection needs the thread id of a loaded thread.")
        self.writer = writer
        self.owns_connection = owns_connection
        self.unattended = unattended
        self.read_only_option = read_only_option  # The app option "Sandbox mode" is read-only (policy.app_tool_declined).
        self._turn_method, self._answer_item = COMMANDS[command]
        # The prefix of every request ID this session sends: on a shared connection the ID alone says who sent it.
        self.request_prefix = "worker" if owns_connection else f"worker-{uuid.uuid4().hex}"
        self.lock = lock
        self.thread_params = copy.deepcopy(thread_params)
        self.turn_params = copy.deepcopy(turn_params)
        self.on_event = on_event
        self.on_approvals = on_approvals
        self.on_final = on_final
        self.is_active = is_active
        self.redact = redact
        self.finished = threading.Event()
        # When Codex last sent anything, or the user last answered; the worker's stall watchdog reads it.
        self.last_activity = time.monotonic()
        self.error = ""
        self.returncode = 1
        self.thread_id = self.turn_id = ""
        # The helpers this chat started, and theirs, with the turn each runs now; the host fills both on attach.
        self.child_threads: set[str] = set()
        self.child_turns: dict[str, str] = {}
        # The runtime tracker of the helpers, and the chat they belong to. A session on the shared connection leaves
        # both to the host, which feeds the tracker from its reader and gives this session the host's sets on attach.
        self.helpers = helpers if helpers is not None else HelperTracker(redact=redact)
        self.helper_chat = helper_chat
        self.stopped = self._closed = self._turn_ended = self._turn_requested = False  # stopped: closed before its turn ended.
        self._next_id = 0
        self._requests: dict[str, str] = {}
        self._pending: dict[str, Any] = {}
        self._pending_files: dict[str, str] = {}
        self._steers: dict[Any, dict[str, Any]] = {}  # Waiting and timed-out steers, by request id.
        self._late_steers: dict[str, dict[str, Any]] = {}  # Replies received after a steer wait timed out.
        # The fields of each question that waits, with the limits its answer must keep; None for a link.
        self._questions: dict[str, list[dict[str, Any]] | None] = {}
        self._records: list[dict[str, Any]] = []
        self._file_changes: dict[str, list[dict[str, Any]]] = {}
        # The redacted texts of the same changes before a code or "Empty file" is put in, to see any later update.
        self._file_texts: dict[str, list[str]] = {}
        # Only requested summary text is retained, and only while its item is live.
        self._reasoning_summaries: dict[str, list[str]] = {}
        # The answer messages of this turn in the order they started, by item id: the text so far, whether more can
        # arrive ("open"), and whether the size limit cut it ("cut"). Then the text that was last reported.
        self._answers: dict[str, dict[str, Any]] = {}
        self._answer_shown = ""
        self._final_text = ""
        # The different pictures that the turn reported, and how many of them had arrived when _final_text was last set.
        self.image_count = self.images_before_answer = 0
        self._image_ids: dict[str, None] = {}  # In the order of arrival.

    def _write(self, message: dict[str, Any]) -> None:
        """Write one complete JSON-RPC message while the shared lock is held."""
        self.writer.write(json.dumps(message) + "\n")
        self.writer.flush()

    def _request(self, method: str, params: dict[str, Any]) -> str:
        """Send a client request with a namespace distinct from server request IDs; return its ID."""
        self._next_id += 1
        request_id = f"{self.request_prefix}-{self._next_id}"
        self._requests[request_id] = method
        self._write({"id": request_id, "method": method, "params": params})
        return request_id

    def owns_request(self, request_id: Any) -> bool:
        """Return True when the ID has this session's prefix, also when it no longer waits: _reply ignores an unknown ID."""
        return isinstance(request_id, str) and request_id.startswith(self.request_prefix + "-")

    @property
    def turn_running(self) -> bool:
        """Return True when turn/start was sent, Codex did not refuse it, and turn/completed has not arrived. On a
        shared connection a caller reads this after close: the turn can still run in the process, and the value turns
        False when the turn and, after a stop, its helpers' turns end. On an owned connection it is not kept.
        """
        with self.lock:
            return (self._turn_requested and not self._turn_ended) or (self.stopped and bool(self.child_turns))

    def start(self) -> None:
        """Initialize the protocol, then thread and turn follow the replies; on a shared connection start the turn at once."""
        with self.lock:
            if self._closed or not self.is_active():
                self.close()
                return
            if not self.owns_connection:
                self.thread_id = self.thread_params["threadId"]
                self._named_thread()
                self.on_event({"type": "thread.started", "thread_id": self.thread_id})
                self._start_turn({**self.turn_params, "threadId": self.thread_id})
                return
            self._request("initialize", {"clientInfo": {"name": "home_assistant_worker", "title": "Home Assistant", "version": "1"}})

    def _named_thread(self) -> None:
        """Tell the helper tracker which thread this chat runs, so a spawn names the right chat. Lock held.

        A session on the shared connection leaves it to the host, which names the chat's thread on attach.
        """
        if self.helper_chat and self.owns_connection:
            notes = self.helpers.parent(self.helper_chat, self.thread_id, connection=self)
            self.child_threads.update(child for chat_id, child in notes.registered if chat_id == self.helper_chat)

    def _start_turn(self, params: dict[str, Any]) -> None:
        """Send turn/start, or the command's request in its place, and remember that a turn can now run."""
        self._turn_requested = True
        self._request(self._turn_method, params)

    def _write_interrupt(self, thread_id: str, turn_id: str, request_id: str) -> bool:
        """Write one turn/interrupt for one turn; False when the write failed, which means the connection is gone."""
        try:
            self._write({"id": request_id, "method": "turn/interrupt",
                         "params": {"threadId": thread_id, "turnId": turn_id}})
        except (OSError, ValueError):
            return False
        return True

    def interrupt_turn(self, thread_id: str, turn_id: str, request_id: str) -> bool:
        """Ask Codex to stop the one running turn a caller named, and say whether the request went out. Lock held.

        The same one-turn write the interrupt loop of close() uses, for the one turn the caller named: the stop of one
        helper leaves the rest of the chat alone. The request id is the caller's, and _reply gives the answer to it to
        the helper tracker, so a refusal never ends the exchange.
        """
        with self.lock:
            return self._write_interrupt(thread_id, turn_id, request_id)

    @property
    def generation(self) -> int:
        """The number of this session's process, or -1 once it writes to none: a session on a process of its own
        writes to the one it started, and to none after its close."""
        with self.lock:
            return -1 if self._closed or self.writer is None else 0

    def _interrupt(self) -> None:
        """Ask Codex to stop this chat's turn and each running turn of its helpers; a failed write means the process is gone."""
        for count, (thread_id, turn_id) in enumerate([t for t in [(self.thread_id, self.turn_id), *self.child_turns.items()] if t[0] and t[1]]):
            self._write_interrupt(thread_id, turn_id,
                                  f"{self.request_prefix}-stop" + (f"-{count}" if count else ""))

    def read(self, handle: TextIO) -> None:
        """Read the JSONL transport until completion or EOF, failing closed on errors."""
        try:
            for line in iter(handle.readline, ""):
                self.receive(json.loads(line))
                if self.finished.is_set():
                    break
            if not self.finished.is_set():
                self.fail("Codex closed the permission connection before the exchange finished.")
        except Exception as exc:
            self.fail(f"Codex permission connection failed: {exc}")

    def fail(self, message: str) -> None:
        """Record a redacted transport error and invalidate every outstanding request."""
        with self.lock:
            self.error = self.redact(message)
            with suppress(OSError):  # A failed close must not keep the transport alive.
                self.close()

    def close(self) -> None:
        """Expire all live requests, interrupt a running turn, and close stdin unless other chats share the connection."""
        with self.lock:
            if self._closed:
                return
            self._closed, self.stopped = True, not self._turn_ended
            if self.stopped:  # _interrupt skips a turn whose id the reply has not named yet.
                self._interrupt()
            self._pending.clear()
            self._pending_files.clear()
            self._questions.clear()
            for steer in self._steers.values():  # A stop ends waiting steers; timed-out ones stay unconfirmed.
                if not steer["timed_out"]:
                    if steer["reply"] is None:
                        steer["reply"] = {"error": {"code": -32000, "message": STEER_LOST}}
                    steer["event"].set()
            self._steers.clear()
            self._reasoning_summaries.clear()
            self._answers.clear()  # Without an event: after a stop the activity keeps the last words.
            for record in self._records:
                if record["status"] == "pending":
                    record["status"] = "expired"
            try:
                if self._records:
                    self.on_approvals(copy.deepcopy(self._records))
            finally:
                self.finished.set()
                if self.owns_connection:
                    with suppress(OSError, ValueError):
                        self.writer.close()


    def _hold_question(self, request_id: Any, params: dict[str, Any]) -> bool:
        """Save a tool server's own question as a waiting record; return False when it must be declined instead."""
        if not QUESTION_CARDS:
            return False
        # Before any reply: a decline with this ID would answer the request that already waits.
        if request_id in self._pending.values():
            raise ValueError("duplicate live permission request")
        if (self.unattended or len(self._records) >= REQUEST_LIMIT or _looks_like_codex_form(params) or not self.turn_id or params.get("threadId") != self.thread_id or params.get("turnId") != self.turn_id):
            return False
        question, fields, link = params.get("message"), None, None
        try:
            if params.get("mode") == "form":
                fields = _question_fields(params.get("requestedSchema"))
            elif params.get("mode") == "url":
                link = _question_link(params.get("url"))
            else:
                return False
        except ValueError:
            return False
        if not isinstance(question, str) or not question.strip():
            return False
        # Shown in full or not at all; the record keeps the tool's own texts, so none may hold a direction mark.
        texts = [question, *(link or {}).values()]
        for field in fields or []:
            texts += [field["name"], field["label"], field["description"]]
            texts += [text for option in field["options"] for text in option.values()]
            texts += [] if field["default"] is None else [str(field["default"])]
        if any(self._display(text)[1] or show_direction_marks(text) != text for text in texts):
            return False
        name = params.get("serverName")
        plain = isinstance(name, str) and _SERVER_NAME.fullmatch(name) and not self._display(name)[1]
        server = name if plain else ""
        record: dict[str, Any] = {
            "approval_id": uuid.uuid4().hex, "status": "pending", "reason": "", "kind": "question", "prompt_kind": "other",
            "can_allow": True, "can_allow_chat": False, "command": "", "cwd": "", "changes": [], "server": server,
            "question": question, "scope": "Answer this one question. It does not allow a command, a file change or a tool call.",
            "note": "Your answer goes to the tool as you give it. Do not enter a password or another credential.",
        }
        effect = "Nothing is sent until you answer. The tool decides what it does with your answer."
        if link:
            record["link"] = link
            effect = "Your answer tells the tool that you agree to open its link. It sends nothing else."
        else:
            record["fields"] = [{key: value for key, value in field.items() if key not in ("low", "high")}
                                for field in fields or []]
        record["confirmation"] = {"what": f"Answer a question from {f'the {server} tool' if server else 'a tool'}.",
                                  "where": "The answer goes to the tool that asked.", "effect": effect}
        self._records.append(record)
        self._pending[record["approval_id"]] = request_id
        self._questions[record["approval_id"]] = fields
        # Persist the question before it can receive an answer.
        self.on_approvals(copy.deepcopy(self._records))
        return True

    def waiting_for_user(self) -> bool:
        """Return True while a permission request waits for the user, when silence from Codex is expected."""
        with self.lock:
            return bool(self._pending) and not self._closed

    def decide(self, approval_id: str, decision: str, decided_by: dict[str, str] | None = None, content: Any = None) -> None:
        """Apply exactly one response to a still-live request; content holds the values of an answer to a tool's form. The
        record is saved before the write to Codex. If either fails, the connection closes, so no retry allows it twice.
        """
        if decision not in DECISIONS:
            raise ValueError("decision must be allow, allow_chat, answer or deny")
        with self.lock:
            if self._closed or not self.is_active() or approval_id not in self._pending:
                raise LookupError(APPROVAL_GONE)
            record = next(item for item in self._records if item["approval_id"] == approval_id)
            if decision != "deny" and not record["can_allow"]:
                raise ValueError(record["note"])  # The note already says why this request can only be denied.
            if decision == "allow_chat" and not record.get("can_allow_chat"):
                raise ValueError("This request cannot be allowed for the whole chat. Allow it once or deny it.")
            question = record["kind"] == "question"
            if decision != "deny" and question != (decision == "answer"):
                raise ValueError("Answer this question or deny it." if question else "This request takes no answer. Allow it or deny it.")
            result = (github_mcp.SESSION_ANSWER if decision == "allow_chat" and record["kind"] == "tool" else decision_result("tool" if question else record["kind"], "allow" if decision == "answer" else decision))
            if decision == "answer":
                fields = self._questions[approval_id]
                if fields is not None:  # A link is accepted with no content.
                    _check_answer(fields, content)
                    result["content"] = content
                record["answer"] = {name: self._shown_answer(value) for name, value in (result["content"] or {}).items()}
            request_id = self._pending.pop(approval_id)
            self._pending_files.pop(approval_id, None)
            self._questions.pop(approval_id, None)
            # The stall clock starts again from the answer, not from when the request arrived.
            self.last_activity = time.monotonic()
            record["status"] = "denied" if decision == "deny" else "allowed"
            if decision == "allow_chat":
                record["allowed_for"] = f"Allowed for {record['chat_span']}"
            if decided_by:
                record["decided_by"] = dict(decided_by)
            try:
                self.on_approvals(copy.deepcopy(self._records))
                self._write({"id": request_id, "result": result})
            except (OSError, ValueError):
                record["status"] = "expired"
                record.pop("answer", None)
                self.fail("Could not deliver the permission decision. The exchange was stopped.")
                raise OSError(self.error) from None
            finally:
                if question or record["kind"] == "tool":
                    # Logged after delivery, so the line shows the final status; names only: arguments can hold message text.
                    outcome = "expired: the owner's decision did not reach Codex" if record["status"] == "expired" else record["status"] + " by the owner"
                    subject = f"Question from {record['server'] or 'an unnamed server'}" if question else f"Tool call {_NOT_LOG_NAME.sub('_', record['tool'])}"
                    print(f"{subject} {outcome}.", flush=True)

    @property
    def late_steer_replies(self) -> dict[str, dict[str, Any]]:
        """Replies received after a steer wait timed out, keyed by request id."""
        with self.lock:
            return copy.deepcopy(self._late_steers)

    def steer(self, text: str, *, on_late: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        """Add one text to the turn that runs now and give back Codex's answer to it. Bound at the moment of the write to
        this session, its thread and the expected turn id, carrying the turn's own model and permissions; the wait is
        outside the lock, so the reply settles it and the shared reader goes on. A refusal is the answer, never an end to
        the run; a timed-out request stays tracked so a late reply is retained and reported to on_late for reconciliation.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("The added text must be a non-empty text.")
        with self.lock:
            if self._closed or not self.is_active():
                raise LookupError("This chat is no longer running, so the added text was not sent.")
            if not self.turn_running or not (self.thread_id and self.turn_id):
                raise ValueError("No turn of this chat is running, so there is no turn to add the text to.")
            carried = {**self.thread_params, **self.turn_params}
            params = {"threadId": self.thread_id, "expectedTurnId": self.turn_id, "input": [{"type": "text", "text": text}],
                      **{key: carried[key] for key in STEER_TAKES if key in carried}}
            try:
                request_id = self._request(STEER_REQUEST, params)
            except OSError:
                request_id = f"{self.request_prefix}-{self._next_id}"
                self._steers[request_id] = {
                    "event": threading.Event(), "reply": None, "timed_out": True, "on_late": on_late,
                }
                return {"error": {"code": -32000, "message": STEER_NO_ANSWER}}
            except ValueError as exc:
                return {"error": {"code": -32000, "message": self.redact(str(exc))}}
            self._steers[request_id] = steer = {
                "event": threading.Event(), "reply": None, "timed_out": False, "on_late": on_late,
            }
        steer["event"].wait(STEER_TIMEOUT)  # Outside the lock, so the reply can settle it and the reader goes on.
        with self.lock:
            if steer["reply"] is not None:
                self._steers.pop(request_id, None)
                return steer["reply"]
            if self._closed:
                self._steers.pop(request_id, None)
            else:
                steer["timed_out"] = True
            return {"error": {"code": -32000, "message": STEER_NO_ANSWER}}

    def receive(self, message: dict[str, Any]) -> None:
        """Dispatch a server message without treating model prose as permission."""
        late = self._receive_locked(message)
        if late is not None:
            callback, reply = late
            callback(reply)

    def _receive_locked(self, message: dict[str, Any]) -> tuple[Callable[[dict[str, Any]], None], dict[str, Any]] | None:
        with self.lock:
            self.last_activity = time.monotonic()
            if self._closed:
                if not self.owns_connection:
                    self._track_closed_turn(message)
                return
            if not isinstance(message, dict):
                raise ValueError("invalid app-server message")
            method = message.get("method")
            params = message.get("params") or {}
            ours = params.get("threadId") == self.thread_id and params.get("turnId") == self.turn_id
            if "id" in message and method:
                if not self.is_active():
                    self.close()
                elif params.get("threadId") in [*self.child_threads] and method in {
                    COMMAND_APPROVAL, FILE_APPROVAL, PERMISSIONS_APPROVAL, TOOL_APPROVAL
                }:
                    if not self._allow_in_full_access(message["id"], method, params, is_helper=True):
                        # A helper's request has no card: it is declined, and the chat's own turn goes on.
                        if method == PERMISSIONS_APPROVAL:
                            self._write({"id": message["id"], "result": {"permissions": {}, "scope": "turn"}})
                        else:
                            self._write({"id": message["id"],
                                         "result": decision_result("tool" if method == TOOL_APPROVAL else "", "deny")})
                        self.on_event({"type": "error", "message": "A helper that Codex started asked for permission. Helpers cannot ask here, so it was declined."})
                elif self._allow_in_full_access(message["id"], method, params):
                    pass
                elif method in {COMMAND_APPROVAL, FILE_APPROVAL}:
                    self._publish_approval(message["id"], method, params)
                elif method == PERMISSIONS_APPROVAL:  # Broad turn/session grants are deliberately unsupported.
                    self._write({"id": message["id"], "result": {"permissions": {}, "scope": "turn"}})
                    self.on_event({"type": "error", "message": "Broad permission grant denied. Request a single command or file change instead."})
                elif method == TOOL_APPROVAL and self._tool_card(params):
                    self._publish_tool(message["id"], params)
                elif method == TOOL_APPROVAL:
                    # A tool question that gets no card is declined in the chat, not where nobody can see it.
                    if not self._hold_question(message["id"], params):
                        self._decline_tool_question(message["id"], params)
                else:
                    self._write({"id": message["id"], "error": {"code": -32601, "message": "Unsupported worker request"}})
                return
            if "id" in message:
                return self._reply(message)
            if self.owns_connection:
                # This session owns the connection, so it feeds the tracker and registers the helpers itself. On the
                # shared connection the host does both: it feeds the tracker from its reader and its attach gives
                # this session the host's set by reference, so an update here could undo the host's ownership check.
                if self.helper_chat:
                    notes = self.helpers.note(method, params, connection=self)
                    self.child_threads.update(
                        child for chat_id, child in notes.registered if chat_id == self.helper_chat)
                else:
                    thread_id = params.get("threadId")
                    if isinstance(thread_id, str) and thread_id in (self.thread_id, *self.child_threads):
                        self.child_threads.update(
                            child for child in spawned_threads(method, params.get("item"), (thread_id,))
                            if child != self.thread_id)
            if method == "serverRequest/resolved":
                changed = False
                for approval_id, request_id in list(self._pending.items()):
                    if request_id == params.get("requestId") and params.get("threadId") == self.thread_id:
                        self._pending.pop(approval_id)
                        self._pending_files.pop(approval_id, None)
                        self._questions.pop(approval_id, None)
                        next(item for item in self._records if item["approval_id"] == approval_id)["status"] = "expired"
                        changed = True
                if changed:
                    self.on_approvals(copy.deepcopy(self._records))
            elif method == "turn/started":
                if params.get("threadId") == self.thread_id:
                    if params["turn"]["id"] != self.turn_id:
                        self._drop_answers()
                    self.turn_id = params["turn"]["id"]
                    self.on_event({"type": "turn.started"})
            elif ours and method in {"item/started", "item/completed"}:
                self._item(method, params["item"])
            elif ours and self.turn_id and method == "item/reasoning/summaryTextDelta":
                self._reasoning_delta(params)
            elif ours and self.turn_id and method == "item/agentMessage/delta":
                self._answer_delta(params)
            elif ours and method in AUTO_REVIEW_EVENTS:
                self.on_event(auto_review_event(method, params, self.redact))
            elif ours and self.turn_id and method == "turn/plan/updated":
                self._plan(params.get("plan"))
            elif ours and self.turn_id and method == "thread/tokenUsage/updated":
                self._token_usage(params.get("tokenUsage"))
            elif ours and method == "item/fileChange/patchUpdated":
                self._cache_file_changes(str(params["itemId"]), params.get("changes") or [])
            elif method == "turn/completed" and params.get("threadId") == self.thread_id:
                turn = params["turn"]
                if turn.get("id") != self.turn_id:
                    raise ValueError("completion does not belong to the active exchange")
                self._turn_ended = True
                if turn.get("status") == "completed" and self._final_text:
                    self.on_final(self._final_text)
                    self._drop_answers()
                    self.returncode = 0
                else:
                    self.error = self.redact(str((turn.get("error") or {}).get("message") or "Codex finished without a final answer."))
                self.close()

    def _track_closed_turn(self, message: Any) -> None:
        """Keep the turn state of a closed session on a shared connection, and nothing else.

        The process goes on with the turn after close, so turn_running must still see it end. These messages count: the
        reply to the request that starts the turn (an error means no turn ran), turn/started for a compact, whose reply
        names no turn, and turn/completed for this thread and turn. A new turn id gets the turn/interrupt that close
        could not send yet.
        A closed session sends no event, final text, approval or decision.
        """
        if not isinstance(message, dict):
            return
        params, turn = message.get("params") or {}, {}
        if "id" in message and "method" not in message:
            if self._requests.get(message["id"]) != self._turn_method:
                return
            self._requests.pop(message["id"])
            turn = (message.get("result") or {}).get("turn") or {}
            if message.get("error") or not (turn.get("id") or self._turn_method == COMPACT_REQUEST):
                self._turn_requested = False
        elif params.get("threadId") != self.thread_id:
            return
        elif message.get("method") == "turn/started" and self._turn_method == COMPACT_REQUEST and not self.turn_id:
            turn = params.get("turn") or {}
        elif message.get("method") == "turn/completed" and self.turn_id:
            self._turn_ended |= (params.get("turn") or {}).get("id") == self.turn_id
        if turn.get("id"):
            self.turn_id = turn["id"]
            if not self._turn_ended:
                self._interrupt()

    def _reply(self, message: dict[str, Any]) -> tuple[Callable[[dict[str, Any]], None], dict[str, Any]] | None:
        """Advance initialization only after the preceding request succeeded; a steer reply is settled, never raised."""
        method = self._requests.pop(message["id"], None)
        if method is None:
            # Not a request of the exchange itself: the stop of one helper (interrupt_turn), or nothing that waits.
            self.helpers.stop_answered(message["id"], failed=bool(message.get("error")), connection=self)
            return None
        if method == STEER_REQUEST:  # A steer refusal is that steer's answer here; the run stays usable.
            steer = self._steers.pop(message["id"], None)
            if steer is not None:
                result = message.get("result") or {}
                turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
                named = turn.get("id") or result.get("turnId")
                error = message.get("error")
                if error is None and isinstance(named, str) and named and named != self.turn_id:
                    error = {"code": -32602, "message": "The added text answered another turn; choose again for this turn."}
                reply = {"error": error} if error else result
                steer["reply"] = reply
                if steer["timed_out"]:
                    self._late_steers[str(message["id"])] = copy.deepcopy(reply)
                    if callable(steer["on_late"]):
                        return steer["on_late"], reply
                else:
                    steer["event"].set()
            return None
        if message.get("error"):
            if method == self._turn_method:
                self._turn_requested = False  # Codex refused the turn, so no turn runs.
            raise ValueError(f"{method}: {message['error'].get('message', 'request failed')}")
        result = message.get("result") or {}
        if method == "initialize":
            self._write({"method": "initialized"})
            self._request("thread/resume" if self.thread_params.get("threadId") else "thread/start", self.thread_params)
        elif method in {"thread/start", "thread/resume"}:
            self.thread_id = result["thread"]["id"]
            expected = self.thread_params.get("threadId")
            if expected and self.thread_id != expected:
                raise ValueError("Codex resumed a different conversation")
            self._named_thread()
            self.on_event({"type": "thread.started", "thread_id": self.thread_id})
            self._start_turn({**self.turn_params, "threadId": self.thread_id})
        elif method == self._turn_method != COMPACT_REQUEST:  # The id of a compact's turn comes with turn/started.
            self.turn_id = result["turn"]["id"]
            if self.helper_chat:
                self.helpers.parent_turn(self.helper_chat, self.turn_id)

    def _cache_file_changes(self, item_id: str, raw_changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Bound and redact complete file actions, refusing to replace a pending review; a missing diff stays empty."""
        changes, texts = [], []
        remaining = DISPLAY_LIMIT
        for change in raw_changes[:REQUEST_LIMIT]:
            kind = change.get("kind") or {}
            entry: dict[str, Any] = {"kind": str(kind.get("type") or "unknown"), "truncated": False, "redacted": False}
            for key, raw in (("path", change.get("path")), ("move_path", kind.get("move_path")), ("diff", change.get("diff"))):
                raw = str(raw or "")
                text = self.redact(raw)
                entry["redacted"] |= text != raw
                texts.append(text[:DISPLAY_LIMIT])
                text = show_direction_marks(text)
                entry["truncated"] |= len(text) > max(remaining, 0)
                entry[key] = text[:max(remaining, 0)]
                remaining -= len(text)
            if entry["kind"] == "add" and change.get("diff") == "":
                entry["diff"] = EMPTY_FILE
            changes.append(entry)
        if len(raw_changes) > REQUEST_LIMIT and changes:
            changes[-1]["truncated"] = True
        if item_id in self._pending_files.values() and (self._file_changes.get(item_id) != changes or self._file_texts.get(item_id) != texts):
            raise ValueError("File changes were updated while permission was pending. The exchange was stopped.")
        self._file_changes[item_id] = changes
        self._file_texts[item_id] = texts
        return changes

    def _plan(self, plan: Any) -> None:
        """Show Codex's plan as one to-do step; ignore an update that does not have the expected shape. Each entry
        must be a dictionary with a text "step" and a text "status"; server.py redacts and clips the text in on_event.
        """
        if not isinstance(plan, list) or len(plan) > PLAN_STEP_LIMIT or not all(isinstance(entry, dict) and isinstance(entry.get("step"), str) and isinstance(entry.get("status"), str) for entry in plan):
            return
        items = [{"text": entry["step"], "completed": entry["status"] == "completed"} for entry in plan]
        self.on_event({"type": "item.updated", "item": {"id": "app-server:plan", "type": "todo_list", "items": items}})

    def _token_usage(self, usage: Any) -> None:
        """Report how full the chat is; ignore an update whose numbers are not whole numbers."""
        usage = usage if isinstance(usage, dict) else {}
        last, total = (part.get("totalTokens") if isinstance(part, dict) else None for part in (usage.get("last"), usage.get("total")))
        window = usage.get("modelContextWindow")
        if all(type(count) is int and count >= 0 for count in (last, total, 0 if window is None else window)):
            self.on_event({"type": "token_usage", "last_tokens": last, "total_tokens": total, "context_window": window})

    def _reasoning_delta(self, params: dict[str, Any]) -> None:
        """Update a live summary part without exposing the separate reasoning content."""
        item_id, index, delta = params.get("itemId"), params.get("summaryIndex"), params.get("delta")
        if (not isinstance(item_id, str) or item_id not in self._reasoning_summaries or type(index) is not int or not 0 <= index < REQUEST_LIMIT or not isinstance(delta, str)):
            return
        parts = self._reasoning_summaries[item_id]
        while len(parts) <= index:
            parts.append("")
        remaining = max(0, DISPLAY_LIMIT - sum(len(part) for part in parts))
        if not delta or not remaining:
            return
        parts[index] += delta[:remaining]
        self.on_event({"type": "item.updated", "item": {"id": item_id, "type": "reasoning", "status": "in_progress", "text": "\n".join(parts)}})

    def _answer_delta(self, params: dict[str, Any]) -> None:
        """Add one piece to an answer message that has started; a piece of any other message is ignored."""
        item_id, delta = params.get("itemId"), params.get("delta")
        answer = self._answers.get(item_id) if isinstance(item_id, str) else None
        if answer is None or not answer["open"] or answer["cut"] or not isinstance(delta, str):
            return
        self._set_answer(item_id, answer["text"] + delta, is_open=True)
        self._show_answers()

    def _answer_item_changed(self, method: str, item: dict[str, Any]) -> None:
        """Follow the start and the end of one message that is not commentary.

        A finished message stays in the live answer only when its phase is final_answer: one without a phase becomes
        a step of its own, and its words must not show twice.
        """
        item_id, text = item.get("id"), str(item.get("text") or "")
        if not isinstance(item_id, str) or not self.turn_id:
            return
        if method == "item/started":
            if item.get("phase") != "commentary" and len(self._answers) < REQUEST_LIMIT:
                self._set_answer(item_id, text, is_open=True)
        elif item_id in self._answers:
            if item.get("phase") == "final_answer" and self._answers[item_id]["text"]:
                self._set_answer(item_id, text, is_open=False)
            else:
                self._answers.pop(item_id)
        self._show_answers()

    def _set_answer(self, item_id: str, text: str, *, is_open: bool) -> None:
        """Keep a message's text, cut so that all messages together stay within the size limit of an answer."""
        others = sum(len(answer["text"]) for key, answer in self._answers.items() if key != item_id)
        room = max(0, ANSWER_MAX_LENGTH - others)
        self._answers[item_id] = {"text": text[:room], "open": is_open, "cut": len(text) > room}

    def _show_answers(self) -> None:
        """Report the answer so far when it changed; an empty text withdraws it.

        The event has the shape of a live reasoning summary, with the phase final_answer: on_event masks that shape and
        keeps it out of codex.log, which would otherwise repeat the whole text for each piece.
        """
        parts = [settled_text(answer["text"]) if answer["open"] or answer["cut"] else answer["text"]
                 for answer in self._answers.values()]
        text = "\n\n".join(part for part in parts if part.strip())
        if text != self._answer_shown:
            self._answer_shown = text
            self.on_event({"type": "item.updated", "item": {
                "id": "app-server:answer", "type": "reasoning", "phase": "final_answer", "text": text}})

    def _drop_answers(self) -> None:
        """Withdraw the live answer: the full one is available, or another turn has started."""
        self._answers.clear()
        self._show_answers()

    def _item(self, method: str, item: dict[str, Any]) -> None:
        """Translate app-server items into the worker's existing activity format."""
        kind = item.get("type")
        if kind == "collabAgentToolCall":
            # The ids of the sub-agents that this thread started. Their tool calls name their own thread.
            threads = spawned_threads(method, item, (self.thread_id,))
            if threads:
                self.on_event({"type": "agent.threads", "parent": self.thread_id, "threads": threads})
            return
        if self._answer_item and kind in (self._answer_item, "agentMessage"):
            # Codex repeats a review as a message: a second copy, not a step of the work.
            if kind == self._answer_item and method == "item/completed":
                self._final_text = COMPACT_ANSWER if kind == "contextCompaction" else str(item.get("review") or "")
            return
        if kind == "contextCompaction":
            notice = {"id": item["id"], "type": "context_compaction"}
            if method == "item/started":
                notice["status"] = "in_progress"
            self.on_event({"type": method.replace("/", "."), "item": notice})
            return
        mapped = {"agentMessage": "agent_message", "commandExecution": "command_execution", "fileChange": "file_change", "mcpToolCall": "mcp_tool_call", "webSearch": "web_search"}
        if kind not in mapped and kind != "reasoning":
            # Reasoning and compaction pass through; pictures only record placement. Other unmapped items stay out.
            if kind == "imageGeneration" and method == "item/completed" and not self._answer_item:
                self._image_ids[str(item.get("id"))] = None
                self.image_count = len(self._image_ids)
            return
        event_item = {**item, "type": mapped.get(kind, kind)}
        if item.get("status") == "inProgress":
            event_item["status"] = "in_progress"
        if kind == "commandExecution":
            event_item.update(aggregated_output=item.get("aggregatedOutput"), exit_code=item.get("exitCode"))
        elif kind == "fileChange":
            changes = self._cache_file_changes(str(item["id"]), item.get("changes") or [])
            if method == "item/completed":
                self._file_changes.pop(str(item["id"]), None)
                self._file_texts.pop(str(item["id"]), None)
            event_item["changes"] = [{"path": c["path"], "kind": c["kind"], "move_path": c["move_path"]} for c in changes]
        elif kind == "reasoning":
            if method == "item/started" and len(self._reasoning_summaries) < REQUEST_LIMIT:
                self._reasoning_summaries[str(item["id"])] = []
            elif method == "item/completed":
                self._reasoning_summaries.pop(str(item["id"]), None)
            event_item = {"id": item["id"], "type": "reasoning", "text": "\n".join(item.get("summary") or [])}
        elif kind == "agentMessage":
            if method == "item/completed" and item.get("phase") != "commentary":
                self._final_text = str(item.get("text") or "")
                self.images_before_answer = self.image_count
            self._answer_item_changed(method, item)
        self.on_event({"type": method.replace("/", "."), "item": event_item})
