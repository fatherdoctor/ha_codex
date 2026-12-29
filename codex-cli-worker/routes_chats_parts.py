"""Non-route helpers for chat deletion, status-card rows, stored activity, helper stop, and continue/reply.

This module never imports server: ChatRoutesParts receives small reader functions that read the worker's names at
the moment of the call, so a test that replaces a name on server reaches this code too. State, locks, and constants
stay in server.py.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Callable

from flask import Response, jsonify, request

import codex_host
import helper_activity
import policy as protected_policy


class ChatRoutesParts:
    """Helpers shared by the chat, file, helper-stop, and queue routes."""

    def __init__(
        self,
        *,
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        active_task_runners: Callable[[], set[str]],
        message_queue: Callable[[], list[dict[str, Any]]],
        task_activity: Callable[[], dict[str, dict[str, Any]]],
        helper_tracker: Callable[[], Any],
        live_codex: Callable[[], Any],
        shared_handoff: Callable[[], str],
        attachments_root: Callable[[], Path],
        agents_path: Callable[[], Path],
        default_chat_settings: Callable[[], dict[str, Any]],
        continuable_statuses: Callable[[], frozenset[str]],
        retired_chat_models: Callable[[], dict[str, Any]],
        chat_models_const: Callable[[], tuple[Any, ...]],
        permission_names: Callable[[], dict[str, str]],
        effort_names: Callable[[], dict[str, str]],
        usage_window_names: Callable[[], tuple[tuple[str, str], ...]],
        usage_unavailable: Callable[[], str],
        question_not_waiting: Callable[[], str],
        session_unavailable: Callable[[], str],
        review_read_only: Callable[[], str],
        helper_stop_missing: Callable[[], str],
        helper_stop_idle: Callable[[], str],
        helper_stop_gone: Callable[[], str],
        helper_stop_refusals: Callable[[], dict[str, str]],
        helper_stop_try_again: Callable[[], str],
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
        self._tasks = tasks
        self._lock = lock
        self._active_task_runners = active_task_runners
        self._message_queue = message_queue
        self._task_activity = task_activity
        self._helper_tracker = helper_tracker
        self._live_codex = live_codex
        self._shared_handoff = shared_handoff
        self._attachments_root = attachments_root
        self._agents_path = agents_path
        self._default_chat_settings = default_chat_settings
        self._continuable_statuses = continuable_statuses
        self._retired_chat_models = retired_chat_models
        self._chat_models_const = chat_models_const
        self._permission_names = permission_names
        self._effort_names = effort_names
        self._usage_window_names = usage_window_names
        self._usage_unavailable = usage_unavailable
        self._question_not_waiting = question_not_waiting
        self._session_unavailable = session_unavailable
        self._review_read_only = review_read_only
        self._helper_stop_missing = helper_stop_missing
        self._helper_stop_idle = helper_stop_idle
        self._helper_stop_gone = helper_stop_gone
        self._helper_stop_refusals = helper_stop_refusals
        self._helper_stop_try_again = helper_stop_try_again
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

        The outcome is "deleted", "missing", "active" (stop it first) or "failed" (the chat stays listed).
        The retention pass gives `still_due`, which is asked under the lock; a chat that is no longer due stays ("active").
        """
        with self._lock():
            task = self._tasks().get(task_id)
            if task is None:
                return "missing", "task not found"
            if task.get("status") in {"queued", "running"} or task_id in self._active_task_ids_locked():
                return "active", "Stop this task before deleting it."
            if still_due is not None and not still_due(task_id):
                return "active", "The chat is no longer due for deletion."
            task_dir = self._get_task_dir(task_id)
            try:
                if task_dir.exists():
                    self._shutil().rmtree(task_dir)
                self._shutil().rmtree(self._attachments_root() / task_id, ignore_errors=True)
            except OSError:
                # The chat stays listed so the user can retry instead of losing track of it.
                return "failed", "Could not delete the conversation files. Try again."
            self._tasks().pop(task_id, None)
            self._task_activity().pop(task_id, None)
            self._helper_tracker().clear(task_id)  # The runtime rows of the helpers of this chat go with its files.
            self._save_task_index()
            if self._task_waits_on_owner(task):
                self._dismiss_wait_notice_async(task_id)
            if self._queue_payload_locked(task_id):
                # Its waiting message went with the chat's files.
                self._message_queue()[:] = [entry for entry in self._message_queue() if entry["task_id"] != task_id]
                self._sync_message_queue()
            session_id = str(task.get("session_id") or "")
            self._clear_exchange_info_cache(task_id)
        try:
            self._live_codex().pause(task_id)
        except codex_host.HostError:
            self._live_codex().request_restart("a deleted chat could not unload")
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
        """Say what is left of the plan, with each reset, from the last usage read; without figures, the reason."""
        usage = self._usage_status_payload()
        parts = []
        for key, name in self._usage_window_names():
            if usage.get(f"{key}_percent"):
                reset = usage.get(f"{key}_reset")
                parts.append(f"{name} {usage[f'{key}_percent']}% left" + (f", resets {reset}" if reset else ""))
        return " · ".join(parts) or str(usage.get("error") or self._usage_unavailable())

    def model_rows(self, task: dict[str, Any], options: dict[str, Any]) -> list[tuple[str, str]]:
        """Return the card's rows on the model, the level and Fast that the chat's next message runs with."""
        settings = task.get("chat_settings") or self._default_chat_settings()
        try:
            execution = self._resolve_chat_settings(settings, options)
        except ValueError:
            # The saved choice breaks the model pin or names a level the model lacks: show it as it is saved.
            execution = self._current_chat_settings(settings)
        model = execution.get("model") or "default"
        model = self._default_model(options) if model == "default" else model
        labels = {entry.id: entry.label
                  for entry in (*self._retired_chat_models().values(), *self._chat_models_const(), *self._chat_models())}
        effort = str(execution.get("reasoning_effort") or "")
        fast = self._run_fast(execution.get("fast"), self._model_fast(model))
        return [("Model", labels.get(model, model)),
                ("Thinking time", self._effort_names().get(effort, effort.capitalize()) or "Default"),
                ("Fast", "Not available for this model" if fast is None else "On" if fast else "Off")]

    def status_card_rows(self, task: dict[str, Any]) -> list[tuple[str, str]]:
        """Return the label and value of each row of a chat's status card."""
        rows = [*self._model_rows(task, self._read_options()),
                ("Permissions", self._permission_names()[self._parse_permission_mode({}, task)]),
                ("This chat", self._context_fill_text(task.get("token_usage"))),
                ("Your plan", self._plan_usage_text()),
                ("Working folder", self._codex_workdir())]
        if self._agents_path().is_file():
            rows.append(("Instructions", str(self._agents_path())))
        return rows

    def stored_activity_payload(self, task_id: str, turn_id: str, after: int) -> dict[str, Any]:
        """The saved steps of a finished exchange after a sequence number, or an empty list when none were saved."""
        stored = self._load_stored_activity(task_id, turn_id)
        if stored is None:
            return {"ok": True, "turn_id": turn_id, "seq": 0, "running": False, "total": 0, "steps": []}
        steps = [step for step in stored["steps"] if isinstance(step, dict) and int(step.get("seq") or 0) > after]
        return {
            "ok": True, "turn_id": str(stored.get("turn_id") or turn_id), "seq": int(stored.get("seq") or 0),
            "running": False, "total": len(stored["steps"]), "steps": steps,
        }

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
            return 404, {"ok": False, "error": self._helper_stop_missing()}
        connection = row.connection
        if connection is None or getattr(connection, "generation", -1) < 0:
            # The connection writes to no process, so an interrupt could not go out and a retry could never work.
            return 409, {"ok": False, "error": self._helper_stop_gone()}
        # The shared map is authoritative; a session on its own has no map and uses the row's notice.
        turn_id = self._child_turn_now(connection, task_id, child_id)
        if isinstance(connection, codex_host.CodexHost) and not turn_id:
            return 409, {"ok": False, "error": self._helper_stop_idle()}
        turn_id = turn_id or row.turn
        # The id of this one interrupt on the wire. The tracker holds it with the mark, so the reply still resolves after
        # the message that started the helper detached, and a late reply to an earlier press does not touch this one.
        request_id = f"{helper_activity.STOP_REQUEST}{uuid.uuid4().hex}"
        outcome = self._helper_tracker().ask_stop(task_id, child_id, revision, turn_id, request_id)
        if outcome != helper_activity.STOP_ASKED:
            return 409, {"ok": False, "error": self._helper_stop_refusals()[outcome]}
        # The one-turn write of the connection that owns the helper: the shared host's own writer on its connection, and
        # the one-turn write of a session on a process of its own. The payload names this helper's thread and its turn
        # alone, and no other request has its id. When Codex refuses it, the row gets a retryable stop_error (snapshot).
        if not connection.interrupt_turn(child_id, turn_id, request_id):
            self._helper_tracker().end_stop(task_id, child_id)  # Nothing went out: the page may press again.
            return 502, {"ok": False, "error": self._helper_stop_try_again(), "retryable": True}
        return 200, {"ok": True, "task_id": task_id, "child_id": child_id, "status": helper_activity.STOPPING,
                     "request_id": request_id, "helpers": self._helper_tracker().snapshot(task_id)}

    def continue_task_request(self, task_id: str, field: str, *, waiting_only: bool = False) -> Response:
        """Add a message to a saved chat as a new exchange and start it.

        `choice` sends one of the answers the waiting question offered, by its
        position counted from 0, in place of typed text. `turn_id` names the
        question being answered: the request is refused once that question is no
        longer the one waiting, so a late answer cannot land on a newer question.
        A position means nothing without its question, so `choice` needs `turn_id`;
        typed text may come without it, as before. `command` ("compact" or "review")
        runs Codex's own command as the exchange; the text is what the person typed.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": f"{field} must be non-empty text"}), 400
        choice = payload.get("choice")
        turn_id = payload.get("turn_id")
        if choice is None and (not isinstance(payload.get(field), str) or not payload[field].strip()):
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
        message = "" if choice is not None else payload[field].strip()
        self._check_host_restart()
        with self._lock():
            task = self._tasks().get(task_id)
            if not task:
                return jsonify({"ok": False, "error": "task not found"}), 404
            waiting = task.get("status") == "waiting_for_input"
            if turn_id and (not waiting or task.get("current_turn_id") != turn_id):
                return jsonify({"ok": False, "error": self._question_not_waiting()}), 409
            if waiting_only and not waiting:
                return jsonify({"ok": False, "error": "task is not waiting for input"}), 409
            if choice is not None:
                choices = task.get("choices") or []
                if not 0 <= choice < len(choices):
                    return jsonify({"ok": False, "error": "choice is not one of the choices this question offers"}), 400
                message = choices[choice]
            working = task.get("status") not in self._continuable_statuses()
            held = bool(self._shared_handoff())
            if working and payload.get("queue") is not True and not held:
                return jsonify({"ok": False, "error": "task is still active"}), 409
            session_id = str(task.get("session_id") or "")
            # A new chat has no session in its first seconds; start_queued_message checks it when the message starts.
            if not working and (not session_id or not self._session_available(session_id)):
                return jsonify({"ok": False, "error": self._session_unavailable()}), 409
            full = self._full_locked(task_id)
            # A handoff holds every send in the queue, whether or not the chat is free; a queued message waits while
            # the page is full or an older message waits for its session.
            wait = held or (payload.get("queue") is True and (full or self._message_ready_locked()))
            if full and not wait:
                return jsonify({"ok": False, "error": "another task is already running", **self._working_chats_locked()}), 409
            # This holds for a direct request too, so nothing can change the chat ahead of its waiting message.
            # Only the answer to a question goes ahead of a message that the question holds.
            if any(entry["task_id"] == task_id and not self._held_by_question(entry) for entry in self._message_queue()):
                return jsonify({"ok": False, "error": "This chat already has a message in the queue. Edit or remove it first."}), 409
            try:
                settings = self._parse_chat_settings(payload, task)
                permission_mode = self._parse_permission_mode(payload, task)
                options = self._read_options()
                if command == "review" and protected_policy.mode_settings(
                        permission_mode, str(options.get("codex_sandbox") or "workspace-write"))["sandbox"] == "read-only":
                    raise ValueError(self._review_read_only())
                execution = self._resolve_chat_settings(settings, options)
                uploads = self._parse_uploads(payload)
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            if wait:
                return self._enqueue_message(
                    task_id, str(task.get("title") or ""), message, settings, uploads,
                    new_chat=False, answers_turn_id=turn_id or "", permission_mode=permission_mode,
                    sent_during_turn_id=str(task.get("current_turn_id") or "") if working else "", command=command,
                )
            turn = self._new_turn(message)
            turn["permission_mode"] = permission_mode
            turn["execution_settings"] = execution
            if command:
                turn["command"] = command
            self._active_task_runners().add(task_id)
            try:
                turn["prompt_attachments"] = self._store_uploads(task_id, turn["turn_id"], uploads)
            except Exception as exc:
                # The new exchange is not open yet, so a failure recorded now would replace the result of the one before it.
                print(f"Could not save the files attached to a message for {task_id}: {self._redact(str(exc))}", flush=True)
                self._shutil().rmtree(self._upload_dir(task_id, turn["turn_id"]), ignore_errors=True)
                self._active_task_runners().discard(task_id)
                self._start_next_queued()
                return jsonify({"ok": False, "task_id": task_id,
                                "error": "Could not save the attached files, so the message was not sent. Try again."}), 500
            try:
                self._open_turn(task_id, task, turn, settings)
            except Exception as exc:
                self._record_background_start_failure(task_id, exc)
                self._start_next_queued()  # The question no longer holds the chat's older message.
                return jsonify({"ok": False, "task_id": task_id, "error": "Could not save the new message"}), 500
        try:
            self._start_background_task(task_id, str(task.get("prompt") or ""), session_id=session_id, reply=message)
        except Exception as exc:
            self._record_background_start_failure(task_id, exc)
            self._start_next_queued()
            return jsonify({"ok": False, "task_id": task_id, "error": "Could not start the task worker"}), 500
        return jsonify({"ok": True, "task_id": task_id, "turn_id": turn["turn_id"], "status": "queued"})
