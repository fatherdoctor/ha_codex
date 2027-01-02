"""Chat, task, file, share, helper-stop, approval, and queue routes.

This module never imports server: ChatRoutes receives small reader functions that read the worker's names at the
moment of the call, so a test that replaces a name on server reaches this code too. Flask app, state, locks, and
constants stay in server.py.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from flask import Response, jsonify, request, send_file

import policy as protected_policy
import remote_host
import task_store
import worker_constants
from message_queue import (
    STEER_ALREADY_DELIVERING, STEER_DELIVERED, STEER_RESERVED, STEER_UNCONFIRMED, STEER_UNCONFIRMED_EDIT,
)
from worker_constants import (
    ATTACHMENT_ID_RE, ATTACHMENT_REMOVED_MESSAGE, DEFAULT_CHAT_SETTINGS, DELETE_STATUS_CODES,
    IN_QUEUE_STATUS, LOG_TAIL_BYTES, MODE_NOT_APPLIED, MODE_WAITS_FOR_HOST, NOTHING_TO_SHORTEN,
    TASK_ID_RE, TASK_ORDERS, TASK_STATUSES,
)
from worker_state import WorkerPaths, WorkerState

# Beside the stored queue: {submission_id: {"task_id", "content"}}, the oldest first. It outlives a restart.
NEW_CHAT_SENDS_NAME = "new_chat_sends.json"
NEW_CHAT_SENDS_KEPT = 500
SUBMISSION_ID_MAX = 200


class ChatRoutes:
    """Chat, task, file, share, helper-stop, approval, and queue HTTP views."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        shared_turns: Any,
        require_auth: Callable[[], Callable[..., Any]],
        helper_tracker: Callable[[], Any],
        share_max_lines: Callable[[], int],
        decisions: Callable[[], Any],
        approval_gone: Callable[[], str],
        os_module: Callable[[], Any],
        shutil_module: Callable[[], Any],
        time_module: Callable[[], Any],
        reap_approval_process: Callable[[Any], bool],
        terminate_and_reap_process: Callable[[Any], bool],
        retention_context: Callable[[], dict[str, Any]],
        is_ingress_request: Callable[[], bool],
        task_payload: Callable[..., dict[str, Any]],
        working_chats_locked: Callable[[], dict[str, Any]],
        queue_payload_locked: Callable[..., list[dict[str, Any]]],
        read_options: Callable[[], dict[str, Any]],
        model_pin: Callable[[dict[str, Any]], str | None],
        resolve_chat_settings: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        default_model: Callable[[dict[str, Any]], str],
        default_effort: Callable[[dict[str, Any], str, tuple[str, ...]], str],
        chat_models: Callable[[], list[Any]],
        model_efforts: Callable[[str], tuple[str, ...]],
        model_fast: Callable[[str], Any],
        live_models: Callable[[], Any],
        backup_retention_days: Callable[[dict[str, Any]], int],
        new_chat_settings: Callable[[dict[str, Any]], dict[str, Any] | None],
        new_chat_permission_mode: Callable[[], str],
        parse_chat_settings: Callable[..., dict[str, Any]],
        parse_permission_mode: Callable[..., str],
        remember_chat_settings: Callable[[dict[str, Any] | None, str | None], None],
        active_task_ids_locked: Callable[[], set[str]],
        turn_policy: Callable[[str, dict[str, str]], dict[str, Any]],
        thread_load_params: Callable[[dict[str, str]], dict[str, Any]],
        get_task_dir: Callable[[str], Path],
        save_task_index: Callable[[], None],
        save_task_fields: Callable[..., tuple[dict[str, Any] | None, str]],
        normalize_title: Callable[[Any], str],
        delete_chat: Callable[..., tuple[str, str]],
        parse_command: Callable[[dict[str, Any]], str | None],
        parse_uploads: Callable[[dict[str, Any]], list[tuple[Any, bytes]]],
        new_turn: Callable[[str], dict[str, Any]],
        check_host_restart: Callable[[], None],
        full_locked: Callable[..., bool],
        message_ready_locked: Callable[[], bool],
        enqueue_message: Callable[..., tuple[Response, int]],
        store_uploads: Callable[[str, str, list[tuple[Any, bytes]]], list[dict[str, Any]]],
        redact: Callable[[str], str],
        upload_dir: Callable[[str, str], Path],
        start_next_queued: Callable[..., None],
        open_task: Callable[[str, str, str, dict[str, Any], dict[str, Any]], None],
        start_background_task: Callable[..., Any],
        record_background_start_failure: Callable[[str, Exception], None],
        chat_files: Callable[[str], list[dict[str, Any]]],
        status_card_rows: Callable[[dict[str, Any]], list[tuple[str, str]]],
        open_chat_file: Callable[[str, str], tuple[Any, str] | None],
        activity_payload_locked: Callable[[dict[str, Any], int], dict[str, Any]],
        stored_activity_payload: Callable[[str, str, int], dict[str, Any]],
        public_activity_step: Callable[[dict[str, Any]], dict[str, Any]],
        load_stored_activity: Callable[[str, str], dict[str, Any] | None],
        share_redact: Callable[[str], str],
        share_transcript: Callable[[str, list[dict[str, Any]], dict[str, list[dict[str, Any]]]], str],
        find_attachment: Callable[[dict[str, Any], str], dict[str, Any] | None],
        find_queued_attachment: Callable[[str, str], dict[str, Any] | None],
        attachment_base: Callable[[str, dict[str, Any]], Path],
        sniff_image: Callable[[bytes], tuple[str, str] | None],
        file_hash: Callable[[Path], str],
        request_task_cancellation: Callable[[str], tuple[bool, Any, str]],
        take_back_messages: Callable[[str], tuple[str, list[str]]],
        drop_credential_backups: Callable[[Path], None],
        get_run_dir: Callable[[str], Path],
        write_task_log: Callable[[str, str, str], None],
        publish_cancelled_task_outcome: Callable[[str, int | None], None],
        stop_one_helper: Callable[[str, str, int], tuple[int, dict[str, Any]]],
        ingress_admin: Callable[..., tuple[dict[str, str] | None, str]],
        continue_task_request: Callable[..., Response],
        utc_now: Callable[[], str],
        save_message_queue: Callable[[], None],
        discard_queued_files: Callable[[dict[str, Any]], None],
        steer_submission: Callable[[str], Response],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._shared_turns = shared_turns
        self._require_auth = require_auth
        self._helper_tracker = helper_tracker
        self._share_max_lines = share_max_lines
        self._decisions = decisions
        self._approval_gone = approval_gone
        self._os = os_module
        self._shutil = shutil_module
        self._time = time_module
        self._reap_approval_process = reap_approval_process
        self._terminate_and_reap_process = terminate_and_reap_process
        self._retention_context = retention_context
        self._is_ingress_request = is_ingress_request
        self._task_payload = task_payload
        self._working_chats_locked = working_chats_locked
        self._queue_payload_locked = queue_payload_locked
        self._read_options = read_options
        self._model_pin = model_pin
        self._resolve_chat_settings = resolve_chat_settings
        self._default_model = default_model
        self._default_effort = default_effort
        self._chat_models = chat_models
        self._model_efforts = model_efforts
        self._model_fast = model_fast
        self._live_models = live_models
        self._backup_retention_days = backup_retention_days
        self._new_chat_settings = new_chat_settings
        self._new_chat_permission_mode = new_chat_permission_mode
        self._parse_chat_settings = parse_chat_settings
        self._parse_permission_mode = parse_permission_mode
        self._remember_chat_settings = remember_chat_settings
        self._active_task_ids_locked = active_task_ids_locked
        self._turn_policy = turn_policy
        self._thread_load_params = thread_load_params
        self._get_task_dir = get_task_dir
        self._save_task_index = save_task_index
        self._save_task_fields = save_task_fields
        self._normalize_title = normalize_title
        self._delete_chat = delete_chat
        self._parse_command = parse_command
        self._parse_uploads = parse_uploads
        self._new_turn = new_turn
        self._check_host_restart = check_host_restart
        self._full_locked = full_locked
        self._message_ready_locked = message_ready_locked
        self._enqueue_message = enqueue_message
        self._store_uploads = store_uploads
        self._redact = redact
        self._upload_dir = upload_dir
        self._start_next_queued = start_next_queued
        self._open_task = open_task
        self._start_background_task = start_background_task
        self._record_background_start_failure = record_background_start_failure
        self._chat_files = chat_files
        self._status_card_rows = status_card_rows
        self._open_chat_file = open_chat_file
        self._activity_payload_locked = activity_payload_locked
        self._stored_activity_payload = stored_activity_payload
        self._public_activity_step = public_activity_step
        self._load_stored_activity = load_stored_activity
        self._share_redact = share_redact
        self._share_transcript = share_transcript
        self._find_attachment = find_attachment
        self._find_queued_attachment = find_queued_attachment
        self._attachment_base = attachment_base
        self._sniff_image = sniff_image
        self._file_hash = file_hash
        self._request_task_cancellation = request_task_cancellation
        self._take_back_messages = take_back_messages
        self._drop_credential_backups = drop_credential_backups
        self._get_run_dir = get_run_dir
        self._write_task_log = write_task_log
        self._publish_cancelled_task_outcome = publish_cancelled_task_outcome
        self._stop_one_helper = stop_one_helper
        self._ingress_admin = ingress_admin
        self._continue_task_request = continue_task_request
        self._utc_now = utc_now
        self._save_message_queue = save_message_queue
        self._discard_queued_files = discard_queued_files
        self._steer_submission = steer_submission
        # The submission ids of the new-chat Sends that are being started right now: neither a chat nor a failure yet.
        self._new_chats_starting: set[str] = set()

    def register(self, app: Any) -> None:
        """Register the chat, task, file, share, helper-stop, approval, and queue routes on app."""
        auth = self._require_auth()
        routes = (
            ("/tasks", "list_tasks", self.list_tasks, ["GET"]),
            ("/chat-options", "chat_options", self.chat_options, ["GET"]),
            ("/chat-options/new-chat", "save_new_chat_settings", self.save_new_chat_settings, ["POST"]),
            ("/tasks/<task_id>/settings", "save_chat_settings", self.save_chat_settings, ["POST"]),
            ("/tasks/<task_id>/archive", "archive_task", self.archive_task, ["POST"]),
            ("/tasks/<task_id>/pin", "pin_task", self.pin_task, ["POST"]),
            ("/tasks/<task_id>/read", "read_task", self.read_task, ["POST"]),
            ("/tasks/<task_id>/title", "rename_task", self.rename_task, ["POST"]),
            ("/tasks/<task_id>", "delete_task", self.delete_task, ["DELETE"]),
            ("/tasks", "create_task", self.create_task, ["POST"]),
            ("/tasks/<task_id>", "get_task", self.get_task, ["GET"]),
            ("/tasks/<task_id>/status-card", "get_status_card", self.get_status_card, ["GET"]),
            ("/tasks/<task_id>/files/<path:relative>", "get_chat_file", self.get_chat_file, ["GET"]),
            ("/tasks/<task_id>/log", "get_log", self.get_log, ["GET"]),
            ("/tasks/<task_id>/activity", "get_activity", self.get_activity, ["GET"]),
            ("/tasks/<task_id>/share", "share_task", self.share_task, ["GET"]),
            ("/tasks/<task_id>/attachments/<attachment_id>", "get_attachment", self.get_attachment, ["GET"]),
            ("/tasks/<task_id>/cancel", "cancel_task", self.cancel_task, ["POST"]),
            ("/tasks/<task_id>/helpers/<child_id>/stop", "stop_helper", self.stop_helper, ["POST"]),
            ("/tasks/<task_id>/approvals/<approval_id>", "decide_approval", self.decide_approval, ["POST"]),
            ("/tasks/<task_id>/reply", "reply_task", self.reply_task, ["POST"]),
            ("/tasks/<task_id>/continue", "continue_task", self.continue_task, ["POST"]),
            ("/tasks/<task_id>/steer", "steer_task", self.steer_task, ["POST"]),
            ("/queue", "list_queue", self.list_queue, ["GET"]),
            ("/queue/<queue_id>", "edit_queued_message", self.edit_queued_message, ["POST"]),
            ("/queue/<queue_id>", "delete_queued_message", self.delete_queued_message, ["DELETE"]),
        )
        for rule, endpoint, view, methods in routes:
            app.add_url_rule(rule, endpoint, auth(view), methods=methods)

    def list_tasks(self) -> Response:
        """List the tasks, optionally filtered by status, in the requested order, one page at a time, or as summaries."""
        try:
            limit = int(request.args["limit"]) if "limit" in request.args else None
            offset = int(request.args.get("offset", "0"))
            if (limit is not None and not 1 <= limit <= 500) or offset < 0:
                raise ValueError
        except ValueError:
            return jsonify({"ok": False, "error": "limit must be 1-500 and offset must be non-negative"}), 400
        status = request.args.get("status")
        order = request.args.get("order", "created_asc")
        if status and status not in TASK_STATUSES:
            return jsonify({"ok": False, "error": "invalid task status"}), 400
        if order not in TASK_ORDERS:
            return jsonify({"ok": False, "error": "invalid task order"}), 400
        deletion = self._retention_context()
        with self._state.lock:
            filtered = [task for task in self._state.tasks.values() if not status or task.get("status") == status]
            if request.args.get('archived') in {'true', 'false'}:
                show_archived = request.args['archived'] == 'true'
                filtered = [task for task in filtered if bool(task.get('archived')) == show_archived]
            key = "created_at" if order == "created_asc" else "updated_at"
            ordered = sorted(filtered, key=lambda item: (item.get(key) or item.get("created_at", ""), item["task_id"]),
                             reverse=order != "created_asc")
            if order == "pinned_first":
                # Stable sort keeps the recent-activity order inside each group.
                ordered.sort(key=lambda item: not item.get("pinned"))
            page = ordered[offset:offset + limit] if limit is not None else ordered[offset:]
            # Preserve the original unfiltered response shape for existing automations.
            summaries = request.args.get("summary") == "true"
            private = self._is_ingress_request()
            result = [self._task_payload(task, summary=summaries, private=private, deletion=deletion) for task in page]
            for entry in result:  # The shared history is read only through the ingress chat and steps routes.
                entry.pop("shared_turns", None)
                entry.pop("shared_history_ids", None)
            working = self._working_chats_locked()
            queue_error = {}
            try:
                waiting = [self._with_chat_wait_locked(entry) for entry in self._queue_payload_locked()]
            except OSError as exc:
                # The chats stay readable while the stored queue is not; the answer says why no message is listed.
                waiting, queue_error = [], {"queue_error": str(exc)}
        next_offset = offset + len(page)
        return jsonify({"ok": True, "tasks": result, "total": len(ordered),
                        "next_offset": next_offset if next_offset < len(ordered) else None,
                        **working, "queue": waiting, **queue_error})

    def _with_chat_wait_locked(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Add the status and the permission wait of its chat to a queue entry, under the names a listed chat has.

        The page of chats can leave that chat out. A new chat that waits for its first message has neither yet.
        """
        task = self._state.tasks.get(entry["task_id"])
        if task is None:
            return entry
        chat = self._task_payload(task, summary=True)
        return {**entry, "status": chat["status"], "permission_required": chat["permission_required"]}

    def chat_options(self) -> Response:
        """Return the models, defaults, and settings the web UI needs."""
        options = self._read_options()
        pin = self._model_pin(options)
        default = self._resolve_chat_settings(DEFAULT_CHAT_SETTINGS, options)
        default_id = self._default_model(options)
        # default_effort is the level a chat on that model runs at while it chose none (resolve_chat_settings).
        models = [{"id": model.id, "label": model.label, "efforts": model.efforts, "fast": model.fast,
                   "default_effort": self._default_effort(options, model.id, model.efforts)} for model in self._chat_models()]
        if pin:
            models = [entry for entry in models if entry["id"] == pin]
        return jsonify({
            "ok": True,
            "model_pin": pin,
            "model_error": "",
            "defaults": default,
            # The defaults' model by name, also when the add-on leaves the choice to the CLI.
            "default_model": default_id,
            "models": models,
            "default_efforts": self._model_efforts(default_id) or ("low", "medium", "high", "xhigh"),
            # The add-on model's ChatModel.fast: null without Fast, else whether Codex runs it on Fast by default.
            "default_fast": self._model_fast(default_id),
            # "codex" when the list is the account's own from Codex, "built-in" while the worker uses its fallback.
            "models_source": "codex" if self._live_models() is not None else "built-in",
            "backup_retention_days": self._backup_retention_days(options),
            # The last picker choice for a new chat; None while model_pin or the Model option sets the model.
            "new_chat_settings": self._new_chat_settings(options),
            # A field of its own: no add-on option sets the mode, so it is there also while one sets the model.
            "new_chat_permission_mode": self._new_chat_permission_mode(),
        })

    def save_new_chat_settings(self) -> Response:
        """Keep the model or mode picked for a message not sent yet, so the next new chat starts on it."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not ({"chat_settings", "permission_mode"} & payload.keys()):
            return jsonify({"ok": False, "error": "chat_settings or permission_mode is required"}), 400
        chosen: dict[str, Any] = {}
        try:
            if "chat_settings" in payload:
                chosen["chat_settings"] = self._parse_chat_settings(payload)
            if "permission_mode" in payload:
                chosen["permission_mode"] = self._parse_permission_mode(payload, choosing=True)
            self._remember_chat_settings(chosen.get("chat_settings"), chosen.get("permission_mode"))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except OSError:
            return jsonify({"ok": False, "error": "Could not save the choice for new chats. Try again."}), 500
        return jsonify({"ok": True, **chosen})

    def save_chat_settings(self, task_id: str) -> Response:
        """Save the model and reasoning level a chat uses for its next message; refused while its task is active.

        A mode change on a chat the shared host holds goes to the host first: the page reports the choice as saved
        only after the host acknowledged it, and an unsuccessful or uncertain update is reported instead. A running
        turn keeps its own policy either way; this route refuses while the task is active.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not ({"chat_settings", "permission_mode"} & payload.keys()):
            return jsonify({"ok": False, "error": "chat_settings is required"}), 400
        host = self._state.live_codex
        thread_id = ""
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            if task.get("status") in {"queued", "running"} or task_id in self._active_task_ids_locked():
                return jsonify({"ok": False, "error": "Wait for this task to finish before changing its settings."}), 409
            if self._queue_payload_locked(task_id):
                # The waiting message carries the settings it was sent with.
                return jsonify({"ok": False, "error": "This chat has a message in the queue. Remove it before changing the settings."}), 409
            try:
                settings = self._parse_chat_settings(payload, task)
                permission_mode = self._parse_permission_mode(payload, task, choosing="permission_mode" in payload)
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            if "permission_mode" in payload and task.get("session_id"):
                if self._state.shared_handoff:
                    # The page is between two hosts: a choice saved now would not reach the phone's next turn.
                    return jsonify({"ok": False, "error": MODE_WAITS_FOR_HOST}), 409
                if isinstance(host, remote_host.SharedHost):
                    # The chat's thread: the host carries the choice to the chat's next turn.
                    thread_id = str(task["session_id"])
        if thread_id:
            mode = protected_policy.mode_settings(
                permission_mode, str(self._read_options().get("codex_sandbox") or "workspace-write"))
            if not host.apply_settings(thread_id, self._turn_policy(task_id, mode), self._thread_load_params(mode)):
                # The host did not acknowledge the update: nothing is saved, and the last saved mode stays the chat's.
                return jsonify({"ok": False, "error": MODE_NOT_APPLIED}), 502
        with self._state.lock:
            # Changing the next run's settings must not rewrite the previous turn or
            # move a conversation to the top of the recently active list.
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            if task.get("status") in {"queued", "running"} or task_id in self._active_task_ids_locked():
                # A message started while the host's update was in the air: the turn keeps its own policy, and the
                # page hears the refusal instead of a saved mode that no next turn will read.
                return jsonify({"ok": False, "error": "Wait for this task to finish before changing its settings."}), 409
            if self._queue_payload_locked(task_id):
                return jsonify({"ok": False, "error": "This chat has a message in the queue. Remove it before changing the settings."}), 409
            updated = {**task, "chat_settings": settings, "permission_mode": permission_mode}
            try:
                task_dir = self._get_task_dir(task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                task_store.atomic_json_write(task_dir / "task.json", updated)
            except OSError:
                return jsonify({"ok": False, "error": "Could not save conversation settings. Try again."}), 500
            self._state.tasks[task_id] = updated
            # task.json and memory already hold the settings: a failed index write is not a failed save, and the
            # next index write carries them.
            try:
                self._save_task_index()
            except OSError as exc:
                print(f"Could not save the task index for {task_id}: {self._redact(str(exc))}", flush=True)
        warning = self._keep_saved_chat_choice(settings if "chat_settings" in payload else None,
                                               permission_mode if "permission_mode" in payload else None)
        result = {"ok": True, "chat_settings": settings, "permission_mode": permission_mode}
        if warning:
            result["warning"] = warning
        return jsonify(result)

    def _keep_saved_chat_choice(self, settings: dict[str, Any] | None, permission_mode: str | None) -> str | None:
        """Keep the new-chat defaults and report a failed write separately from the saved chat."""
        try:
            self._remember_chat_settings(settings, permission_mode)
        except OSError:
            print("Could not keep the choice for new chats.", flush=True)
            choices = []
            if settings is not None:
                choices.append("model picker settings")
            if permission_mode not in (None, protected_policy.FULL_ACCESS_MODE):
                choices.append("permission mode")
            choice = " and ".join(choices)
            return f"This chat was saved. Could not carry over the {choice}. Open New chat and choose again to retry."
        return None

    def archive_task(self, task_id):
        """Hide or restore an inactive conversation; never delete its session or files."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or type(payload.get('archived')) is not bool:
            return jsonify({'ok': False, 'error': 'archived must be true or false'}), 400
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({'ok': False, 'error': 'task not found'}), 404
            if task.get('status') in {'queued', 'running'} or task_id in self._active_task_ids_locked() or self._queue_payload_locked(task_id):
                return jsonify({'ok': False, 'error': 'Wait for this task and its queued message to finish.'}), 409
            updated = {**task, 'archived': payload['archived']}
            try:
                task_dir = self._get_task_dir(task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                task_store.atomic_json_write(task_dir / 'task.json', updated)
            except OSError:
                return jsonify({'ok': False, 'error': 'Could not save the archive choice.'}), 500
            self._state.tasks[task_id] = updated
            # task.json and memory already hold the move: a failed index write is not a failed move, and the next
            # index write carries it.
            try:
                self._save_task_index()
            except OSError as exc:
                print(f"Could not save the task index for {task_id}: {self._redact(str(exc))}", flush=True)
        return jsonify({'ok': True, 'archived': updated['archived']})

    def pin_task(self, task_id: str) -> Response:
        """Pin or unpin a chat without moving it in the recent list."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("pinned"), bool):
            return jsonify({"ok": False, "error": "pinned must be true or false"}), 400
        task, error = self._save_task_fields(task_id, pinned=payload["pinned"])
        if task is None:
            return jsonify({"ok": False, "error": error}), 404 if error == "task not found" else 500
        return jsonify({"ok": True, "task_id": task_id, "pinned": bool(task.get("pinned"))})

    def read_task(self, task_id: str) -> Response:
        """Clear the unread mark a scheduled run left on a chat, without moving it in the recent list."""
        task, error = self._save_task_fields(task_id, unread=False)
        if task is None:
            return jsonify({"ok": False, "error": error}), 404 if error == "task not found" else 500
        return jsonify({"ok": True, "task_id": task_id, "unread": False})

    def rename_task(self, task_id: str) -> Response:
        """Rename a chat; the title is normalized and the recent order is kept."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": "title is required"}), 400
        try:
            title = self._normalize_title(payload.get("title"))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        task, error = self._save_task_fields(task_id, title=title)
        if task is None:
            return jsonify({"ok": False, "error": error}), 404 if error == "task not found" else 500
        return jsonify({"ok": True, "task_id": task_id, "title": task["title"]})

    def delete_task(self, task_id: str) -> Response:
        """Delete a finished chat with its files, Codex session, and index entry."""
        outcome, error = self._delete_chat(task_id)
        if outcome != "deleted":
            return jsonify({"ok": False, "error": error}), DELETE_STATUS_CODES[outcome]
        return jsonify({"ok": True, "task_id": task_id, "deleted": True})

    def _read_new_chat_sends(self) -> dict[str, Any]:
        """Read the kept identities of new-chat Sends. A damaged file counts as none, so new chats still start."""
        path = self._paths.message_queue_file.with_name(NEW_CHAT_SENDS_NAME)
        try:
            sends = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:
            sends = None
        if not isinstance(sends, dict):
            print("Could not read the identities of earlier new-chat messages; starting a new list.", flush=True)
            return {}
        return sends

    def _keep_new_chat_send_locked(self, submission: str, record: dict[str, str] | None) -> None:
        """Store the chat that a Send is for, or with None forget that Send; the oldest identities go first."""
        sends = self._read_new_chat_sends()
        sends.pop(submission, None)
        if record is not None:
            sends[submission] = record
        for old in list(sends)[:-NEW_CHAT_SENDS_KEPT]:
            del sends[old]
        task_store.atomic_json_write(self._paths.message_queue_file.with_name(NEW_CHAT_SENDS_NAME), sends)

    def _repeated_send_locked(self, submission: str, content: str) -> tuple[Response, int] | None:
        """Answer a Send that came before with its chat; None when it is a new one.

        Other content under the same identity is a new Send, and so is one whose chat or waiting message was deleted.
        Raises OSError while the stored queue is unread, because the first Send may wait in it.
        """
        if submission in self._new_chats_starting:
            # Not an answer yet: the start can still fail, and the page drops its draft on an accepted Send.
            return jsonify({"ok": False, "error": "This message is still being started. Press Send again in a moment."}), 409
        record = self._read_new_chat_sends().get(submission)
        if not isinstance(record, dict) or record.get("content") != content:
            return None
        task_id = record.get("task_id")
        if task_id in self._state.tasks:
            return jsonify({"ok": True, "task_id": task_id, "status": "queued"}), 200
        if any(entry["task_id"] == task_id for entry in self._queue_payload_locked()):
            return jsonify({"ok": True, "task_id": task_id, "status": IN_QUEUE_STATUS}), 202
        return None

    def create_task(self) -> Response | tuple[Response, int]:
        """Start a new chat from a prompt, with its settings and attached files.

        The prompt may be empty when at least one valid file comes with it; the first file's name is then the title.
        When every place is taken (full_locked), the message waits with `queue` and is refused without it.
        An optional `submission_id` names this one Send: when its reply was lost and the page sends the same one
        again with the same prompt and files, the worker answers with the chat it already started instead of opening a
        second one, also after a restart. An identity replayed with other text or files, or after that chat was
        deleted, is a new Send and starts a chat of its own.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("prompt"), str):
            return jsonify({"ok": False, "error": "prompt must be text"}), 400
        prompt = payload["prompt"].strip()
        if not prompt and not payload.get("attachments"):  # _parse_uploads refuses anything but valid files below.
            return jsonify({"ok": False, "error": "prompt is required"}), 400
        submission = payload.get("submission_id")
        if submission is not None and (not isinstance(submission, str)
                                       or not 1 <= len(submission.strip()) <= SUBMISSION_ID_MAX):
            return jsonify({"ok": False, "error": f"submission_id must be text of 1 to {SUBMISSION_ID_MAX} characters"}), 400
        submission = submission.strip() if isinstance(submission, str) else ""
        try:
            if self._parse_command(payload):
                raise ValueError(NOTHING_TO_SHORTEN)
            settings = self._parse_chat_settings(payload)
            permission_mode = self._parse_permission_mode(payload)
            execution = self._resolve_chat_settings(settings, self._read_options())
            uploads = self._parse_uploads(payload)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        task_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        title = str(payload.get("title") or prompt[:80])
        if not title:
            file_name = str(uploads[0][0] or "").replace("\\", "/").rsplit("/", 1)[-1]
            title = " ".join(file_name.split())[:80] or "Attached file"
        turn = self._new_turn(prompt)
        turn["permission_mode"] = permission_mode
        turn["execution_settings"] = execution
        self._check_host_restart()
        wait = payload.get("queue") is True
        if not submission:
            return self._start_new_chat(task_id, title, prompt, settings, uploads, turn, wait=wait)
        files = [[str(name), hashlib.sha256(data).hexdigest()] for name, data in uploads]
        content = hashlib.sha256(json.dumps([prompt, files]).encode("utf-8")).hexdigest()
        with self._state.lock:
            try:
                repeated = self._repeated_send_locked(submission, content)
                if repeated is not None:
                    return repeated
                # Stored before anything starts, so a worker that stops right after the start still knows the chat.
                self._keep_new_chat_send_locked(submission, {"task_id": task_id, "content": content})
            except OSError as exc:
                print(f"Could not keep the identity of a new-chat message: {self._redact(str(exc))}", flush=True)
                return jsonify({"ok": False, "error": "Could not check whether this message already started a chat. "
                                                      "Nothing was started. Try again."}), 503
            self._new_chats_starting.add(submission)
        started = False
        try:
            reply, code = self._start_new_chat(task_id, title, prompt, settings, uploads, turn, wait=wait)
            started = code < 400
            return reply, code
        finally:
            with self._state.lock:
                self._new_chats_starting.discard(submission)
                if not started:
                    # The failed chat is not the answer to this Send: its retry begins a chat of its own.
                    try:
                        self._keep_new_chat_send_locked(submission, None)
                    except OSError as exc:
                        print(f"Could not forget the identity of a message that did not start: {self._redact(str(exc))}",
                              flush=True)

    def _start_new_chat(
        self, task_id: str, title: str, prompt: str, settings: dict[str, Any], uploads: list[tuple[Any, bytes]],
        turn: dict[str, Any], *, wait: bool,
    ) -> tuple[Response, int]:
        """Start the checked first message of a new chat, or with `wait` queue it while every place is taken."""
        with self._state.lock:
            full = self._full_locked(task_id)
            # The same readiness gate as a send to an existing chat, before a runner is reserved: a handoff to or
            # from the shared host holds the new chat's first message in the queue too.
            if self._state.shared_handoff or (wait and (full or self._message_ready_locked())):
                return self._enqueue_message(task_id, title, prompt, settings, uploads,
                                             new_chat=True, permission_mode=turn["permission_mode"])
            if full:
                return jsonify({"ok": False, "error": "another task is already running", **self._working_chats_locked()}), 409
            self._state.active_task_runners.add(task_id)
        try:
            turn["prompt_attachments"] = self._store_uploads(task_id, turn["turn_id"], uploads)
        except Exception as exc:
            print(f"Could not save the files attached to a message for {task_id}: {self._redact(str(exc))}", flush=True)
            self._shutil().rmtree(self._upload_dir(task_id, turn["turn_id"]), ignore_errors=True)
            try:
                (self._paths.attachments_root / task_id).rmdir()
            except OSError:
                pass
            with self._state.lock:
                self._state.active_task_runners.discard(task_id)
            self._start_next_queued()
            return jsonify(
                {
                    "ok": False,
                    "error": "could not start the Codex task worker",
                    "task_id": task_id,
                }
            ), 500
        try:
            self._open_task(task_id, title, prompt, settings, turn)
            self._start_background_task(task_id, prompt)
        except Exception as exc:
            self._record_background_start_failure(task_id, exc)
            self._start_next_queued()
            return jsonify(
                {
                    "ok": False,
                    "error": "could not start the Codex task worker",
                    "task_id": task_id,
                }
            ), 500
        return jsonify({"ok": True, "task_id": task_id, "status": "queued"}), 200

    def get_task(self, task_id: str) -> Response:
        """Return one task in full, with its turns."""
        deletion = self._retention_context()
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            queued = next(iter(self._queue_payload_locked(task_id)), None)
            result = self._task_payload(task, private=self._is_ingress_request(), deletion=deletion) if task else None
            helpers = self._helper_tracker().snapshot(task_id)
            if result is not None:
                result["queued_message"] = queued
                result["helpers"] = helpers
                if self._is_ingress_request():
                    possible, live = self._shared_turns.open_locked(task_id)
                    result.update(shared_possible=possible, shared_live=live)
                    result["turns"] = self._shared_turns.view(task, result["turns"])
                result.pop("shared_turns", None)
                result.pop("shared_history_ids", None)
            elif queued and queued.get("new_chat"):
                # A chat that is still waiting for its first message to start.
                result = {
                    "task_id": task_id, "title": queued["title"], "status": IN_QUEUE_STATUS,
                    "created_at": queued["created_at"], "updated_at": queued["updated_at"],
                    "chat_settings": queued["chat_settings"], "turns": [],
                    "history_incomplete": False, "can_continue": False, "queued_message": queued,
                    "helpers": helpers,
                }
        if result is None:
            return jsonify({"ok": False, "error": "task not found"}), 404
        if task:
            # Read outside the lock: the folder is on disk, and the page needs it to turn file links into downloads.
            result["chat_files"] = self._chat_files(task_id)
        return jsonify({"ok": True, "task": result})

    def get_status_card(self, task_id: str) -> Response:
        """Return what a chat runs on and how full it is, from what the worker already knows: Codex is asked nothing."""
        with self._state.lock:
            task = copy.deepcopy(self._state.tasks.get(task_id))
        if task is None:
            return jsonify({"ok": False, "error": "task not found"}), 404
        as_is = self._state.model_list_as_is.set(True)
        try:
            rows = self._status_card_rows(task)
        finally:
            self._state.model_list_as_is.reset(as_is)
        return jsonify({"ok": True, "task_id": task_id,
                        "rows": [{"label": label, "value": self._redact(value)} for label, value in rows]})

    def get_chat_file(self, task_id: str, relative: str) -> Response:
        """Download a file Codex made for the person in this chat's files folder; no other file is served here."""
        with self._state.lock:
            known = TASK_ID_RE.fullmatch(task_id) is not None and task_id in self._state.tasks
        opened = self._open_chat_file(task_id, relative) if known else None
        if opened is None:
            return jsonify({"ok": False, "error": "file not found"}), 404
        handle, name = opened
        # Always a download with a neutral type, never shown inside the page: the file is Codex's output, not the app's.
        response = send_file(handle, mimetype="application/octet-stream", as_attachment=True, download_name=name,
                             conditional=False, etag=False, max_age=0)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def get_log(self, task_id: str) -> Response:
        """Return the end of a task's codex.log as plain text."""
        # Only a saved task has a log to give out: the sign-in log and any other
        # folder that holds a codex.log are not tasks.
        if TASK_ID_RE.fullmatch(task_id) is None:
            return jsonify({"ok": False, "error": "task not found"}), 404
        with self._state.lock:
            if task_id not in self._state.tasks:
                return jsonify({"ok": False, "error": "task not found"}), 404
        path = self._get_task_dir(task_id) / "codex.log"
        if not path.exists():
            return Response("", mimetype="text/plain")
        os_mod = self._os()
        with path.open("rb") as handle:
            handle.seek(0, os_mod.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - LOG_TAIL_BYTES), os_mod.SEEK_SET)
            data = handle.read().decode("utf-8", errors="replace")
        return Response(data, mimetype="text/plain")

    def get_activity(self, task_id: str) -> Response:
        """Return the steps Codex reported for an exchange, after a sequence number.

        Without `turn` it is the latest exchange. With `turn`, an earlier answer's
        "Worked for" line asks for that exchange's saved steps; the id must have
        the turn id form and belong to this chat, so it never names another path.
        """
        if TASK_ID_RE.fullmatch(task_id) is None:
            return jsonify({"ok": False, "error": "task not found"}), 404
        try:
            after = int(request.args.get("after", "0"))
        except ValueError:
            return jsonify({"ok": False, "error": "after must be a number"}), 400
        wanted = request.args.get("turn")
        if wanted is not None and task_store.TURN_ID_RE.fullmatch(wanted) is None:
            return jsonify({"ok": False, "error": "turn not found"}), 404
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            known = {turn.get("turn_id") for turn in task.get("turns") or []} | {task.get("current_turn_id")}
            if wanted is not None and self._is_ingress_request():
                shared = self._shared_turns.activity(task, wanted, after)
                if shared is not None:
                    return jsonify(shared)
            if wanted is not None and wanted not in known:
                return jsonify({"ok": False, "error": "turn not found"}), 404
            record = self._state.task_activity.get(task_id)
            # The helper rows are the runtime's full snapshot for this chat, at response time: saved turns hold none.
            helpers = self._helper_tracker().snapshot(task_id)
            if record is not None and wanted in (None, record["turn_id"]):
                return jsonify({"ok": True, **self._activity_payload_locked(record, after), "helpers": helpers})
            turn_id = wanted or str(task.get("current_turn_id") or "")
        return jsonify({**self._stored_activity_payload(task_id, turn_id, after), "helpers": helpers})

    def share_task(self, task_id: str) -> Response:
        """Download a chat as Markdown, whole or its last `lines` lines, with the steps of every exchange."""
        if TASK_ID_RE.fullmatch(task_id) is None:
            return jsonify({"ok": False, "error": "task not found"}), 404
        raw_lines = request.args.get("lines")
        try:
            lines = 0 if raw_lines is None else int(raw_lines)
        except ValueError:
            lines = -1
        if raw_lines is not None and not 1 <= lines <= self._share_max_lines():
            return jsonify({"ok": False, "error": f"lines must be a whole number from 1 to {self._share_max_lines()}"}), 400
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            payload = self._task_payload(task, private=self._is_ingress_request())
            record = self._state.task_activity.get(task_id)
            live = {record["turn_id"]: [self._public_activity_step(step) for step in record["steps"]]} if record else {}
        steps_by_turn = {}
        for turn in payload["turns"]:
            turn_id = str(turn.get("turn_id") or "")
            if turn_id in live:
                steps_by_turn[turn_id] = live[turn_id]
            elif not turn.get("legacy"):
                stored = self._load_stored_activity(task_id, turn_id)
                if stored is not None:
                    steps_by_turn[turn_id] = [step for step in stored["steps"] if isinstance(step, dict)]
        # The text a steer added to the turn shows beneath the original message, in submission order; a text whose
        # delivery did not settle as acceptance stays out of the transcript.
        for turn in payload["turns"]:
            turn_id = str(turn.get("turn_id") or "")
            withheld = {f"steer:{record.get('submission_id')}" for record in task_store.steer_records(turn)
                        if record.get("state") != STEER_DELIVERED}
            if withheld and turn_id in steps_by_turn:
                steps_by_turn[turn_id] = [step for step in steps_by_turn[turn_id] if step.get("id") not in withheld]
            added = [str(record.get("text") or "").strip()
                     for record in task_store.steer_records(turn) if record.get("state") == STEER_DELIVERED]
            if any(added):
                original = str(turn.get("message") or "").strip()
                turn["message"] = "\n\n".join(part for part in [original, *added] if part)
        # The file is meant to be passed on, so it gets the codex.log mask and the Share rules on top.
        text = self._share_redact(self._share_transcript(str(payload.get("title") or ""), payload["turns"], steps_by_turn))
        if lines:
            text = "\n".join(text.rstrip("\n").split("\n")[-lines:]) + "\n"
        response = Response(text, mimetype="text/markdown")
        response.headers["Content-Disposition"] = f'attachment; filename="codex-chat-{task_id}.md"'
        response.headers["Cache-Control"] = "no-store"
        return response

    def get_attachment(self, task_id: str, attachment_id: str) -> Response:
        """Serve an image recorded for this conversation, generated by Codex or attached by the user."""
        if TASK_ID_RE.fullmatch(task_id) is None or ATTACHMENT_ID_RE.fullmatch(attachment_id) is None:
            return jsonify({"ok": False, "error": "attachment not found"}), 404
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            attachment = self._find_attachment(task, attachment_id) if task else None
            if attachment is None:
                attachment = self._find_queued_attachment(task_id, attachment_id)
        if attachment is None:
            return jsonify({"ok": False, "error": "attachment not found"}), 404
        if attachment.get("origin") == "verification" and attachment.get("expires_at", 0) <= self._time().time():
            return jsonify({"ok": False, "error": "verification screenshot expired"}), 410
        base = self._attachment_base(task_id, attachment).resolve()
        relative = str(attachment.get("path") or "")
        path = (base / relative).resolve()
        try:
            inside = bool(relative) and not Path(relative).is_absolute() and path.is_relative_to(base)
            if not inside or not path.is_file():
                if attachment.get("store") == "data":
                    # The daily cleanup removes uploads after ATTACHMENT_KEEP_DAYS.
                    return jsonify({"ok": False, "error": ATTACHMENT_REMOVED_MESSAGE}), 410
                return jsonify({"ok": False, "error": "attachment file is missing"}), 404
            size = path.stat().st_size
            with path.open("rb") as handle:
                sniffed = self._sniff_image(handle.read(16))
            # Serve only the bytes that were recorded when the image was captured.
            intact = (
                0 < size <= worker_constants.ATTACHMENT_MAX_BYTES
                and size == attachment.get("size")
                and self._file_hash(path) == str(attachment.get("sha256") or "")
            )
        except OSError:
            return jsonify({"ok": False, "error": "attachment file is missing"}), 404
        mime_type = str(attachment.get("mime_type") or "")
        is_document = attachment.get('kind') == 'file' and mime_type in {'text/plain', 'application/pdf'}
        if (not is_document and (sniffed is None or sniffed[0] != mime_type)) or not intact:
            return jsonify({"ok": False, "error": "attachment content is not the recorded image"}), 404
        response = send_file(
            path,
            mimetype=mime_type,
            as_attachment=is_document or request.args.get("download") == "1",
            download_name=str(attachment.get("name") or f"{attachment_id}{path.suffix}"),
            conditional=True,
            max_age=0,
        )
        response.headers["Cache-Control"] = "private, max-age=3600"
        if attachment.get("origin") == "verification":
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return response

    def cancel_task(self, task_id: str) -> Response:
        """Cancel a queued or running task, stop its Codex process, and publish the cancelled result.

        A message that waited for this chat goes back to the person as `returned_message` instead of starting. Its files
        are deleted, and `removed_files` has their names.
        """
        with self._state.lock:
            # A repeated Stop on a chat that no longer works leaves a message sent after the first one alone.
            working = task_id in self._active_task_ids_locked()
            accepted, proc, error = self._request_task_cancellation(task_id)
            returned_message, removed_files = self._take_back_messages(task_id) if accepted and working else ("", [])
        if not accepted:
            status_code = 404 if error == "task not found" else 409
            return jsonify({"ok": False, "error": error}), status_code
        with self._state.lock:
            session = self._state.approval_sessions.get(task_id)
        on_live_process = session is not None and not session.owns_connection
        if proc is not None:
            if session is not None:
                reaped = self._reap_approval_process(proc)
            else:
                reaped = self._terminate_and_reap_process(proc)
            if reaped:
                self._helper_tracker().teardown(task_id, connection=session)
        if not on_live_process:
            # run_task returns early for a stopped exchange, so the copies of secret files go here, once Codex has
            # stopped. On the live process the turn can run on after the interrupt: end_live_turn removes them then.
            try:
                self._drop_credential_backups(self._get_run_dir(task_id))
            except OSError as exc:
                self._write_task_log(task_id, "worker", f"Could not tidy the backup folder: {exc}")
        self._publish_cancelled_task_outcome(task_id, proc.returncode if proc is not None else None)
        self._start_next_queued()
        result = {"ok": True, "task_id": task_id, "status": "cancelled"}
        if returned_message:
            result["returned_message"] = returned_message
        if removed_files:
            result["removed_files"] = removed_files
        return jsonify(result)

    def stop_helper(self, task_id: str, child_id: str) -> Response:
        """Stop the turn one helper of this chat runs now, and leave the rest of the chat alone.

        The press carries the revision of the helper's row, so a press that arrived after the helper moved on is refused.
        Done, Failed or Ended are the statuses of the outcomes that come instead of an interrupted turn. The whole chat
        keeps its own Stop (cancel_task).
        """
        payload = request.get_json(silent=True)
        revision = payload.get("revision") if isinstance(payload, dict) else None
        if type(revision) is not int or revision < 0:
            return jsonify({"ok": False, "error": "revision is required"}), 400
        with self._state.lock:
            if self._state.tasks.get(task_id) is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            status, body = self._stop_one_helper(task_id, child_id, revision)
        return jsonify(body), status

    def decide_approval(self, task_id: str, approval_id: str) -> Response:
        """Answer a native permission request for the current exchange, once only, as a Home Assistant administrator.

        The page sends a word (DECISIONS); the session maps it to Codex's decision, so the page never names a scope.
        With "answer" the body's content holds the values for a tool's form, which the session checks.
        """
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("decision"), str) or payload["decision"] not in self._decisions():
            return jsonify({"ok": False, "error": "decision must be allow, allow_chat, answer or deny"}), 400
        admin, refusal = self._ingress_admin()
        if admin is None:
            return jsonify({"ok": False, "error": refusal}), 403
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "task not found"}), 404
            session = self._state.approval_sessions.get(task_id)
            if not session or payload.get("turn_id") != task.get("current_turn_id"):
                return jsonify({"ok": False, "error": self._approval_gone()}), 409
            try:
                session.decide(approval_id, payload["decision"], decided_by=admin, content=payload.get("content"))
            except LookupError:
                return jsonify({"ok": False, "error": self._approval_gone()}), 409
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            except OSError:
                return jsonify({"ok": False, "error": "Could not deliver the decision. The exchange was stopped."}), 503
        return jsonify({"ok": True, "approval_id": approval_id, "decision": payload["decision"]})

    def reply_task(self, task_id: str) -> Response:
        """Answer the question of a task that is waiting for input, as a new exchange."""
        return self._continue_task_request(task_id, "reply", waiting_only=True)

    def continue_task(self, task_id: str) -> Response:
        """Send a new message to a chat as a new exchange; with `queue`, a chat that still works takes one to wait."""
        return self._continue_task_request(task_id, "message")

    def steer_task(self, task_id: str) -> Response:
        """Add one text to the turn that runs now, as a submission with its own id.

        The delivery lives with the waiting queue (message_queue.py): under the lock it checks access and
        eligibility, refuses a stale edit, and reserves the exact entry durably; it waits for the running exchange
        outside the lock, keeps the outcome on the source turn, and consumes or puts back the reserved entry.
        """
        return self._steer_submission(task_id)

    def list_queue(self) -> Response:
        """Return the waiting messages, the oldest first, and the chats that work; an unread stored queue is an error."""
        with self._state.lock:
            try:
                waiting = self._queue_payload_locked()
            except OSError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 503
            return jsonify({"ok": True, "queue": waiting, **self._working_chats_locked()})

    def _queued_message_missing_locked(self) -> Response:
        """Answer for a message that is not in the queue: it is gone, or the stored queue could not be read."""
        try:
            self._queue_payload_locked()
        except OSError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 503
        return jsonify({"ok": False, "error": worker_constants.QUEUED_MESSAGE_GONE}), 404

    def edit_queued_message(self, queue_id: str) -> Response:
        """Replace the text of a message that is still waiting in the queue."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("message"), str) or not payload["message"].strip():
            return jsonify({"ok": False, "error": "message must be non-empty text"}), 400
        message = payload["message"].strip()
        with self._state.lock:
            entry = next((item for item in self._state.message_queue if item["queue_id"] == queue_id), None)
            if entry is None:
                return self._queued_message_missing_locked()
            marker = entry.get("steer")
            if isinstance(marker, dict):
                # A reservation is out of edit; an unconfirmed one is a person's to resolve by removing it.
                if marker.get("state") == STEER_UNCONFIRMED:
                    return jsonify({"ok": False, "error": STEER_UNCONFIRMED_EDIT}), 409
                return jsonify({"ok": False, "error": STEER_ALREADY_DELIVERING}), 409
            previous = dict(entry)
            # A new chat is named after its message unless the request set a title.
            if entry.get("new_chat") and entry.get("title") == entry["message"][:80]:
                entry["title"] = message[:80]
            entry.update(message=message, revision=entry.get("revision", 0) + 1, updated_at=self._utc_now())
            if entry.get("command") and message.split()[0] != f"/{entry['command']}":
                # The person took the command out, so the new text goes to Codex as a message.
                del entry["command"]
            try:
                self._save_message_queue()
            except OSError:
                entry.update(previous)
                return jsonify({"ok": False, "error": "Could not save the queued message. Try again."}), 500
            # A chat can have two entries: a message its question holds, and the answer to that question.
            result = next(item for item in self._queue_payload_locked() if item["queue_id"] == queue_id)
        return jsonify({"ok": True, "queued_message": result})

    def delete_queued_message(self, queue_id: str) -> Response:
        """Take a waiting message out of the queue and remove its attached images."""
        with self._state.lock:
            index = next((index for index, item in enumerate(self._state.message_queue) if item["queue_id"] == queue_id), None)
            if index is None:
                return self._queued_message_missing_locked()
            marker = self._state.message_queue[index].get("steer")
            if isinstance(marker, dict) and marker.get("state") == STEER_RESERVED:
                # A reservation is out of removal while its delivery is being settled.
                return jsonify({"ok": False, "error": STEER_ALREADY_DELIVERING}), 409
            # An unconfirmed reservation is the person's to resolve: removing the message ends its wait.
            entry = self._state.message_queue.pop(index)
            try:
                self._save_message_queue()
            except OSError:
                self._state.message_queue.insert(index, entry)
                return jsonify({"ok": False, "error": "Could not update the queue. Try again."}), 500
            self._discard_queued_files(entry)
        return jsonify({"ok": True, "queue_id": queue_id, "task_id": entry["task_id"], "deleted": True})
