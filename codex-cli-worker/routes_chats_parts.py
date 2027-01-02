"""Non-route helpers for chat deletion, status-card rows, stored activity, helper stop, and continue/reply.

This module never imports server: ChatRoutesParts receives small reader functions that read the worker's names at
the moment of the call, so a test that replaces a name on server reaches this code too. State, locks, and constants
stay in server.py.
"""
from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from flask import Response, jsonify, request

import codex_host
import helper_activity
import policy as protected_policy
import remote_host
import task_store
from approvals import COMPACT_REQUEST
from message_queue import CORRECTION_STALE_TURN, STEER_DELIVERED, correction_input, correction_stale
from message_run import EXCHANGE_FAILED, EXCHANGE_UNCERTAIN
from message_session import input_signature
from task_records import RESTART_RESULT, RESTART_SUMMARY, RESULT_FAILED
from worker_constants import (
    CHAT_MODELS, COMMAND_PASSWORD_RE, CONTINUABLE_STATUSES, DEFAULT_CHAT_SETTINGS, EFFORT_NAMES, HELPER_STOP_GONE,
    HELPER_STOP_IDLE, HELPER_STOP_MISSING, HELPER_STOP_REFUSALS, HELPER_STOP_TRY_AGAIN,
    PERMISSION_NAMES, QUESTION_NOT_WAITING, RETIRED_CHAT_MODELS, REVIEW_READ_ONLY,
    SESSION_UNAVAILABLE, TEXT_PASSWORD_RE, USAGE_WINDOW_NAMES,
)
from worker_state import WorkerPaths, WorkerState


class ChatRoutesParts:
    """Helpers shared by the chat, file, helper-stop, and queue routes."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        shared_blocked_locked: Callable[[str], bool],
        helper_tracker: Callable[[], Any],
        usage_unavailable: Callable[[], str],
        shutil_module: Callable[[], Any],
        active_task_ids_locked: Callable[[], set[str]],
        get_task_dir: Callable[[str], Path],
        save_task_index: Callable[[], None],
        task_waits_on_owner: Callable[[dict[str, Any]], bool],
        dismiss_wait_notice_async: Callable[[str], None],
        queue_payload_locked: Callable[..., list[dict[str, Any]]],
        sync_message_queue: Callable[[], None],
        clear_exchange_info_cache: Callable[[str], None],
        remove_session_files: Callable[[str], None],
        usage_status_payload: Callable[[], dict[str, Any]],
        resolve_chat_settings: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        current_chat_settings: Callable[[dict[str, Any]], dict[str, Any]],
        default_model: Callable[[dict[str, Any]], str],
        chat_models: Callable[[], list[Any]],
        run_fast: Callable[[Any, Any], Any],
        model_fast: Callable[[str], Any],
        read_options: Callable[[], dict[str, Any]],
        parse_permission_mode: Callable[..., str],
        codex_workdir: Callable[[], str],
        load_stored_activity: Callable[[str, str], dict[str, Any] | None],
        parse_command: Callable[[dict[str, Any]], str | None],
        check_host_restart: Callable[[], None],
        session_available: Callable[[str], bool],
        full_locked: Callable[..., bool],
        message_ready_locked: Callable[[], bool],
        working_chats_locked: Callable[[], dict[str, Any]],
        held_by_question: Callable[[dict[str, Any]], bool],
        parse_chat_settings: Callable[..., dict[str, Any]],
        parse_uploads: Callable[[dict[str, Any]], list[tuple[Any, bytes]]],
        enqueue_message: Callable[..., tuple[Response, int]],
        new_turn: Callable[[str], dict[str, Any]],
        store_uploads: Callable[[str, str, list[tuple[Any, bytes]]], list[dict[str, Any]]],
        redact: Callable[[str], str],
        upload_dir: Callable[[str, str], Path],
        start_next_queued: Callable[..., None],
        open_turn: Callable[[str, dict[str, Any], dict[str, Any], dict[str, Any]], None],
        record_background_start_failure: Callable[[str, Exception], None],
        start_background_task: Callable[..., Any],
        context_fill_text_fn: Callable[[dict[str, Any] | None], str],
        plan_usage_text_fn: Callable[[], str],
        model_rows_fn: Callable[[dict[str, Any], dict[str, Any]], list[tuple[str, str]]],
        child_turn_now_fn: Callable[[Any, str, str], str],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._shared_blocked_locked = shared_blocked_locked
        self._helper_tracker = helper_tracker
        self._usage_unavailable = usage_unavailable
        self._shutil = shutil_module
        self._active_task_ids_locked = active_task_ids_locked
        self._get_task_dir = get_task_dir
        self._save_task_index = save_task_index
        self._task_waits_on_owner = task_waits_on_owner
        self._dismiss_wait_notice_async = dismiss_wait_notice_async
        self._queue_payload_locked = queue_payload_locked
        self._sync_message_queue = sync_message_queue
        self._clear_exchange_info_cache = clear_exchange_info_cache
        self._remove_session_files = remove_session_files
        self._usage_status_payload = usage_status_payload
        self._resolve_chat_settings = resolve_chat_settings
        self._current_chat_settings = current_chat_settings
        self._default_model = default_model
        self._chat_models = chat_models
        self._run_fast = run_fast
        self._model_fast = model_fast
        self._read_options = read_options
        self._parse_permission_mode = parse_permission_mode
        self._codex_workdir = codex_workdir
        self._load_stored_activity = load_stored_activity
        self._parse_command = parse_command
        self._check_host_restart = check_host_restart
        self._session_available = session_available
        self._full_locked = full_locked
        self._message_ready_locked = message_ready_locked
        self._working_chats_locked = working_chats_locked
        self._held_by_question = held_by_question
        self._parse_chat_settings = parse_chat_settings
        self._parse_uploads = parse_uploads
        self._enqueue_message = enqueue_message
        self._new_turn = new_turn
        self._store_uploads = store_uploads
        self._redact = redact
        self._upload_dir = upload_dir
        self._start_next_queued = start_next_queued
        self._open_turn = open_turn
        self._record_background_start_failure = record_background_start_failure
        self._start_background_task = start_background_task
        self._context_fill_text = context_fill_text_fn
        self._plan_usage_text = plan_usage_text_fn
        self._model_rows = model_rows_fn
        self._child_turn_now = child_turn_now_fn

    def delete_chat(self, task_id: str, still_due: Callable[[str], bool] | None = None) -> tuple[str, str]:
        """Delete a finished chat with its files, Codex session and index entry; return (outcome, error text).

        The outcome is "deleted", "missing", "active" (it works or is still stopping) or "failed" (the chat stays listed).
        The retention pass gives `still_due`, which is asked under the lock; a chat that is no longer due stays ("active").
        """
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return "missing", "task not found"
            if task.get("status") in {"queued", "running"} or task_id in self._active_task_ids_locked():
                if task.get("status") == "cancelled":
                    # The stop is recorded, but the turn can still write until its runner is gone.
                    return "active", ("This chat is still stopping. Delete it once it has stopped. "
                                      "That can take until the other chats finish.")
                return "active", "Stop this task before deleting it."
            if still_due is not None and not still_due(task_id):
                return "active", "The chat is no longer due for deletion."
            task_dir = self._get_task_dir(task_id)
            try:
                if task_dir.exists():
                    self._shutil().rmtree(task_dir)
                self._shutil().rmtree(self._paths.attachments_root / task_id, ignore_errors=True)
            except OSError:
                # The chat stays listed so the user can retry instead of losing track of it.
                return "failed", "Could not delete the conversation files. Try again."
            self._state.tasks.pop(task_id, None)
            self._state.task_activity.pop(task_id, None)
            self._helper_tracker().clear(task_id)  # The runtime rows of the helpers of this chat go with its files.
            self._save_task_index()
            if self._task_waits_on_owner(task) or task.get("wait_notice_owed"):
                # A chat that no longer waits can still carry a scheduled run's stopped-early or question notice.
                self._dismiss_wait_notice_async(task_id)
            if self._queue_payload_locked(task_id):
                # Its waiting message went with the chat's files.
                self._state.message_queue[:] = [entry for entry in self._state.message_queue if entry["task_id"] != task_id]
                self._sync_message_queue()
            session_id = str(task.get("session_id") or "")
            self._clear_exchange_info_cache(task_id)
        try:
            self._state.live_codex.pause(task_id)
        except codex_host.HostError:
            self._state.live_codex.request_restart("a deleted chat could not unload")
        self._remove_session_files(session_id)
        return "deleted", ""

    def context_fill_text(self, usage: dict[str, Any] | None) -> str:
        """Say how full a chat is, from the token numbers of its last answer (token_usage), or that there are none."""
        if not usage:
            return "No answer yet"
        used, window = usage["last_tokens"], usage["context_window"]
        if not window:
            return f"{used:,} tokens"
        return f"{min(100, round(100 * used / window))}% full ({used:,} of {window:,} tokens)"

    def plan_usage_text(self) -> str:
        """Say what is left of the plan, with each reset, from the last usage read; without figures, the reason.

        Figures kept from before a running task (status "deferred") are marked as the last known ones.
        """
        usage = self._usage_status_payload()
        parts = []
        for key, name in USAGE_WINDOW_NAMES:
            if usage.get(f"{key}_percent"):
                reset = self.reset_text(usage.get(f"{key}_reset_at")) or usage.get(f"{key}_reset")
                parts.append(f"{name} {usage[f'{key}_percent']}% left" + (f", resets {reset}" if reset else ""))
        if not parts:
            return str(usage.get("error") or self._usage_unavailable())
        return ("Last known: " if usage.get("status") == "deferred" else "") + " · ".join(parts)

    @staticmethod
    def reset_text(reset_at: Any) -> str:
        """Return an ISO instant as "17:22 on 15 Nov 2026 UTC+02:00", or "" when it is missing or names no zone."""
        try:
            when = datetime.fromisoformat(str(reset_at or ""))
        except ValueError:
            return ""
        return f"{when:%H:%M} on {when.day} {when:%b %Y} {when:%Z}" if when.tzinfo else ""

    def model_rows(self, task: dict[str, Any], options: dict[str, Any]) -> list[tuple[str, str]]:
        """Return the card's rows on the model, the level and Fast that the chat's next message runs with."""
        settings = task.get("chat_settings") or DEFAULT_CHAT_SETTINGS
        try:
            execution = self._resolve_chat_settings(settings, options)
        except ValueError:
            # The saved choice breaks the model pin or names a level the model lacks: show it as it is saved.
            execution = self._current_chat_settings(settings)
        model = execution.get("model") or "default"
        model = self._default_model(options) if model == "default" else model
        labels = {entry.id: entry.label
                  for entry in (*RETIRED_CHAT_MODELS.values(), *CHAT_MODELS, *self._chat_models())}
        effort = str(execution.get("reasoning_effort") or "")
        fast = self._run_fast(execution.get("fast"), self._model_fast(model))
        return [("Model", labels.get(model, model)),
                ("Thinking time", EFFORT_NAMES.get(effort, effort.capitalize()) or "Default"),
                ("Fast", "Not available for this model" if fast is None else "On" if fast else "Off")]

    def status_card_rows(self, task: dict[str, Any]) -> list[tuple[str, str]]:
        """Return the label and value of each row of a chat's status card."""
        rows = [*self._model_rows(task, self._read_options()),
                ("Permissions", PERMISSION_NAMES[self._parse_permission_mode({}, task)]),
                ("This chat", self._context_fill_text(task.get("token_usage"))),
                ("Your plan", self._plan_usage_text()),
                ("Working folder", self._codex_workdir())]
        if self._paths.agents_path.is_file():
            rows.append(("Instructions", str(self._paths.agents_path)))
        return rows

    def stored_activity_payload(self, task_id: str, turn_id: str, after: int) -> dict[str, Any]:
        """The saved steps of a finished exchange after a sequence number, or an empty list when none were saved.

        "partial" holds the last words of an answer that was stopped before it was complete; without them it is absent.
        """
        stored = self._load_stored_activity(task_id, turn_id)
        if stored is None:
            return {"ok": True, "turn_id": turn_id, "seq": 0, "running": False, "total": 0, "steps": []}
        steps = [step for step in stored["steps"] if isinstance(step, dict) and int(step.get("seq") or 0) > after]
        payload = {
            "ok": True, "turn_id": str(stored.get("turn_id") or turn_id), "seq": int(stored.get("seq") or 0),
            "running": False, "total": len(stored["steps"]), "steps": steps,
        }
        partial = stored.get("partial")
        if isinstance(partial, str) and partial:
            payload["partial"] = partial
        return payload

    def child_turn_now(self, connection: Any, chat_id: str, child_id: str) -> str:
        """The turn this helper runs now, from the child map of the connection that owns it, or "" when it holds none.

        Only the host keeps such a map: it records the turn of each helper of each of its chats, and gives that map to the
        session of a shared exchange. A session on a process of its own owns its connection and is never attached, so it
        holds no map and its row's own notice is the source of the turn (stop_one_helper falls back to it).
        Call with the worker lock held: the map is read while that connection's reader updates it.
        """
        if isinstance(connection, codex_host.CodexHost):
            chat = connection.chats.get(chat_id)
            return str(chat.child_turns.get(child_id) or "") if chat is not None else ""
        return ""  # A session on a process of its own holds no child map.

    def stop_one_helper(self, task_id: str, child_id: str, revision: int) -> tuple[int, dict[str, Any]]:
        """Stop the turn one helper of one chat runs now, and return (status, body). Call with the worker lock held.

        Four things are checked under the lock: the chat, the connection of the helper (a process of its own generation
        that can still take a request), that the child is a helper of this chat, and that its turn is the one it runs.
        A successful dispatch is not a result: the helper shows Stopped only when Codex ends its turn as interrupted.
        """
        row = self._helper_tracker().run(task_id, child_id)
        if row is None:
            return 404, {"ok": False, "error": HELPER_STOP_MISSING}
        connection = row.connection
        if connection is None or getattr(connection, "generation", -1) < 0:
            # The connection writes to no process, so an interrupt could not go out and a retry could never work.
            return 409, {"ok": False, "error": HELPER_STOP_GONE}
        # The shared map is authoritative; a session on its own has no map and uses the row's notice.
        turn_id = self._child_turn_now(connection, task_id, child_id)
        if isinstance(connection, codex_host.CodexHost) and not turn_id:
            return 409, {"ok": False, "error": HELPER_STOP_IDLE}
        turn_id = turn_id or row.turn
        # The id of this one interrupt on the wire. The tracker holds it with the mark, so the reply still resolves after
        # the message that started the helper detached, and a late reply to an earlier press does not touch this one.
        request_id = f"{helper_activity.STOP_REQUEST}{uuid.uuid4().hex}"
        outcome = self._helper_tracker().ask_stop(task_id, child_id, revision, turn_id, request_id)
        if outcome != helper_activity.STOP_ASKED:
            return 409, {"ok": False, "error": HELPER_STOP_REFUSALS[outcome]}
        # The one-turn write of the connection that owns the helper: the shared host's own writer on its connection, and
        # the one-turn write of a session on a process of its own. The payload names this helper's thread and its turn
        # alone, and no other request has its id. When Codex refuses it, the row gets a retryable stop_error (snapshot).
        if not connection.interrupt_turn(child_id, turn_id, request_id):
            self._helper_tracker().end_stop(task_id, child_id)  # Nothing went out: the page may press again.
            return 502, {"ok": False, "error": HELPER_STOP_TRY_AGAIN, "retryable": True}
        return 200, {"ok": True, "task_id": task_id, "child_id": child_id, "status": helper_activity.STOPPING,
                     "request_id": request_id, "helpers": self._helper_tracker().snapshot(task_id)}

    def _clear_wait_notice_locked(self, task_id: str, task: dict[str, Any]) -> None:
        """Clear a chat's owed wait notice in memory and on disk, then dismiss the Home Assistant notice; lock held."""
        if not task.get("wait_notice_owed"):
            return
        task.pop("wait_notice_owed", None)
        try:
            task_dir = self._get_task_dir(task_id)
            task_dir.mkdir(parents=True, exist_ok=True)
            task_store.atomic_json_write(task_dir / "task.json", task)
            self._save_task_index()
        except OSError as exc:
            print(f"Could not save the cleared notice state for {task_id}: {self._redact(str(exc))}", flush=True)
        self._dismiss_wait_notice_async(task_id)

    def continue_task_request(self, task_id: str, field: str, *, waiting_only: bool = False) -> Response:
        """Add a message to a saved chat as a new exchange and start it.

        `choice` sends one of the answers the waiting question offered, by its
        position counted from 0, in place of typed text. `turn_id` names the
        question being answered: the request is refused once that question is no
        longer the one waiting, so a late answer cannot land on a newer question.
        A position means nothing without its question, so `choice` needs `turn_id`;
        typed text may come without it, as before. `command` ("compact" or "review")
        runs Codex's own command as the exchange; the text is what the person typed.
        The text may be empty when at least one valid file comes with it.
        `corrects_turn_id` marks the exchange as a correction of that message in this chat; the request is refused
        when the message is not in the chat.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": f"{field} must be non-empty text"}), 400
        choice = payload.get("choice")
        turn_id = payload.get("turn_id")
        # _parse_uploads below refuses attachments that are not valid files.
        if choice is None and (not isinstance(payload.get(field), str)
                               or not (payload[field].strip() or payload.get("attachments"))):
            return jsonify({"ok": False, "error": f"{field} must be non-empty text"}), 400
        if choice is not None and (isinstance(choice, bool) or not isinstance(choice, int)):
            return jsonify({"ok": False, "error": "choice must be the position of an offered choice, counted from 0"}), 400
        if turn_id is not None and not isinstance(turn_id, str):
            return jsonify({"ok": False, "error": "turn_id must be text"}), 400
        if choice is not None and not turn_id:
            return jsonify({"ok": False, "error": "choice needs the turn_id of the question it answers"}), 400
        try:
            command = self._parse_command(payload)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        corrects = payload.get("corrects_turn_id")
        if corrects is not None and (command is not None or choice is not None):
            return jsonify({"ok": False, "error": "A correction is sent as text, not as a command or a choice."}), 400
        message = "" if choice is not None else payload[field].strip()
        self._check_host_restart()
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if not task:
                return jsonify({"ok": False, "error": "task not found"}), 404
            if correction_stale(task, corrects):
                return jsonify({"ok": False, "error": CORRECTION_STALE_TURN}), 409
            waiting = task.get("status") == "waiting_for_input"
            if turn_id and (not waiting or task.get("current_turn_id") != turn_id):
                return jsonify({"ok": False, "error": QUESTION_NOT_WAITING}), 409
            if waiting_only and not waiting:
                return jsonify({"ok": False, "error": "task is not waiting for input"}), 409
            if choice is not None:
                choices = task.get("choices") or []
                if not 0 <= choice < len(choices):
                    return jsonify({"ok": False, "error": "choice is not one of the choices this question offers"}), 400
                message = choices[choice]
            working = task.get("status") not in CONTINUABLE_STATUSES
            held = bool(self._state.shared_handoff)
            if working and payload.get("queue") is not True and not held:
                return jsonify({"ok": False, "error": "task is still active"}), 409
            session_id = str(task.get("session_id") or "")
            # A new chat has no session in its first seconds; start_queued_message checks it when the message starts.
            if not working and (not session_id or not self._session_available(session_id)):
                return jsonify({"ok": False, "error": SESSION_UNAVAILABLE}), 409
            full = self._full_locked(task_id)
            # A handoff holds every send in the queue, whether or not the chat is free; a queued message waits while
            # the page is full or an older message waits for its session.
            wait = held or self._shared_blocked_locked(task_id) or (
                payload.get("queue") is True and (full or self._message_ready_locked()))
            if full and not wait:
                return jsonify({"ok": False, "error": "another task is already running", **self._working_chats_locked()}), 409
            # This holds for a direct request too, so nothing can change the chat ahead of its waiting message.
            # Only the answer to a question goes ahead of a message that the question holds.
            if any(entry["task_id"] == task_id and not self._held_by_question(entry) for entry in self._state.message_queue):
                return jsonify({"ok": False, "error": "This chat already has a message in the queue. Edit or remove it first."}), 409
            try:
                settings = self._parse_chat_settings(payload, task)
                permission_mode = self._parse_permission_mode(payload, task)
                options = self._read_options()
                if command == "review" and protected_policy.mode_settings(
                        permission_mode, str(options.get("codex_sandbox") or "workspace-write"))["sandbox"] == "read-only":
                    raise ValueError(REVIEW_READ_ONLY)
                execution = self._resolve_chat_settings(settings, options)
                uploads = self._parse_uploads(payload)
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            if wait:
                result = self._enqueue_message(
                    task_id, str(task.get("title") or ""), message, settings, uploads,
                    new_chat=False, answers_turn_id=turn_id or "", permission_mode=permission_mode,
                    sent_during_turn_id=str(task.get("current_turn_id") or "") if working else "", command=command,
                    corrects_turn_id=corrects or "",
                )
                status_code = result[1] if isinstance(result, tuple) else getattr(result, "status_code", 200)
                if status_code < 400:
                    # The owner handled the scheduled run's stopped-early or question notice by replying, even though
                    # the message waits in the queue; the notice goes with the reply, not with the send.
                    self._clear_wait_notice_locked(task_id, task)
                return result
            turn = self._new_turn(message)
            turn["permission_mode"] = permission_mode
            turn["execution_settings"] = execution
            if command:
                turn["command"] = command
            if corrects:
                # The new exchange is marked as the correction of that message; the original stays in the history.
                turn["corrects_turn_id"] = corrects
            self._state.active_task_runners.add(task_id)
            try:
                turn["prompt_attachments"] = self._store_uploads(task_id, turn["turn_id"], uploads)
            except Exception as exc:
                # The new exchange is not open yet, so a failure recorded now would replace the result of the one before it.
                print(f"Could not save the files attached to a message for {task_id}: {self._redact(str(exc))}", flush=True)
                self._shutil().rmtree(self._upload_dir(task_id, turn["turn_id"]), ignore_errors=True)
                self._state.active_task_runners.discard(task_id)
                self._start_next_queued()
                return jsonify({"ok": False, "task_id": task_id,
                                "error": "Could not save the attached files, so the message was not sent. Try again."}), 500
            try:
                self._open_turn(task_id, task, turn, settings)
            except Exception as exc:
                self._record_background_start_failure(task_id, exc)
                self._start_next_queued()  # The question no longer holds the chat's older message.
                return jsonify({"ok": False, "task_id": task_id, "error": "Could not save the new message"}), 500
            # The owner's message handled the scheduled run's stopped-early or question notice, so the notice
            # goes with it; the chat no longer carries it.
            self._clear_wait_notice_locked(task_id, task)
        try:
            reply = correction_input(task.get("turns"), corrects, message)
            self._start_background_task(task_id, str(task.get("prompt") or ""), session_id=session_id, reply=reply)
        except Exception as exc:
            self._record_background_start_failure(task_id, exc)
            self._start_next_queued()
            return jsonify({"ok": False, "task_id": task_id, "error": "Could not start the task worker"}), 500
        return jsonify({"ok": True, "task_id": task_id, "turn_id": turn["turn_id"], "status": "queued"})


SHARED_END_STATES = {"completed": "completed", "failed": "failed", "interrupted": "cancelled"}
# The page's words for its own turn when it lost sight of it (message_run.py, task_records.py); the host can still finish it.
LOST_TURN_SUMMARIES = (EXCHANGE_FAILED, EXCHANGE_UNCERTAIN, RESTART_SUMMARY)
SHARED_STEP_TYPES = {
    "agentMessage": "agent_message", "commandExecution": "command_execution", "fileChange": "file_change",
    "mcpToolCall": "mcp_tool_call", "webSearch": "web_search", "reasoning": "reasoning",
    "contextCompaction": "context_compaction",
}


class SharedChatTurns:
    """Keep a saved view of the host thread without changing the page runner's current exchange."""

    def __init__(self, state, store, allowed, load_params, tool_programs, step_from_item, redact, now, start_queue):
        self.state = state
        self.store = store
        self.allowed = allowed
        self.load_params = load_params
        self.tool_programs = tool_programs
        self.step_from_item = step_from_item
        self.redact = redact
        self.now = now
        self.start_queue = start_queue
        self.pending: set[str] = set()
        self.refresh_again: set[str] = set()
        self.retries: set[str] = set()
        self.observed: dict[str, tuple[remote_host.SharedHost, int, bool | str]] = {}
        self.joined: dict[tuple[str, str], list] = {}  # Input sent into another client's turn, not yet claimed.
        # MessageStop reads it here: a result event after a restart waits for the host's end of the turn.
        state.shared_chat_turns = self

    def _claim_joined(self, task_id, turn_id, items):
        """Claim the host's copy of a page message that joined another client's turn, so it is shown once."""
        sent = self.joined.get((task_id, turn_id))
        if not sent:
            return
        found = [item["id"] for item in items if isinstance(item, dict) and item.get("type") == "userMessage"
                 and isinstance(item.get("id"), str) and input_signature(item.get("content")) == sent]
        page = task_store.task_turns(self.state.tasks[task_id])
        record = next((turn for turn in page if turn.get("codex_turn_id") == turn_id
                       and turn.get("joined_remote_turn") and not turn.get("codex_input_id")), None)
        if found and record:
            record["codex_input_id"] = found[-1]
            try:
                self._save(task_id, turns=page)
                self.joined.pop((task_id, turn_id), None)
            except OSError:
                pass

    def _connection(self, task_id):
        task = self.state.tasks.get(task_id) or {}
        host = self.state.live_codex
        thread_id = task.get("session_id")
        if not thread_id or not isinstance(host, remote_host.SharedHost):
            return None, thread_id, False
        chat = host.chats.get(task_id)
        return host, thread_id, bool(host.running and chat and chat.live and chat.thread_id == thread_id)

    def open_locked(self, task_id):
        """Return enablement and subscription state, starting any work off the request thread."""
        possible = bool(self.state.tasks.get(task_id, {}).get("session_id") and self.allowed())
        if not possible:
            return False, False
        host, _, live = self._connection(task_id)
        seen = self.observed.get(task_id)
        task = self.state.tasks[task_id]
        if host and (not live or not seen or seen[:2] != (host, host.generation)
                     or task.get("shared_history_gap", True)
                     or len(task.get("shared_turns") or {}) != len(task.get("shared_history_ids") or [])):
            self._schedule_locked(task_id)
        return True, live

    def _schedule_locked(self, task_id):
        if task_id not in self.pending:
            self.pending.add(task_id)
            threading.Thread(target=self._refresh, args=(task_id,), daemon=True, name="shared-chat-read").start()

    def blocked_locked(self, task_id):
        if not isinstance(self.state.live_codex, remote_host.SharedHost):
            return False  # The page runs on its own process; a handoff holds the sends by itself.
        possible, live = self.open_locked(task_id)
        if not possible:
            return False
        host = self.state.live_codex
        seen = self.observed.get(task_id)
        blocked = not live or not seen or seen[:2] != (host, host.generation) or seen[2] is not False
        if blocked and any(entry["task_id"] == task_id for entry in self.state.message_queue):
            self._schedule_retry_locked(task_id)
        return blocked

    def _refresh(self, task_id):
        host = None
        generation = None
        try:
            with self.state.lock:
                host, thread_id, _ = self._connection(task_id)
            if not host or not self.allowed() or not host.join():
                return
            generation = host.generation
            host.follow(task_id, thread_id)
            host.wake(task_id, {**self.load_params(task_id), "threadId": thread_id}, self.tool_programs())
            with self.state.lock:
                before = self.observed.get(task_id)
            read = host._call("thread/read", {"threadId": thread_id, "includeTurns": False})
            status = (read.get("thread") or {}).get("status") or {}
            with self.state.lock:
                if not self._current(task_id, host, generation, thread_id):
                    return
                if self.observed.get(task_id) is before:
                    self.observed[task_id] = (host, generation, status.get("type") not in remote_host.QUIET_STATUS)
                observation = self.observed.get(task_id)
                coverage = self.state.tasks[task_id].get("shared_history_ids") or []
            turns = self._history(host, thread_id, set(coverage))
            with self.state.lock:
                if self._current(task_id, host, generation, thread_id):
                    self._merge_history(task_id, turns, coverage)
                    if self.observed.get(task_id) is observation:
                        active = next((turn["id"] for turn in reversed(turns) if turn.get("status") == "inProgress"), None)
                        if active:
                            self.observed[task_id] = (host, generation, active)
        except (codex_host.HostError, OSError, ValueError, TypeError, AttributeError):
            with self.state.lock:
                if host and self._current(task_id, host, generation, thread_id):
                    try:
                        self._save(task_id, shared_history_gap=True)
                    except OSError:
                        pass
        finally:
            with self.state.lock:
                self.pending.discard(task_id)
                if task_id in self.refresh_again:
                    self.refresh_again.discard(task_id)
                    self._schedule_locked(task_id)
                queued = any(entry["task_id"] == task_id for entry in self.state.message_queue)
                connection = self._connection(task_id)
                seen = self.observed.get(task_id)
                ready = (connection[2] and seen and seen[:2] == (connection[0], connection[0].generation)
                         and seen[2] is False)
                if queued and not ready:
                    self._schedule_retry_locked(task_id)
            if queued and ready:
                self.start_queue()

    def _schedule_retry_locked(self, task_id):
        if task_id not in self.retries:
            self.retries.add(task_id)
            timer = threading.Timer(5, self._retry_queued, args=(task_id,))
            timer.daemon = True
            timer.start()

    def _retry_queued(self, task_id):
        with self.state.lock:
            self.retries.discard(task_id)
            if not any(entry["task_id"] == task_id for entry in self.state.message_queue):
                return
            if self.blocked_locked(task_id):
                if self._connection(task_id)[0]:
                    self._schedule_locked(task_id)
                return
        self.start_queue()

    def _current(self, task_id, host, generation, thread_id):
        current, thread, _ = self._connection(task_id)
        return current is host and host.generation == generation and thread == thread_id and self.allowed()

    @staticmethod
    def _history(host, thread_id, covered):
        params = {"threadId": thread_id, "itemsView": "full", "limit": 50}
        turns, cursors, ids = [], set(), set()
        while True:
            page = host._call("thread/turns/list", params)
            entries = page.get("data")
            if not isinstance(entries, list):
                raise ValueError("Invalid turn history")
            for turn in entries:
                turn_id = turn.get("id")
                if not isinstance(turn_id, str) or not turn_id or turn_id in ids:
                    raise ValueError("Invalid turn identity in history")
                if turn_id in covered:
                    return list(reversed(turns))
                if not isinstance(turn.get("items"), list):
                    raise ValueError("Missing turn items in history")
                ids.add(turn_id)
                turns.append(turn)
            cursor = page.get("nextCursor")
            if cursor is None:
                if covered:
                    raise ValueError("Saved history is missing on the host")
                return list(reversed(turns))
            if not isinstance(cursor, str) or cursor in cursors or not entries:
                raise ValueError("Invalid turn history cursor")
            cursors.add(cursor)
            params["cursor"] = cursor

    def _save(self, task_id, **fields):
        task = self.state.tasks[task_id]
        if all(task.get(name) == value for name, value in fields.items()):
            return
        self.store.write_task(task_id, {**task, **fields})
        task.update(fields)

    def _merge_history(self, task_id, turns, coverage):
        for turn in turns:
            self._claim_joined(task_id, turn["id"], turn["items"])
        task = self.state.tasks[task_id]
        rows = copy.deepcopy(task.get("shared_turns") or {})
        page = task_store.task_turns(task)
        exact = {turn.get("codex_turn_id") for turn in page}
        old = [turn for turn in page if not turn.get("codex_turn_id")]
        matched = self._match_old_turns(old, turns, exact) if not coverage and old else set()
        exact.update(matched)
        history = []
        complete = list(coverage)
        for turn in turns:
            turn_id = turn["id"]
            imported = turn_id not in rows
            row = self._merge_row(rows, turn_id, turn.get("status"), turn["items"], history=True)
            for field, target in (("startedAt", "created_at"), ("completedAt", "completed_at")):
                stamp = turn.get(field)
                if isinstance(stamp, (float, int)) and 0 < stamp < 253402300799:
                    row[target] = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
            history.append(turn_id)
            if imported and turn_id not in exact:
                row["unattributed"] = bool(old)
            if len(complete) == len(coverage) + len(history) - 1 and turn.get("status") in SHARED_END_STATES:
                complete.append(turn_id)
        missing = set(rows) - set(coverage) - set(history)
        # Keep notices received ahead of this read, after the range the host returned.
        ordered = {turn_id: rows[turn_id] for turn_id in [*coverage, *history, *rows] if turn_id in rows}
        page_fields = {"turns": page, "history_incomplete": task.get("history_incomplete", "turns" not in task)} if matched else {}
        self._save(task_id, shared_turns=ordered, shared_history_ids=complete,
                   shared_history_gap=bool(missing), **page_fields)

    def _match_old_turns(self, old, turns, known):
        """Require a unique exact input and answer pair on both sides before binding an old page turn."""
        page_pairs = {}
        host_pairs = {}
        for turn in old:
            pair = (turn.get("message"), turn.get("summary"))
            if all(isinstance(value, str) and value for value in pair):
                page_pairs.setdefault(pair, []).append(turn)
        for turn in turns:
            if turn["id"] in known or turn.get("status") != "completed":
                continue
            inputs, answers = [], []
            for item in turn["items"]:
                if not isinstance(item, dict):
                    continue
                rendered = self._item(item, False) if item.get("type") in ("userMessage", "agentMessage") else None
                if rendered and "input" in rendered:
                    inputs.append((item.get("id"), rendered["input"]))
                if rendered and "answer" in rendered:
                    answers.append(rendered["answer"])
            if len(inputs) == len(answers) == 1 and isinstance(inputs[0][0], str):
                host_pairs.setdefault((inputs[0][1], answers[0]), []).append((turn["id"], inputs[0][0]))
        matched = set()
        for pair, records in page_pairs.items():
            candidates = host_pairs.get(pair, [])
            if len(records) == len(candidates) == 1:
                turn_id, item_id = candidates[0]
                records[0].update(codex_turn_id=turn_id, codex_input_id=item_id)
                matched.add(turn_id)
        return matched

    def _merge_row(self, rows, turn_id, status, items, *, history=False, started=False):
        row = rows.setdefault(turn_id, {"turn_id": uuid.uuid4().hex, "status": "running",
                                        "created_at": self.now(), "items": {}})
        if row["status"] == "running" and status in SHARED_END_STATES:
            row.update(status=SHARED_END_STATES[status], completed_at=self.now())
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                continue
            previous = row["items"].get(item_id)
            if previous and (previous["done"] and started
                             or history and (previous["done"] or status == "inProgress")):
                continue
            rendered = self._item(item, started)
            if rendered:
                entry = {**rendered, "done": not started and item.get("status") != "inProgress"}
                if previous != entry and "step" in entry:
                    row["steps_version"] = row.get("steps_version", 0) + 1
                row["items"][item_id] = entry
        if history:
            saved = row["items"]
            order = [item["id"] for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)]
            row["items"] = {item_id: saved[item_id] for item_id in (*order, *saved) if item_id in saved}
        return row

    def _item(self, item, started):
        kind = item.get("type")
        if kind == "userMessage":
            text = "\n".join(part["text"] for part in item.get("content") or []
                             if isinstance(part, dict) and part.get("type") == "text"
                             and isinstance(part.get("text"), str))
            return {"input": self.redact(text)} if text else None
        if kind == "agentMessage" and item.get("phase") != "commentary":
            text = item.get("text")
            return {"answer": self.redact(text)} if isinstance(text, str) and text else None
        if kind not in SHARED_STEP_TYPES:
            return None
        mapped = {**item, "type": SHARED_STEP_TYPES[kind], "aggregated_output": item.get("aggregatedOutput"),
                  "exit_code": item.get("exitCode")}
        if started or item.get("status") == "inProgress":
            mapped["status"] = "in_progress"
        if kind == "reasoning":
            mapped["text"] = "\n".join(part for part in item.get("summary") or [] if isinstance(part, str))
        if kind == "fileChange":
            mapped["changes"] = [{**change, "kind": (change["kind"] or {}).get("type", "update")
                                  if isinstance(change.get("kind"), dict) else change.get("kind", "update")}
                                 for change in item.get("changes") or [] if isinstance(change, dict)]
        step = self.step_from_item(self._mask(mapped))
        return {"step": step} if step else None

    def _mask(self, value, passwords=TEXT_PASSWORD_RE):
        """Mask a step's texts as the page's own events are masked, the value after a password label included."""
        if isinstance(value, str):
            return passwords.sub(r"\1[redacted]", self.redact(value))
        if isinstance(value, dict):
            return {key: self._mask(part, COMMAND_PASSWORD_RE if key == "command" else passwords)
                    for key, part in value.items()}
        return [self._mask(part, passwords) for part in value] if isinstance(value, list) else value

    def notice(self, host, task_id, method, params, session=None):
        turn = params.get("turn") or {}
        turn_id = params.get("turnId") or turn.get("id")
        if not isinstance(turn_id, str) or not turn_id or not self.allowed():
            return
        task = self.state.tasks.get(task_id)
        if not task or task.get("session_id") != params.get("threadId"):
            return
        if (method == "turn/started" and getattr(session, "_turn_method", None) == COMPACT_REQUEST
                and session.turn_id in ("", turn_id)):
            self.identify(task_id, {"id": turn_id}, None)  # The reply to a compact names no turn; this notice does.
        rows = copy.deepcopy(task.get("shared_turns") or {})
        was_active = self.observed.get(task_id)
        was_ended = (rows.get(turn_id) or {}).get("status") in SHARED_END_STATES.values()
        if not was_ended and (method == "turn/started" or method.startswith("item/") and turn_id not in rows):
            self.observed[task_id] = (host, host.generation, turn_id)
        items = [params.get("item") or {}] if method.startswith("item/") else turn.get("items") or []
        status = turn.get("status")
        self._claim_joined(task_id, turn_id, items)
        if session is not None and session.turn_params.get("input"):
            sent = input_signature(session.turn_params["input"])
            # A page prompt can contain worker instructions. Render its saved user text for an uncertain copy.
            candidates = getattr(session, "shared_input_matches", {})
            matched = candidates.setdefault(turn_id, set())
            matched.update(item["id"] for item in items if isinstance(item, dict)
                           and item.get("type") == "userMessage" and isinstance(item.get("id"), str)
                           and input_signature(item.get("content")) == sent)
            session.shared_input_matches = candidates
            page = task_store.task_turns(task)
            current = next((record for record in page if record["turn_id"] == task.get("current_turn_id")), None)
            if current is not None:
                items = [{**item, "content": [{"type": "text", "text": current.get("message", "")}]}
                         if isinstance(item, dict) and item.get("id") in matched else item for item in items]
                # Claimed at once: the start reply names no items, and a running turn must not show its message twice.
                if current.get("codex_turn_id") == turn_id and len(matched) == 1:
                    current.setdefault("codex_input_id", next(iter(matched)))
                    try:
                        self._save(task_id, turns=page)
                    except OSError:
                        pass
        self._merge_row(rows, turn_id, status, items, started=method == "item/started")
        try:
            self._save(task_id, shared_turns=rows)
        except OSError:
            pass
        if method == "turn/completed" and not was_ended and (
            not was_active or was_active[2] in (turn_id, True)
        ):
            # Confirm the thread's status off the reader, including a new turn that raced this completion.
            self.observed[task_id] = (host, host.generation, True)
            if task_id in self.pending:
                self.refresh_again.add(task_id)
            else:
                self._schedule_locked(task_id)

    def identify(self, task_id, turn, sent_input, joined=False):
        with self.state.lock:
            task = self.state.tasks.get(task_id)
            if not task or not isinstance(turn.get("id"), str):
                return joined
            page = task_store.task_turns(task)
            for record in page:
                if record["turn_id"] == task.get("current_turn_id"):
                    record["codex_turn_id"] = turn["id"]
                    signature = input_signature(sent_input)
                    inputs = [item for item in turn.get("items") or [] if isinstance(item, dict)
                              and item.get("type") == "userMessage" and isinstance(item.get("id"), str)]
                    matches = [item for item in inputs if signature and input_signature(item.get("content")) == signature]
                    if len(matches) == 1:
                        record["codex_input_id"] = matches[0]["id"]
                        joined = joined or matches[0] is not inputs[0]
                    if joined:
                        record["joined_remote_turn"] = True
                        if not record.get("codex_input_id"):
                            self.joined[(task_id, turn["id"])] = signature
                    try:
                        self._save(task_id, turns=page)
                    except OSError:
                        pass
                    return joined
            return joined

    @staticmethod
    def _steps(row):
        return [{**step, "seq": index, "index": index} for index, step in enumerate(
            (item["step"] for item in row["items"].values() if "step" in item), 1)]

    def activity(self, task, turn_id, after):
        for row in (task.get("shared_turns") or {}).values():
            if row["turn_id"] == turn_id:
                steps = self._steps(row)
                return {"ok": True, "turn_id": turn_id, "seq": len(steps), "total": len(steps),
                        "running": row["status"] == "running", "steps": [step for step in steps if step["seq"] > after]}
        return None

    @staticmethod
    def _host_answer(owned, row):
        """The result of a page turn that the page lost and the host completed with an answer, or None."""
        answers = [item["answer"] for item in row["items"].values() if "answer" in item]
        if not answers or row["status"] != "completed" or owned.get("status") != "failed" or (
                owned.get("joined_remote_turn") or owned.get("summary") not in LOST_TURN_SUMMARIES):
            return None
        return {"status": "completed", "summary": "\n\n".join(answers), "details": "", "error": "",
                "completed_at": row.get("completed_at")}

    def lost_turn_locked(self, task_id, turn_id):
        """Say how a page turn that a restart cut off stands on the host: (ended, working, answer).

        ended: nothing more comes, because the saved history holds the turn's end or the page may not ask the host.
        working: the host is connected and runs the turn. answer: the result the chat shows for it, or None.
        A turn that has not ended is read again off this thread (open_locked). Call with the worker lock held.
        """
        task = self.state.tasks[task_id]
        owned = next((turn for turn in task.get("turns") or [] if turn.get("turn_id") == turn_id), {})
        codex_id = owned.get("codex_turn_id")
        row = (task.get("shared_turns") or {}).get(codex_id)
        answer = self._host_answer(owned, row) if row else None
        if not codex_id or codex_id in (task.get("shared_history_ids") or []):
            return True, False, answer
        possible, live = self.open_locked(task_id)
        return not possible, bool(live and row and row["status"] == "running"), answer

    def view(self, task, page):
        rows = task.get("shared_turns") or {}
        if not rows:
            return page
        # Insert host-only turns between the page turns whose identities are known.
        remaining = {turn["codex_turn_id"]: turn for turn in page if turn.get("codex_turn_id")}
        result = []
        page_index = 0
        for turn_id, row in rows.items():
            owned = remaining.get(turn_id)
            inputs = [{"id": item_id, "text": item["input"]} for item_id, item in row["items"].items()
                      if "input" in item and (not owned or item_id != owned.get("codex_input_id"))]
            answers = [item["answer"] for item in row["items"].values() if "answer" in item]
            if owned:
                while page_index < len(page):
                    current = page[page_index]
                    page_index += 1
                    result.append(current)
                    if current is owned:
                        break
                if not owned.get("joined_remote_turn"):
                    steered_texts = [self.redact(correction_input(page, r.get("corrects_turn_id"),
                                                                  str(r.get("text") or "")).strip())
                                     for r in task_store.steer_records(owned) if r.get("state") == STEER_DELIVERED]
                    if steered_texts:
                        filtered = []
                        for item in inputs:
                            text = item["text"].strip()
                            if text in steered_texts:
                                steered_texts.remove(text)
                            else:
                                filtered.append(item)
                        inputs = filtered
                    owned["shared_inputs"] = inputs
                    answer = self._host_answer(owned, row)
                    if answer and owned.get(RESTART_RESULT) == RESULT_FAILED:
                        # An automation was told that this turn failed, so it stays failed; the late answer is kept below it.
                        owned["details"] = answer["summary"]
                    elif answer:
                        # The page lost its connection or restarted, and the host finished the turn: show that answer.
                        owned.update(answer)
                    continue
                result.remove(owned)
                if owned.get("message"):
                    inputs.append({"id": owned["turn_id"], "text": owned["message"]})
            while page_index < len(page) and not page[page_index].get("codex_turn_id") and (
                page[page_index].get("created_at") or ""
            ) <= row["created_at"]:
                result.append(page[page_index])
                page_index += 1
            result.append({
                "turn_id": row["turn_id"], "status": row["status"], "message": "",
                "shared_source": "unattributed" if row.get("unattributed") else "remote",
                "shared_inputs": inputs, "summary": "\n\n".join(answers),
                "created_at": row["created_at"], "started_at": row["created_at"],
                "completed_at": row.get("completed_at"), "shared_steps": len(self._steps(row)),
                "shared_steps_version": row.get("steps_version", 0),
            })
        # Page-only turns are still shown even when the host cannot supply them.
        return [*result, *page[page_index:]]
