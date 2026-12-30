"""Remote Control, take-back, Full access, schedule timezone, and terminal launch routes and helpers.

This module never imports server: ControlRoutes receives small reader functions that read the worker's names at the
moment of the call, so a test that replaces a name on server reaches this code too. State, locks, and constants
stay in server.py.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests
from flask import Response, jsonify, request

import github_access
import ha_client
import hass_mcp
import memory_home
import policy as protected_policy
import remote_host
import task_store
import worker_constants
from worker_constants import (
    DEFAULT_CHAT_SETTINGS, FULL_ACCESS_STILL_ALLOWED, PHONE_NOT_STOPPED, REMOTE_CHAT_TOOLS,
    REMOTE_NEEDS_WRITE, SUPERVISOR_SELF_URL,
)
from worker_state import WorkerPaths, WorkerState


class ControlRoutes:
    """Remote Control, Full access, schedule timezone, and terminal launch views and helpers."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        require_auth: Callable[[], Callable[..., Any]],
        require_ingress: Callable[[], Callable[..., Any]],
        codex_binary: Callable[[], str],
        remote_control_supervisor: Callable[[], Any],
        full_access: Callable[[], Any],
        os_module: Callable[[], Any],
        requests_module: Callable[[], Any],
        socket_module: Callable[[], Any],
        time_module: Callable[[], Any],
        task_writable_roots: Callable[[], list[str]],
        codex_env: Callable[[], dict[str, str]],
        read_options: Callable[[], dict[str, Any]],
        codex_login_status: Callable[[], dict[str, Any]],
        codex_workdir: Callable[[], str],
        codex_workdir_fn: Callable[[], Callable[[], str]],
        make_chosen_folder_fn: Callable[[], Callable[..., Any]],
        write_host_inputs: Callable[[], None],
        begin_shared_handoff: Callable[..., None],
        hold_for_remote_stop: Callable[[], None],
        finish_shared_host: Callable[[bool], None],
        is_ingress_request: Callable[[], bool],
        ingress_admin: Callable[..., tuple[dict[str, str] | None, str]],
        ha_token: Callable[[], str],
        host_state: Callable[[], str],
        release_live_chat: Callable[[str], None],
        remote_control_allowed: Callable[[], bool],
        start_next_queued: Callable[..., None],
        task_turns: Callable[[dict[str, Any]], list[dict[str, Any]]],
        open_turn: Callable[[str, dict[str, Any], dict[str, Any], dict[str, Any]], None],
        new_turn: Callable[[str], dict[str, Any]],
        start_background_task: Callable[..., Any],
        full_locked: Callable[..., bool],
        make_live_codex: Callable[..., Any],
        record_background_start_failure: Callable[[str, Exception], None],
        get_task_dir: Callable[[str], Path],
        save_task_index: Callable[[], None],
        save_message_queue: Callable[[], None],
        joined_host: Callable[[], Any],
        close_shared_line: Callable[[], None],
        relay_writable_roots_fn: Callable[[], list[str]],
        relay_writable_roots_args_fn: Callable[[], list[str]],
        remote_host_env_fn: Callable[[], dict[str, str]],
        house_zone_fn: Callable[[], ZoneInfo | None],
        remote_control_refusal_fn: Callable[[], str],
        save_remote_control_name_fn: Callable[[Any], bool],
        write_local_option_fn: Callable[[str, Any], None],
        rename_remote_control_fn: Callable[[], Response | tuple[Response, int]],
        start_host_after_take_back_fn: Callable[[str], None],
        send_held_message_fn: Callable[[str], None],
        full_access_payload_fn: Callable[[], dict[str, Any]],
        return_full_access_chats_to_default_fn: Callable[[], None],
        turn_full_access_off_after_failure_fn: Callable[[str], bool],
        restart_remote_control_fn: Callable[..., None],
        await_host_restart_fn: Callable[[], Callable[[], None]],
        host_listens_fn: Callable[[], bool],
        host_works_fn: Callable[[], bool],
        restart_host_when_idle_fn: Callable[..., bool],
        schedule_timezone_fn: Callable[[], str | None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._require_auth = require_auth
        self._require_ingress = require_ingress
        self._codex_binary = codex_binary
        self._remote_control_supervisor = remote_control_supervisor
        self._full_access = full_access
        self._os = os_module
        self._requests = requests_module
        self._socket = socket_module
        self._time = time_module
        self._task_writable_roots = task_writable_roots
        self._codex_env = codex_env
        self._read_options = read_options
        self._codex_login_status = codex_login_status
        self._codex_workdir = codex_workdir
        self._codex_workdir_fn = codex_workdir_fn
        self._make_chosen_folder_fn = make_chosen_folder_fn
        self._write_host_inputs = write_host_inputs
        self._begin_shared_handoff = begin_shared_handoff
        self._hold_for_remote_stop = hold_for_remote_stop
        self._finish_shared_host = finish_shared_host
        self._is_ingress_request = is_ingress_request
        self._ingress_admin = ingress_admin
        self._ha_token = ha_token
        self._host_state = host_state
        self._release_live_chat = release_live_chat
        self._remote_control_allowed = remote_control_allowed
        self._start_next_queued = start_next_queued
        self._task_turns = task_turns
        self._open_turn = open_turn
        self._new_turn = new_turn
        self._start_background_task = start_background_task
        self._full_locked = full_locked
        self._make_live_codex = make_live_codex
        self._record_background_start_failure = record_background_start_failure
        self._get_task_dir = get_task_dir
        self._save_task_index = save_task_index
        self._save_message_queue = save_message_queue
        self._joined_host = joined_host
        self._close_shared_line = close_shared_line
        self._relay_writable_roots = relay_writable_roots_fn
        self._relay_writable_roots_args = relay_writable_roots_args_fn
        self._remote_host_env = remote_host_env_fn
        self._house_zone = house_zone_fn
        self._remote_control_refusal = remote_control_refusal_fn
        self._save_remote_control_name = save_remote_control_name_fn
        self._write_local_option = write_local_option_fn
        self._rename_remote_control = rename_remote_control_fn
        self._start_host_after_take_back = start_host_after_take_back_fn
        self._send_held_message = send_held_message_fn
        self._full_access_payload = full_access_payload_fn
        self._return_full_access_chats_to_default = return_full_access_chats_to_default_fn
        self._turn_full_access_off_after_failure = turn_full_access_off_after_failure_fn
        self._restart_remote_control = restart_remote_control_fn
        self._await_host_restart_fn = await_host_restart_fn
        self._host_listens = host_listens_fn
        self._host_works = host_works_fn
        self._restart_host_when_idle = restart_host_when_idle_fn
        self._schedule_timezone = schedule_timezone_fn

    def register(self, app: Any) -> None:
        """Register the Remote Control, take-back, and Full access routes on app."""
        auth = self._require_auth()
        ingress = self._require_ingress()
        routes = (
            ("/remote-control", "get_remote_control", self.get_remote_control, ["GET"], False),
            ("/remote-control/<action>", "change_remote_control", self.change_remote_control, ["POST"], True),
            ("/tasks/<task_id>/take-back", "take_back_chat", self.take_back_chat, ["POST"], True),
            ("/full-access", "get_full_access", self.get_full_access, ["GET"], False),
            ("/full-access", "change_full_access", self.change_full_access, ["POST"], True),
        )
        for rule, endpoint, view, methods, needs_ingress in routes:
            wrapped = auth(ingress(view)) if needs_ingress else auth(view)
            app.add_url_rule(rule, endpoint, wrapped, methods=methods)

    def relay_writable_roots(self) -> list[str]:
        """Return the chat page's writable folders for a chat from the ChatGPT app, the memory folder last.

        The page sends task_writable_roots() with each turn; a chat from the app has only the process's config. Without
        these folders it may write only its start folder (codex_workdir) and asks before each change in CONFIG_ROOT.
        """
        return [*self._task_writable_roots(), *memory_home.root(self._paths.config_root)]

    def relay_writable_roots_args(self) -> list[str]:
        """Return relay_writable_roots() as command line options; the terminal's Codex takes them at its start."""
        return ["--config", "sandbox_workspace_write.writable_roots=" + json.dumps(self._relay_writable_roots())]

    def remote_host_env(self) -> dict[str, str]:
        """Return the environment of the host's commands: the same as a chat's, the key to Home Assistant included.

        A command from the ChatGPT app inherits it.
        """
        return self._codex_env()

    def house_zone(self) -> ZoneInfo | None:
        """Return Home Assistant's time zone, or None while it is not known."""
        name = self._schedule_timezone()
        return ZoneInfo(name) if name else None

    def make_remote_host(self) -> remote_host.RemoteHost:
        """Return the Remote Control host with this worker's folders and options; making it runs and writes nothing."""
        return remote_host.RemoteHost(
            run=remote_host.command_runner(self._codex_binary(), lambda: self._remote_host_env()),
            codex_home=self._paths.codex_home,
            state_path=self._paths.data_root / "remote_control.json",
            name_factory=lambda: self._read_options().get("remote_control_name"),
            signed_in=lambda: bool(self._codex_login_status().get("status_ok")),
            workdir_factory=self._codex_workdir_fn(),
            keep_folders=lambda: memory_home.keep_folders(
                self._paths.config_root, self._state.working_folder_choice["folder"], self._make_chosen_folder_fn()),
            zone=lambda: self._house_zone(),
        )

    def remote_control_refusal(self) -> str:
        """Return why the host may not run: the app option codex_sandbox is read-only; an empty text when it may.

        A session over the host's socket chooses its own sandbox within the managed requirements, and a command that a
        user allows in the ChatGPT app runs outside the sandbox. So only a host that does not run keeps to read-only.
        """
        return REMOTE_NEEDS_WRITE if self._read_options().get("codex_sandbox") == "read-only" else ""

    def resume_remote_control(self) -> None:
        """At the add-on's start, start the host if the owner left it on and Codex is signed in, then watch it.

        The watch also runs with the choice off: it keeps the writable folders of config.toml, and it looks at the host
        once the owner turns it on. With the read-only option the host stays down and the saved choice stays.
        """
        refusal = self._remote_control_refusal()
        if refusal and self._remote_control_supervisor().enabled():
            print(refusal, flush=True)
        elif self._remote_control_supervisor().enabled() and self._remote_control_supervisor().signed_in():
            self._write_host_inputs()
            self._remote_control_supervisor().resume()
            # The choice is on and the host starts: the page's sends wait while it drains and joins the socket.
            self._begin_shared_handoff()
        threading.Thread(target=self._remote_control_supervisor().watch, daemon=True, name="remote-host-watch").start()

    def stop_remote_control_for_sign_out(self) -> None:
        """Stop the host, if it is on, before Codex signs out; a stop that fails never keeps the owner signed in.

        The page's attached line closes before the existing stop path; the waiting messages use the local path only
        after a confirmed stop, when the host is meant to stay off.
        """
        try:
            if self._remote_control_supervisor().enabled():
                self._hold_for_remote_stop()
                state = self._remote_control_supervisor().stop_keeping_choice()
                self._finish_shared_host(state.get("state") == "off")
        except Exception as exc:  # noqa: BLE001 - the sign-out matters more than the stop.
            self._finish_shared_host(False)
            print(f"Remote Control could not be stopped before the sign-out: {type(exc).__name__}", flush=True)

    def remote_control_summary(self) -> dict[str, Any]:
        """Return what the integration needs: whether remote control is on, its state, and why the app cannot reach it."""
        state = self._remote_control_supervisor().snapshot()
        return {key: state.get(key) for key in ("enabled", "state", "down_reason")}

    def get_remote_control(self) -> Response:
        """Return the remote-control state: on or off, connected or not, machine name, pairing code, recent log.

        can_change says whether this person may turn it on or off: only an administrator on the page, never the API
        token. Nobody else gets the pairing code.
        """
        state = dict(self._remote_control_supervisor().snapshot())
        state["read_tools"] = REMOTE_CHAT_TOOLS
        if state.get("enabled") and self._state.shared_handoff_error:
            state["message"] = self._state.shared_handoff_error  # Why the page's messages wait in the queue.
        state["policy_warning"] = self._remote_control_refusal()
        if state["policy_warning"] and state["enabled"]:
            # The watch finds no host and advises off and on; on is refused, and off drops the saved choice.
            state["message"] = "Remote Control is not running."
        state["can_change"] = self._is_ingress_request() and self._ingress_admin()[0] is not None
        if not state["can_change"]:
            state.pop("pairing_code", None)
            state.pop("pairing_qr", None)
            state.pop("pairing_url", None)
        return jsonify({"ok": True, "remote_control": state})

    def save_remote_control_name(self, value: Any) -> bool:
        """Save the remote_control_name option, as the app's Configuration tab would; True when the worker's own copy has it too.

        Supervisor replaces every option on a save, so the saved options are read from Supervisor first and only the
        name changes. Those are the options as written, with any !secret reference kept; options.json holds resolved
        values and must not be sent back. Supervisor rewrites options.json only when the app starts, so the worker's
        copy gets the new name as well. Raises ValueError for a value that is not a name and RuntimeError when
        Supervisor cannot be reached or refuses. Returns False when Supervisor saved the name but the worker's copy could
        not be updated; the name then shows after the app restarts.

        One limit: the name the app shows is cut to remote_host.MAX_NAME_BYTES, so a longer value is refused rather
        than cut without a word. Other characters are not refused; remote_host.machine_name turns them into spaces.
        """
        if not isinstance(value, str) or len(value.strip()) > remote_host.MAX_NAME_BYTES:
            raise ValueError(f"Enter a name of up to {remote_host.MAX_NAME_BYTES} characters.")
        name = value.strip()
        headers = {"Authorization": f"Bearer {self._ha_token()}"}
        reqs = self._requests()
        try:
            info = reqs.get(f"{SUPERVISOR_SELF_URL}/info", headers=headers, timeout=15)
            info.raise_for_status()
            options = dict(info.json()["data"]["options"])
            options["remote_control_name"] = name
            saved = reqs.post(f"{SUPERVISOR_SELF_URL}/options", headers=headers, json={"options": options}, timeout=15)
            saved.raise_for_status()
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("Home Assistant did not save the name. Try again, or change it in the app's "
                               "Configuration tab.") from exc
        try:
            self._write_local_option("remote_control_name", name)
        except (OSError, ValueError):
            return False
        return True

    def write_local_option(self, key: str, value: Any) -> None:
        """Change one value in the worker's options.json, which only the worker's user can read; it can hold a token.

        The new text is written in the private GitHub folder, which codex-bwrap hides (HIDDEN_DIRS) and which is on the
        same file system, and then takes the name in one step. A write that fails leaves no file there.
        """
        options_path = self._paths.options_path
        os_mod = self._os()
        current = json.loads(options_path.read_text(encoding="utf-8")) if options_path.exists() else {}
        current[key] = value
        private = github_access.Store(options_path.parent / "github")
        private.ensure()
        descriptor, temporary = tempfile.mkstemp(prefix="options-", suffix=".tmp", dir=private.root)  # Mode 0600.
        try:
            with os_mod.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(current, handle)
            os_mod.replace(temporary, options_path)
        finally:
            Path(temporary).unlink(missing_ok=True)  # Already gone after the replace.

    def rename_remote_control(self) -> Response | tuple[Response, int]:
        """Save a new machine name from the app page; refused while remote control is on, since Codex reads it at start."""
        if self._remote_control_supervisor().enabled():
            return jsonify({"ok": False, "error": "Turn remote control off before you rename it."}), 409
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"name"}:
            return jsonify({"ok": False, "error": "Enter a name."}), 400
        try:
            applied = self._save_remote_control_name(payload["name"])
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502
        notice = ("The name is saved. The ChatGPT app may show this house under another name." if applied
                  else "The name is saved. It shows here after the app restarts.")
        return jsonify({"ok": True, "remote_control": self._remote_control_supervisor().snapshot(), "notice": notice})

    def change_remote_control(self, action: str) -> Response | tuple[Response, int]:
        """Turn remote control on or off, ask for a new pairing code, or save its machine name.

        Only from an administrator on the app page, never with the API token. Remote Control is part of every version;
        the owner's choice and the read-only app option decide. Failures and disallowed actions answer 409.
        """
        admin, refusal = self._ingress_admin()
        if admin is None:
            return jsonify({"ok": False, "error": refusal}), 403
        if action == "name":
            return self._rename_remote_control()
        if action in ("start", "pair") and (refusal := self._remote_control_refusal()):
            return jsonify({"ok": False, "error": refusal, "remote_control": self._remote_control_supervisor().snapshot()}), 409
        if action == "start":
            with self._state.lock:
                if self._state.shared_handoff in ("stopping", "stop failed"):
                    return jsonify({"ok": False, "error": self._state.shared_handoff_error or remote_host.STOP_FAILED}), 409
            was_enabled = self._remote_control_supervisor().enabled()
            if not was_enabled or self._host_state() != "ready":  # A host that runs keeps what it started with.
                self._write_host_inputs()
            state = self._remote_control_supervisor().start()
            if self._remote_control_supervisor().enabled():
                if not was_enabled:
                    for task_id in self._state.live_codex.live_chats():
                        self._release_live_chat(task_id)
                # Once Turn on is accepted, the page's sends wait while the local turns drain and the local process
                # stops; the socket joins and initializes before the sends resume. Also when the choice was saved as on
                # already: the page can still be on its own process then, and one that has joined stays as it is.
                self._begin_shared_handoff()
        elif action == "stop":
            # The page's attached line closes before the existing stop path; the local process becomes eligible only
            # after the host confirms stop.
            self._hold_for_remote_stop()
            state = self._remote_control_supervisor().stop()
            self._finish_shared_host(state.get("state") == "off")
        elif action == "pair":
            ok, state = self._remote_control_supervisor().pair()
            if not ok:
                return jsonify({"ok": False, "error": state.get("error") or "No pairing code.", "remote_control": state}), 409
        else:
            return jsonify({"ok": False, "error": "unknown action"}), 404
        # A failed stop has the state "error" with its line in `message`; only pair() writes an `error` of its own.
        problem = state.get("error") or (state.get("state") == "error" and state.get("message"))
        if problem:
            return jsonify({"ok": False, "error": problem, "remote_control": state}), 409
        return jsonify({"ok": True, "remote_control": state})

    def start_host_after_take_back(self, task_id: str) -> None:
        """Start the host again once the chat that was taken back is done, if the saved choice is still on.

        The page joins the host again once it is up, so the chat the phone took back goes on shared.
        """
        with self._state.lock:
            if task_id not in self._state.taken_back:
                return
            self._state.taken_back.discard(task_id)
            if self._state.taken_back or self._state.shared_handoff == "stop failed":
                return
            self._state.shared_handoff = ""
            if self._remote_control_allowed():
                self._write_host_inputs()
                self._remote_control_supervisor().resume()
                self._begin_shared_handoff()
                return
        self._start_next_queued()

    def send_held_message(self, task_id: str) -> None:
        """Run the message that the phone's hold stopped, in its own place, with its files, mode and command."""
        with self._state.lock:
            task = self._state.tasks[task_id]
            turns = self._task_turns(task)
            current = task.get("current_turn_id") or turns[-1]["turn_id"]
            index = next(index for index, turn in enumerate(turns) if turn["turn_id"] == current)
            held = turns.pop(index)
            kept = {key: value for key, value in held.items()
                    if key not in task_store.TURN_RESULT_FIELDS and key not in ("turn_id", "created_at", "updated_at", "codex_turn_id", "codex_input_id")}
            # open_turn adds the exchange and its reply again, so both leave the record it starts from.
            before = {**task, "turns": turns, "reply_history": list(task.get("reply_history") or [])[:-1]}
            prompt, session_id = str(task.get("prompt") or ""), str(task.get("session_id") or "")
            self._open_turn(task_id, before, {**self._new_turn(held["message"]), **kept},
                            task.get("chat_settings") or dict(DEFAULT_CHAT_SETTINGS))
        self._start_background_task(task_id, prompt, session_id=session_id, reply=held["message"])

    def take_back_chat(self, task_id: str) -> Response | tuple[Response, int]:
        """Take this chat back from the phone: stop the host, send the kept message, and start the host after its answer.

        Only an administrator on the page may press it, as for Turn off. The order matters: a host that stops in good
        order saves its loaded chats and loads them again at its start, so a host that started first could take the chat
        again. The worker does all of it, so the host comes back also when the page is closed (_run_background_task).
        While the phone's turn runs, the host may wait up to 60 seconds for it, but the stop has
        remote_host.STOP_SECONDS. When the host does not stop in time the cause is not seen: the page says so, the
        message stays and the host starts again.
        """
        admin, refusal = self._ingress_admin("take this chat back from Remote Control")
        if admin is None:
            return jsonify({"ok": False, "error": refusal}), 403
        with self._state.lock:
            task = self._state.tasks.get(task_id)
            if task is None:
                return jsonify({"ok": False, "error": "This chat does not exist."}), 404
            if not task.get("phone_holds_chat") or task.get("status") != "failed":
                return jsonify({"ok": False, "error": "Remote Control does not have this chat now."}), 409
            if self._full_locked(task_id):
                return jsonify({"ok": False, "error": "Another chat is working. Take this chat back when it is done."}), 409
            # The place is taken before the stop, so no other message can take it and a second press is refused.
            self._state.active_task_runners.add(task_id)
            self._state.taken_back.add(task_id)
        error, code = PHONE_NOT_STOPPED, 409
        confirmed = False
        try:
            # The page's attached line closes before the existing stop path; the host serves the other client on.
            self._hold_for_remote_stop()
            confirmed = self._remote_control_supervisor().stop_keeping_choice()["state"] == "off"
            if confirmed:
                if isinstance(self._state.live_codex, remote_host.SharedHost):
                    # The kept message sends locally while the host is down; the page joins again after its answer.
                    self._state.live_codex.leave()
                    self._state.live_codex = self._make_live_codex(local_only=True)
                self._send_held_message(task_id)
                return jsonify({"ok": True, "task_id": task_id, "status": "queued"})
        except Exception as exc:
            self._record_background_start_failure(task_id, exc)
            error, code = "Could not send the message. Try again.", 500
        if confirmed:
            self._start_host_after_take_back(task_id)
        else:
            with self._state.lock:
                self._state.taken_back.discard(task_id)
            self._finish_shared_host(False)
        self._start_next_queued(release=task_id)
        return jsonify({"ok": False, "error": error}), code

    def full_access_payload(self) -> dict[str, Any]:
        """The Full access switch as the page shows it: on or off, when and by whom, and the warning to confirm."""
        fa = self._full_access()
        setting = fa.read_setting()
        return {"enabled": setting["enabled"], "changed_at": setting["changed_at"], "changed_by": setting["changed_by"],
                "warning": fa.WARNING, "warning_id": fa.WARNING_ID}

    def return_full_access_chats_to_default(self) -> None:
        """Set each chat and each waiting message that asks for Full access back to Ask for approval.

        Runs when Full access is turned off, so turning it on again later starts
        every chat at Ask for approval. The turns already run keep the mode they ran with.
        """
        tasks_changed = False
        queue_changed = False
        with self._state.lock:
            for task_id, task in self._state.tasks.items():
                if task.get("permission_mode") != protected_policy.FULL_ACCESS_MODE:
                    continue
                task["permission_mode"] = protected_policy.DEFAULT_MODE
                tasks_changed = True
                try:
                    task_dir = self._get_task_dir(task_id)
                    task_dir.mkdir(parents=True, exist_ok=True)
                    task_store.atomic_json_write(task_dir / "task.json", task)
                except OSError as exc:
                    print(f"Could not save chat {task_id} in Ask for approval: {exc}", flush=True)
            for entry in self._state.message_queue:
                if entry.get("permission_mode") == protected_policy.FULL_ACCESS_MODE:
                    entry["permission_mode"] = protected_policy.DEFAULT_MODE
                    queue_changed = True
        if tasks_changed:
            try:
                self._save_task_index()
            except OSError as exc:
                print(f"Could not save the chats returned to Ask for approval: {exc}", flush=True)
        if queue_changed:
            try:
                self._save_message_queue()
            except OSError as exc:
                print(f"Could not save the queued messages returned to Ask for approval: {exc}", flush=True)

    def get_full_access(self) -> Response:
        return jsonify({"ok": True, "full_access": self._full_access_payload()})

    def change_full_access(self) -> Response | tuple[Response, int]:
        """Turn the Full access switch on or off: an administrator on the app page, and on only with the warning confirmed.

        The managed requirements are written again for the new setting, and remote
        control, if on, restarts so its Codex reads them. A chat's Codex reads them
        at its next turn.
        """
        admin, refusal = self._ingress_admin()
        if admin is None:
            return jsonify({"ok": False, "error": refusal}), 403
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
            return jsonify({"ok": False, "error": "enabled must be true or false"}), 400
        fa = self._full_access()
        if payload["enabled"] and payload.get("confirm") != fa.WARNING_ID:
            return jsonify({"ok": False, "error": "Read and confirm the Full access warning first."}), 400
        try:
            fa.set_enabled(payload["enabled"], admin["user_id"])
            fa.write_requirements()
        except (OSError, ValueError) as exc:
            print(f"Could not change Full access: {exc}", flush=True)
            restored = self._turn_full_access_off_after_failure(admin["user_id"])
            self._return_full_access_chats_to_default()
            self._restart_remote_control(now=True)
            if not restored:
                return jsonify({"ok": False, "error": FULL_ACCESS_STILL_ALLOWED}), 503
            return jsonify({"ok": False, "error": "Could not change Full access. It is off."}), 503
        if not payload["enabled"]:
            self._return_full_access_chats_to_default()
        print(f"Full access turned {'on' if payload['enabled'] else 'off'} by an administrator.", flush=True)
        # Off takes Full access away from the host's turns at once; on can wait until they end.
        self._restart_remote_control(now=not payload["enabled"])
        return jsonify({"ok": True, "full_access": self._full_access_payload()})

    def turn_full_access_off_after_failure(self, changed_by: str) -> bool:
        """Turn the switch off and write the shipped requirements again; return True only when both worked.

        Called when a change of the switch failed half way. While the requirements
        file still allows danger-full-access, the ChatGPT app's Codex can use Full
        access, so the caller must not say it is off. A start of the app writes
        the file again from the saved setting (main).
        """
        fa = self._full_access()
        try:
            fa.set_enabled(False, changed_by)
            fa.write_requirements()
        except (OSError, ValueError) as exc:
            print(f"{FULL_ACCESS_STILL_ALLOWED} ({exc})", flush=True)
            return False
        return True

    def restart_remote_control(self, *, now: bool = False) -> None:
        """Restart remote control, if it is on and may run, so its Codex reads what it takes at its start again.

        The restart waits for the page's work and for the work the host reports on its loaded threads, the chats the page
        never opened included; the page's sends wait in the queue meanwhile. With `now` it waits for nothing: Full
        access was taken away, and a turn that still has it must end.
        """
        if not self._remote_control_supervisor().enabled() or self._remote_control_refusal():
            return
        with self._state.lock:
            # A stop under way is left alone. After a failed one the host may hold old rules, so `now` asks again.
            if self._state.shared_handoff == "stopping" or (self._state.shared_handoff in ("restarting", "stop failed") and not now):
                return
            self._state.shared_handoff = "restarting"
        if not self._restart_host_when_idle(now=now):
            print("Remote Control restart waits for work on the page or on the host.", flush=True)
            threading.Thread(target=self._await_host_restart_fn(), daemon=True, name="remote-host-restart").start()

    def await_host_restart(self) -> None:
        """Keep a due restart until nothing works, and do it then."""
        while not self._restart_host_when_idle():
            self._time().sleep(worker_constants.RESTART_POLL_SECONDS)

    def host_listens(self) -> bool:
        """Whether a process listens on the host's socket; when none does, no host runs and no work can be lost."""
        sock_mod = self._socket()
        with sock_mod.socket(sock_mod.AF_UNIX) as probe:
            probe.settimeout(5)
            try:
                probe.connect(str(remote_host.host_socket_path(self._paths.codex_home)))
            except (FileNotFoundError, ConnectionRefusedError):
                return False
            except OSError:
                return True
        return True

    def host_works(self) -> bool:
        """Whether the host reports work on any thread it has loaded; also True when it runs and cannot be asked."""
        host = self._state.live_codex
        if isinstance(host, remote_host.SharedHost) and host.running():
            return host.host_reports_work()
        if not self._host_listens():
            return False
        client = self._joined_host()  # The page is not on the host now, so a client of its own asks.
        if client is None:
            return True
        try:
            return client.host_reports_work()
        finally:
            client.close()

    def restart_host_when_idle(self, *, now: bool = False) -> bool:
        """Do a due restart when nothing works; return False when it has to wait. The caller does not hold the lock."""
        with self._state.lock:
            if self._state.shared_handoff != "restarting":
                return True  # A stop took its place.
            if not now and (self._state.active_task_runners or self._state.running_processes):
                return False
        if not now and self._host_works():
            return False
        with self._state.lock:
            if self._state.shared_handoff != "restarting":
                return True
            self._state.shared_handoff = "stopping"
        self._close_shared_line()
        try:
            stopped = self._remote_control_supervisor().stop_keeping_choice().get("state") == "off"
        except Exception as exc:  # noqa: BLE001 - a stop that broke is a stop that failed.
            print(f"Remote Control could not be stopped for its restart: {type(exc).__name__}", flush=True)
            stopped = False
        if not stopped:
            self._finish_shared_host(False)
            return True
        with self._state.lock:
            if self._state.taken_back or not self._remote_control_supervisor().enabled():
                return True  # Take back starts the host after its answer; Turn off keeps it stopped.
            host = self._state.live_codex
            self._state.shared_handoff = "retry"
        if isinstance(host, remote_host.SharedHost):
            host.leave()
        self._write_host_inputs()
        self._remote_control_supervisor().resume()
        self._begin_shared_handoff(restart=True)
        return True

    def schedule_timezone(self):
        """Read the Home Assistant IANA time zone; unavailable metadata stays unavailable."""
        now = self._time().monotonic()
        with self._state.schedule_timezone_lock:
            if now < self._state.schedule_timezone_cache['until']:
                return self._state.schedule_timezone_cache['name']
        name = None
        token = self._ha_token()
        if token:
            try:
                with self._requests().Session() as client:
                    client.trust_env = False
                    with client.get(ha_client.api_url('config'), headers={'Authorization': 'Bearer ' + token},
                                    timeout=(3, 5), allow_redirects=False, stream=True) as response:
                        if response.status_code != 200:
                            raise ValueError()
                        raw = bytearray()
                        for chunk in response.iter_content(4096):
                            raw.extend(chunk)
                            if len(raw) > 262144:
                                raise ValueError()
                        candidate = json.loads(raw)['time_zone']
                        if not isinstance(candidate, str):
                            raise ValueError()
                        ZoneInfo(candidate)
                        name = candidate
            except Exception:
                name = None
        with self._state.schedule_timezone_lock:
            self._state.schedule_timezone_cache.update(name=name, until=now + (60 if name else 5))
        return name

    def terminal_launch(self) -> tuple[dict[str, str], str, list[str]]:
        """Return the environment, the folder and the command of the terminal's Codex; its mode and model are Codex's own."""
        return self._codex_env(), self._codex_workdir(), [self._codex_binary(), *self._relay_writable_roots_args(),
                                                            *hass_mcp.mcp_args(self._read_options(), sys.executable)]
