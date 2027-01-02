"""Message exchange session setup, app-server arguments, and live Codex host coordination.

This module never imports server or the other split message modules: MessageSession receives small reader functions
that read the worker's names at the moment of the call, so a test that replaces a name on server reaches this code
too. State, locks, and constants stay in server.py.
"""
from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, NamedTuple

import codex_host
import full_access
import ha_data_mcp
import hass_mcp
import memory_home
import remote_host
import scheduling
import tool_threads
import worker_constants
from approvals import COMMAND_APPROVAL
from safety_block import SafetyBlockSession
from worker_constants import (
    BACKUP_DIR, COMMAND_PASSWORD_RE, DEFAULT_CHAT_SETTINGS, FAST_SERVICE_TIER,
    LIVE_REPLY_SECONDS, PHONE_THREAD_HELD, SHARED_NOT_READY, TEXT_PASSWORD_RE,
)
from worker_state import WorkerPaths, WorkerState

PROMPT_KINDS = ("command", "command_input", "file_change", "other")
STATUS_TOOLS = {tool["name"] for tool in ha_data_mcp.STATUS_TOOLS}
# The fields of thread_load_params that Codex reads only when it loads a thread; each turn carries the others itself.
LOADED_ONCE = ("cwd", "developerInstructions")
# The start of the details of a message the shared connection did not take. Codex was not started for it, so the
# details do not say that it could not start.
SHARED_DETAIL = "The shared connection did not take the message"


class ExchangeEnd(NamedTuple):
    """How an exchange ended, on the live process or on a process of its own: what run_task reads after the launch."""

    session: Any
    returncode: int
    timed_out: bool
    stalled: bool
    error: Exception | None


def input_signature(parts):
    """Compare wire input with a host user item, ignoring display-only ranges."""
    return [{"type": part.get("type"), "text": part.get("text"), "path": part.get("path"),
             "url": part.get("url")} for part in parts if isinstance(part, dict)] if isinstance(parts, list) else None


def turn_text(prompt: str, turn: dict[str, Any]) -> str:
    """Return the text of a turn: the prompt as it is, or with the names of the files when the person typed nothing."""
    names = [str(item.get("name") or "") for item in turn.get("prompt_attachments") or [] if isinstance(item, dict)]
    if turn.get("message") or not any(names):
        return prompt
    # The prompt can still hold the page's own lines, such as changed permissions; they stay in front.
    return f"{prompt.rstrip()}\n\nAttached files: {', '.join(filter(None, names))}".lstrip()


class AppServerSession(SafetyBlockSession):
    """The worker's exchange: the command on a permission card is masked by command_redact, all other text by redact."""

    def __init__(self, *args: Any, command_redact: Callable[[str], str] | None = None, **kwargs: Any) -> None:
        """Keep the rule for commands; without one, redact masks them too."""
        super().__init__(*args, **kwargs)
        self.command_redact = command_redact or self.redact
        self._input_item_ids: set[str] = set()

    @property
    def confirmed_input_id(self) -> str | None:
        if self._turn_ended and len(self._input_item_ids) == 1:
            return next(iter(self._input_item_ids))
        return None

    def _item(self, method: str, item: dict[str, Any]) -> None:
        if item.get("type") == "userMessage" and isinstance(item.get("id"), str):
            sent = input_signature(self.turn_params.get("input"))
            if sent and sent == input_signature(item.get("content")):
                self._input_item_ids.add(item["id"])
        super()._item(method, item)

    def _publish_approval(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        """Mask a new command by its own rule while its card is made; the caller holds the lock."""
        if method != COMMAND_APPROVAL or params.get("kind", "command") != "command":
            super()._publish_approval(request_id, method, params)
            return
        command, text_redact = str(params.get("command") or ""), self.redact
        self.redact = lambda text: self.command_redact(text) if text == command else text_redact(text)
        try:
            super()._publish_approval(request_id, method, params)
        finally:
            self.redact = text_redact


class MessageSession:
    """Session builders, turn policy helpers, and live Codex exchange control."""

    def __init__(
        self,
        *,
        paths: WorkerPaths,
        state: WorkerState,
        helper_tracker: Callable[[], Any],
        shared_host_factory: Callable[..., remote_host.SharedHost],
        remote_control_supervisor: Callable[[], Any],
        codex_binary: Callable[[], str],
        app_server_session_cls: Callable[[], Any],
        exchange_end_cls: Callable[[], Any],
        launch_refused_exc: Callable[[], type[Exception]],
        phone_holds_exc: Callable[[], type[Exception]],
        os_module: Callable[[], Any],
        subprocess_module: Callable[[], Any],
        threading_module: Callable[[], Any],
        time_module: Callable[[], Any],
        write_task_log: Callable[[str, str, str], None],
        data_mcp_args: Callable[[], list[str]],
        scheduling_mcp_args: Callable[[], list[str]],
        github_mcp_args: Callable[[], list[str]],
        read_options: Callable[[], dict[str, Any]],
        chat_files_dir: Callable[[str], Path],
        private_writable_root: Callable[[Path], list[str]],
        task_writable_roots: Callable[[], list[str]],
        codex_workdir: Callable[[], str],
        build_page_instructions: Callable[[], str],
        unattended_run: Callable[[dict[str, Any]], bool],
        resolve_chat_settings: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        redact: Callable[..., str],
        forget_secret_diffs: Callable[[list[dict[str, Any]]], None],
        record_diagnostic: Callable[..., Any],
        utc_now: Callable[[], str],
        note_activity_approvals: Callable[[str, str, list[dict[str, Any]], bool], None],
        needs_yes_steps: Callable[[list[dict[str, Any]]], bool],
        current_turn: Callable[[dict[str, Any]], dict[str, Any]],
        update_task: Callable[..., bool],
        notify_permission_async: Callable[[str, dict[str, Any] | None, Any], None],
        record_activity_event: Callable[[str, dict[str, Any]], None],
        extract_session_id: Callable[[dict[str, Any]], str | None],
        task_mode_settings: Callable[[str, dict[str, Any] | None], dict[str, str]],
        command_fields: Callable[[str | None, str], dict[str, Any]],
        prompt_attachment_paths: Callable[[str, dict[str, Any]], list[Path]],
        reasoning_summary: Callable[[dict[str, Any]], str],
        turn_model: Callable[[str], dict[str, str]],
        open_plain_file: Callable[[Path], Any],
        codex_env: Callable[[], dict[str, str]],
        auth_signature: Callable[[], Any],
        without_remote_control: Callable[[dict[str, str]], dict[str, str]],
        remote_control_refusal: Callable[[], Any],
        session_rollout_path: Callable[[str], Path | None],
        terminate_and_reap_process: Callable[[Any], bool],
        checkpoint: Callable[[str], None],
        wait_for_exchange: Callable[[Any, float, float], str],
        turn_command: Callable[[str], str | None],
        task_cancellation_requested: Callable[[str], bool],
        drop_credential_backups: Callable[[Path], None],
        get_run_dir: Callable[[str], Path],
        build_app_server_args_fn: Callable[[], list[str]],
        create_approval_session_fn: Callable[..., Any],
        live_tool_programs_fn: Callable[[], list[str]],
        spawn_live_process_fn: Callable[[list[str], dict[str, str]], Any],
        remote_control_allowed_fn: Callable[[], bool],
        release_live_chat_fn: Callable[[str], None],
        live_thread_fn: Callable[..., tuple[str, Any]],
        end_live_turn_fn: Callable[[Any, str, Any, str, float], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._paths = paths
        self._state = state
        self._helper_tracker = helper_tracker
        self._shared_host_factory = shared_host_factory
        self._remote_control_supervisor = remote_control_supervisor
        self._codex_binary = codex_binary
        self._app_server_session_cls = app_server_session_cls
        self._exchange_end = exchange_end_cls
        self._launch_refused_exc = launch_refused_exc
        self._phone_holds_exc = phone_holds_exc
        self._os = os_module
        self._subprocess = subprocess_module
        self._threading = threading_module
        self._time = time_module
        self._write_task_log = write_task_log
        self._data_mcp_args = data_mcp_args
        self._scheduling_mcp_args = scheduling_mcp_args
        self._github_mcp_args = github_mcp_args
        self._read_options = read_options
        self._chat_files_dir = chat_files_dir
        self._private_writable_root = private_writable_root
        self._task_writable_roots = task_writable_roots
        self._codex_workdir = codex_workdir
        self._build_page_instructions = build_page_instructions
        self._unattended_run = unattended_run
        self._resolve_chat_settings = resolve_chat_settings
        self._redact = redact
        self._forget_secret_diffs = forget_secret_diffs
        self._record_diagnostic = record_diagnostic
        self._utc_now = utc_now
        self._note_activity_approvals = note_activity_approvals
        self._needs_yes_steps = needs_yes_steps
        self._current_turn = current_turn
        self._update_task = update_task
        self._notify_permission_async = notify_permission_async
        self._record_activity_event = record_activity_event
        self._extract_session_id = extract_session_id
        self._task_mode_settings = task_mode_settings
        self._command_fields = command_fields
        self._prompt_attachment_paths = prompt_attachment_paths
        self._reasoning_summary = reasoning_summary
        self._turn_model = turn_model
        self._open_plain_file = open_plain_file
        self._codex_env = codex_env
        self._auth_signature = auth_signature
        self._without_remote_control = without_remote_control
        self._remote_control_refusal = remote_control_refusal
        self._session_rollout_path = session_rollout_path
        self._terminate_and_reap_process = terminate_and_reap_process
        self._checkpoint = checkpoint
        self._wait_for_exchange = wait_for_exchange
        self._turn_command = turn_command
        self._task_cancellation_requested = task_cancellation_requested
        self._drop_credential_backups = drop_credential_backups
        self._get_run_dir = get_run_dir
        self._build_app_server_args = build_app_server_args_fn
        self._create_approval_session = create_approval_session_fn
        self._live_tool_programs = live_tool_programs_fn
        self._spawn_live_process = spawn_live_process_fn
        self._remote_control_allowed = remote_control_allowed_fn
        self._release_live_chat = release_live_chat_fn
        self._live_thread = live_thread_fn
        self._end_live_turn = end_live_turn_fn

    def reader_thread(self, task_id: str, stream_name: str, handle) -> None:
        """Copy one Codex output stream to the task log, line by line, until it closes.

        The app-server session reads stdout itself (AppServerSession.read); this
        thread only copies stderr.
        """
        for line in iter(handle.readline, ""):
            if not line:
                break
            self._write_task_log(task_id, stream_name, line)

    def count_new_prompts(self, counts: Any, records: list[dict[str, Any]], previous: dict[str, Any]) -> dict[str, int]:
        """Add each newly announced permission request to the conversation's prompt counts by kind.

        The counts belong to the whole conversation (every exchange of the task),
        so the end-to-end test can read how many prompts one scripted session raised.
        """
        totals = {kind: 0 for kind in PROMPT_KINDS}
        if isinstance(counts, dict):
            for kind in PROMPT_KINDS:
                value = counts.get(kind)
                totals[kind] = value if isinstance(value, int) and value >= 0 else 0
        for item in records:
            if item["approval_id"] not in previous:
                kind = item.get("prompt_kind") if item.get("prompt_kind") in PROMPT_KINDS else "other"
                totals[kind] += 1
        totals["total"] = sum(totals[kind] for kind in PROMPT_KINDS)
        return totals

    def build_app_server_args(self) -> list[str]:
        """Start the bidirectional CLI transport that the page uses for every permission mode.

        The two approval flags are Default's values for the process. Each thread and
        turn then sends its own mode's sandbox, approval policy and reviewer
        (task_mode_settings), and those replace them, so a chat gets only its mode's
        settings. Scheduled runs start with the same tools as page chats. Both get
        the Home Assistant MCP server when its option is on (hass_mcp.py).
        """
        return [self._codex_binary(), "app-server", "--config", 'approval_policy="on-request"',
                "--config", 'approvals_reviewer="user"',
                *self._data_mcp_args(), *self._scheduling_mcp_args(), *self._github_mcp_args(),
                *hass_mcp.mcp_args(self._read_options(), sys.executable)]

    def bind_chat_thread(self, task_id: str, thread_id: Any) -> None:
        """Bind a Codex thread to the task's chat, and log one line when the map refuses it.

        A refused thread leaves the chat's tools answering "No running exchange", so the log says why.
        """
        if not tool_threads.CHATS.bind(task_id, thread_id):
            print(f"Tool requests of thread {str(thread_id)[:64]!r} are not bound to task {task_id}: the id is not a "
                  "lower-case Codex thread id, or another chat holds the thread.", flush=True)

    def is_live_summary_update(self, event: dict[str, Any]) -> bool:
        """Tell whether an event is a streamed update of a reasoning summary.

        Each update holds the whole summary so far, so writing every one to codex.log would repeat the text once for each
        delta. The completed item still writes the final text to the log one time.
        """
        item = event.get("item")
        return event.get("type") == "item.updated" and isinstance(item, dict) and item.get("type") == "reasoning"

    def shared_policy_fields(self, sandbox: str) -> dict[str, Any]:
        """Return the sandboxPolicy of one sandbox mode, without the writable folders (turn_policy adds them)."""
        if sandbox == "danger-full-access":
            return {"type": "dangerFullAccess"}
        return {"type": "readOnly" if sandbox == "read-only" else "workspaceWrite", "networkAccess": False}

    def turn_policy(self, task_id: str, settings: dict[str, str], *folders: Path) -> dict[str, Any]:
        """Return the policy fields of a chat's turn for its mode's settings (protected_policy.mode_settings).

        turn/start and thread/settings/update take the same fields; review/start has none, so a review on the shared host
        gets them by a settings update first. folders are the private folders of one exchange, such as its backup folder;
        an update names none, because it holds for later turns and a folder that is gone makes every command fail.
        """
        policy = self.shared_policy_fields(settings["sandbox"])
        if settings["sandbox"] == "workspace-write":
            private = [root for folder in (*folders, self._chat_files_dir(task_id))
                       for root in self._private_writable_root(folder)]
            # The memory folder is last: it opens a folder that .codex closes.
            policy["writableRoots"] = [*self._task_writable_roots(), *private, *memory_home.root(self._paths.config_root)]
        return {"sandboxPolicy": policy, "approvalPolicy": settings["approval_policy"],
                "approvalsReviewer": settings["approvals_reviewer"]}

    def thread_load_params(self, settings: dict[str, str]) -> dict[str, Any]:
        """Return the fields that thread/start and thread/resume take for a chat of the page in this mode."""
        return {"cwd": self._codex_workdir(), "sandbox": settings["sandbox"], "approvalPolicy": settings["approval_policy"],
                "approvalsReviewer": settings["approvals_reviewer"],
                # Sent on resume too: Codex keeps the first value in the thread, but uses this one after a compaction.
                "developerInstructions": self._build_page_instructions()}

    def create_approval_session(
        self,
        task_id: str, proc: Any, prompt: str, final_file: Path,
        session_id: str | None, session_holder: dict[str, str], options: dict[str, Any],
        status_calls: list[dict[str, Any]] | None = None,
        open_thread: Callable[[dict[str, Any]], tuple[str, Any]] | None = None,
    ) -> Any:
        """Bind one app-server exchange to its task and live activity, with secret values redacted.

        Each usable ask_owner or report_failure call of the turn is added to status_calls.

        Without open_thread the session owns proc, a process for this one exchange. With it, proc is None:
        open_thread(thread_params) loads the chat's thread in the live process of codex_host and returns the thread id
        and that process (it raises codex_host.HostError when it cannot), and the session sends only the turn.
        """
        with self._state.lock:
            task = self._state.tasks.get(task_id, {})
            turn_id = str(task.get("current_turn_id") or "")
            unattended = self._unattended_run(task)
            latest_turn = copy.deepcopy((task.get("turns") or [{}])[-1])
            execution = latest_turn.get("execution_settings") or self._resolve_chat_settings(
                task.get("chat_settings", DEFAULT_CHAT_SETTINGS), options)

        text_passwords = TEXT_PASSWORD_RE
        command_passwords = COMMAND_PASSWORD_RE

        def approval_redact(text: str, passwords: re.Pattern[str] = text_passwords) -> str:
            """Hide what redact() hides, then the value after a password label."""
            return passwords.sub(r"\1[redacted]", self._redact(text, options))

        def redact_event(value: Any, passwords: re.Pattern[str] = text_passwords) -> Any:
            """Redact string values without changing protocol keys or JSON syntax; a command reads as on its card."""
            if isinstance(value, str):
                return approval_redact(value, passwords)
            if isinstance(value, dict):
                return {key: redact_event(item, command_passwords if key == "command" else passwords)
                        for key, item in value.items()}
            if isinstance(value, list):
                return [redact_event(item, passwords) for item in value]
            return value

        def active() -> bool:
            """Refuse stale requests, ended processes, and cancelled exchanges under the lock."""
            task = self._state.tasks.get(task_id, {})
            # The live process is never in running_processes: a cancel there would end it for every chat.
            holder = self._state.live_codex.process if open_thread else self._state.running_processes.get(task_id)
            return (task.get("status") == "running" and not task.get("cancellation_requested")
                    and str(task.get("current_turn_id") or "") == turn_id
                    and holder is proc and proc.poll() is None)

        # Set once a single-request or overlapping chat notice no longer applies, withdrawing a delayed send.
        alerts: dict[str, Any] = {}
        overlap_alert: Any = None
        threading_mod = self._threading()

        def save_approvals(records: list[dict[str, Any]]) -> None:
            """Save display-only decisions on the matching exchange, including expiration, and announce a new request."""
            nonlocal overlap_alert
            self._forget_secret_diffs(records)
            self._record_diagnostic("approvals", task_id, records)
            pending = [item for item in records if item["status"] == "pending"]
            pending_ids = {item["approval_id"] for item in pending}
            # Before anything can fail: an answered, expired, or superseded notice must not be announced late.
            for approval_id in list(alerts):
                if len(pending) > 1 or approval_id not in pending_ids:
                    alerts.pop(approval_id).set()
            if not pending and overlap_alert is not None:
                overlap_alert.set()
                overlap_alert = None
            task = self._state.tasks.get(task_id, {})
            if str(task.get("current_turn_id") or "") != turn_id:
                return
            previous = {item["approval_id"]: item for item in task.get("approvals") or []}
            counts = self.count_new_prompts(task.get("approval_counts"), records, previous)
            approved_now = False
            for item in records:
                older = previous.get(item["approval_id"], {})
                item["turn_id"] = turn_id
                item["requested_at"] = older.get("requested_at") or self._utc_now()
                if item["status"] != "pending":
                    item["resolved_at"] = older.get("resolved_at") or self._utc_now()
                    if item["status"] in {"allowed", "approved"} and older.get("status") in {None, "pending"}:
                        approved_now = True
            self._note_activity_approvals(task_id, turn_id, records, approved_now)
            needs_yes = self._needs_yes_steps(records)
            if needs_yes:
                # On the exchange only, so a later message keeps it; update_task saves it with the records.
                self._current_turn(task)["needs_yes"] = needs_yes
            if not self._update_task(task_id, approvals=records, approval_counts=counts,
                                     **({"status": "cancelled"} if task.get("cancellation_requested") else {})):
                return
            # The task now waits for the user, who may not have the chat open.
            if not any(item["approval_id"] not in previous for item in pending):
                return
            if len(pending) == 1 and overlap_alert is None:
                alerts[pending[0]["approval_id"]] = alert = threading_mod.Event()
                self._notify_permission_async(task_id, pending[0], alert)
            elif overlap_alert is None:
                overlap_alert = threading_mod.Event()
                self._notify_permission_async(task_id, None, overlap_alert)

        def event(event: dict[str, Any]) -> None:
            """Record one event in the task log and the chat's steps, without logging raw RPC requests.

            A live summary update goes to the steps only (is_live_summary_update). The token numbers go to the chat's
            record in memory only: the update that ends the turn saves them.
            """
            if event.get("type") == "token_usage":
                task = self._state.tasks.get(task_id, {})
                if str(task.get("current_turn_id") or "") == turn_id:
                    task["token_usage"] = {key: event[key] for key in ("last_tokens", "total_tokens", "context_window")}
                return
            event = redact_event(event)
            if not self.is_live_summary_update(event):
                self._write_task_log(task_id, "stdout", json.dumps(event))
            self._record_activity_event(task_id, event)
            if status_calls is not None and event.get("type") == "item.completed":
                call = self.status_call(event.get("item"))
                if call is not None:
                    status_calls.append(call)
            found = self._extract_session_id(event)
            if found and not session_holder.get("session_id"):
                session_holder["session_id"] = found
                self._update_task(task_id, session_id=found)
            if found:
                # The session emits thread.started just before sending the turn, after preparation.
                self.bind_chat_thread(task_id, found)
            if event.get("type") == "agent.threads" and event.get("parent") == session_holder.get("session_id"):
                # A sub-agent of this chat: its tool calls name its own thread.
                for child in event.get("threads") or []:
                    self.bind_chat_thread(task_id, child)

        # The chat's permission mode is only these three Codex settings (protected_policy.MODES).
        settings = self._task_mode_settings(task_id, options)
        thread_params = self.thread_load_params(settings)
        if session_id:
            thread_params["threadId"] = session_id
        model = execution["model"]
        if model not in {"default", "gpt-5.3-codex"}:
            thread_params["model"] = model
        policy = self.turn_policy(task_id, settings, final_file.parent / BACKUP_DIR)
        if open_thread:
            thread_params["threadId"], proc = open_thread(thread_params)
        assert proc is not None
        model_field = self._turn_model(model)
        # A turn that names no model and whose chat chose no Fast setting has fast None (turn_fast), so it sends no tier.
        tier_field = self.turn_service_tier(execution)
        command = latest_turn.get("command")
        helpers = self._helper_tracker()
        # The exchange that starts now belongs to this worker turn; a spawn binds its row to the message that started it.
        helpers.begin(task_id, turn_id, str(thread_params.get("threadId") or ""))
        return self._app_server_session_cls()(
            proc.stdin, lock=self._state.lock, thread_params=thread_params, command=command,
            turn_params=self._command_fields(command, str(latest_turn.get("message") or "")) if command else {
                         "input": [{"type": "text", "text": turn_text(prompt, latest_turn)},
                                   *({"type": "localImage", "path": str(path)}
                                     for path in self._prompt_attachment_paths(task_id, latest_turn))],
                         # No outputSchema: the thread stores the answer as plain text, and the status comes from
                         # the ask_owner and report_failure calls (apply_status_calls).
                         **model_field,
                         "effort": execution["reasoning_effort"], "summary": self._reasoning_summary(options),
                         **tier_field,
                         **policy},
            on_event=event, on_approvals=save_approvals,
            on_final=lambda text: final_file.write_text(text, encoding="utf-8"),
            is_active=active, redact=approval_redact, owns_connection=open_thread is None,
            unattended=unattended, command_redact=lambda text: approval_redact(text, command_passwords),
            helpers=helpers, helper_chat=task_id,
            # Read again: in a Read only chat the turn's own options say read-only too (task_options).
            read_only_option=self._read_options().get("codex_sandbox") == "read-only",
        )

    def turn_service_tier(self, execution: dict[str, Any]) -> dict[str, str | None]:
        """Return the serviceTier field of turn/start: Fast or the standard tier, named on every turn of a model with Fast.

        Codex keeps a turn's tier for the turns after it, so leaving the field out would keep an earlier choice. Settings
        saved before the field existed, and models without Fast, send nothing and keep Codex's own choice.
        """
        fast = execution.get("fast")
        if fast is None:
            return {}
        return {"serviceTier": FAST_SERVICE_TIER if fast else None}

    def status_call(self, item: Any) -> dict[str, Any] | None:
        """Return a finished ask_owner or report_failure call from an exchange event's item, or None.

        The arguments are the model's text: a call that breaks the tool's limits is not used.
        """
        if not isinstance(item, dict) or item.get("type") != "mcp_tool_call" or item.get("status") != "completed":
            return None
        tool = item.get("tool")
        arguments = item.get("arguments")
        if item.get("server") != "home_assistant_data" or tool not in STATUS_TOOLS:
            return None
        try:
            ha_data_mcp.record_status(tool, arguments)
        except ValueError:
            return None
        if tool == "report_failure":
            return {"tool": tool, "reason": arguments["reason"].strip()}
        return {"tool": tool, "question": arguments["question"].strip(), "choices": arguments.get("choices", [])}

    def exchange_unattended(self, task_id: str) -> bool:
        """Return whether nobody attends the chat's current exchange, so its question must not leave the chat waiting."""
        with self._state.lock:
            return self._unattended_run(self._state.tasks.get(task_id, {}))

    def clean_choices(self, value: Any) -> list[str]:
        """Return the answers Codex offered with its question: text only, distinct, at most three, none overly long."""
        choices: list[str] = []
        max_len = ha_data_mcp.CHOICE_MAX_LENGTH
        max_count = ha_data_mcp.CHOICES_MAX
        for item in value if isinstance(value, list) else []:
            text = " ".join(item.split()) if isinstance(item, str) else ""
            if not text or len(text) > max_len or text.casefold() in {choice.casefold() for choice in choices}:
                continue
            choices.append(text)
            if len(choices) == max_count:
                break
        return choices

    def live_tool_programs(self) -> list[str]:
        """Name the tool programs that must be ready before a chat is live: the required ones of build_app_server_args.

        The GitHub program is not required (github_mcp_args), so a chat never waits for it.
        """
        names = ["home_assistant_data"]
        if scheduling.SCHEDULED_RUNS:
            names.append("codex_scheduling")
        return names

    def _rule_file_text(self, path: Path) -> str | None:
        """Return a rule file's text for the fingerprint, or None when it is not a regular file or cannot be read."""
        try:
            with self._open_plain_file(path) as stream:
                return stream.read().decode("utf-8", errors="replace")
        except OSError:
            return None

    def live_fingerprint_rows(self) -> dict[str, Any]:
        """Return what reaches the live process or a new thread at its start; codex_host hashes each row.

        A change in any row makes a restart due before the next message (design section 4.1). AGENTS.md is a row
        because it is the owner's tool for rules, so an edit reaches the next message.
        """
        environ = self._os().environ
        return {
            "environment": self._codex_env(),
            "arguments": self._build_app_server_args(),
            "sign_in": self._auth_signature(),
            "versions": [environ.get("ADDON_VERSION", ""), environ.get("CODEX_VERSION", "")],
            # CODEX_AGENTS_LINK is normally a link to AGENTS_PATH and then gives None. It counts only when the owner keeps a
            # regular file there, which link_agents_file() leaves alone and Codex loads instead.
            "rules": [self._rule_file_text(path) for path in (
                full_access.REQUIREMENTS_PATH, self._paths.agents_path, self._paths.codex_agents_link,
                self._paths.legacy_agents_path)],
            "page_instructions": self._build_page_instructions(),
            # A loaded thread keeps the folder it started in, so a folder that is gone (or back) needs a new process.
            "working_folder": self._codex_workdir(),
        }

    def spawn_live_process(self, args: list[str], env: dict[str, str]) -> Any:
        """Start the live process in the way run_task starts a process for one exchange."""
        sp = self._subprocess()
        return sp.Popen(args, cwd=self._codex_workdir(), env=self._without_remote_control(env), stdin=sp.PIPE,
                        stdout=sp.PIPE, stderr=sp.PIPE, text=True, bufsize=1)

    def remote_control_allowed(self) -> bool:
        """Whether the page may run on the Remote Control host: the owner's choice is on and no policy refuses it.

        No version check is made here: Remote Control is part of every version, and the owner's choice and the
        read-only app option decide. The supervisor is made later in this module, so it is looked up when the call
        runs; before it exists the answer is False and the page keeps its own process.
        """
        supervisor = self._remote_control_supervisor()
        if supervisor is None or not supervisor.enabled():
            return False
        return not self._remote_control_refusal()

    def live_host_wiring(self, **limits: float) -> dict[str, Any]:
        """Return the callables and time limits every host the page runs on is wired with."""
        return {
            "args": lambda: self._build_app_server_args(),
            "env": lambda: self._codex_env(),
            "fingerprint_rows": lambda: self.live_fingerprint_rows(),
            "session_file": lambda thread_id: self._session_rollout_path(thread_id),
            "redact": lambda text: self._redact(text),
            "log": lambda line: print(line, flush=True),
            "lock": self._state.lock,
            "helpers": self._helper_tracker(),
            **{"reply_timeout": LIVE_REPLY_SECONDS, **limits},
        }

    def make_live_codex(self, *, local_only: bool = False, **limits: float) -> codex_host.CodexHost:
        """Return the host the page's messages run on, wired to this worker; limits are codex_host's time limits (tests).

        The callables look each name up when they run, so a test can patch the module function.

        With Remote Control on and allowed, and the host's socket link there to join, the page joins the host and the
        shared host runs the messages; otherwise the worker keeps its own process. `local_only` keeps the worker's
        process even then, for the one exchange a Take back sends while the host is down.
        """
        wiring = self.live_host_wiring(**limits)
        socket_path = remote_host.host_socket_path(self._paths.codex_home)
        if not local_only and self._remote_control_allowed() and socket_path.exists():
            return self._shared_host_factory(**limits)
        return codex_host.CodexHost(
            spawn=lambda args, env: self._spawn_live_process(args, env),
            reap=lambda process: self._terminate_and_reap_process(process),
            enabled=lambda: bool(self._read_options().get("warm_start")),
            **wiring)

    def join_shared_host(self) -> remote_host.SharedHost | None:
        """Join the host's socket for a handoff, retrying initialization once."""
        for _ in range(2):
            host = self._shared_host_factory()
            if host.ready_for_message():
                return host
            host.close()
        return None

    def live_host_for(self, task_id: str) -> codex_host.CodexHost | None:
        """Return the host that takes this message, or None when the message needs a process of its own.

        While the page is on the shared host there is no such process: the message waits for the line to come back, and
        is refused with a clear status when it does not. A page that got its own process back meanwhile uses that.

        A host whose socket refuses the connection, or is gone, is looked at at once and started again. The message
        waits for that start only, and takes the line of the new host. When the host stays down, no host works in
        the chats, so the message gets a process of its own.
        """
        time_mod = self._time()
        deadline = time_mod.monotonic() + worker_constants.SHARED_JOIN_SECONDS
        while isinstance(host := self._state.live_codex, remote_host.SharedHost):
            if host.join():
                return host
            self._checkpoint(task_id)
            state = self.revive_gone_host()
            if state == "error":
                return None
            if state == "starting":
                self.wait_for_remote_start(lambda: self._checkpoint(task_id))
                # The start is over: the line gets its time again, on the new host.
                deadline = time_mod.monotonic() + worker_constants.SHARED_JOIN_SECONDS
                continue
            if time_mod.monotonic() >= deadline:
                raise self._launch_refused_exc()(
                    ConnectionError("the shared line is down"), SHARED_NOT_READY, SHARED_DETAIL)
            time_mod.sleep(0.2)
        return host if host.ready_for_message() else None

    def wait_for_remote_start(self, checkpoint: Callable[[], None] | None = None) -> None:
        """Wait for the current Remote Control start, checking for cancellation when called by a runner."""
        supervisor = self._remote_control_supervisor()
        while supervisor.state == "starting":
            if checkpoint is not None:
                checkpoint()
            self._time().sleep(0.05)

    def revive_gone_host(self) -> str:
        """Look at a Remote Control host whose socket does not answer; return its state after it, or "" otherwise.

        Nothing is asked while a stop, a restart or a handoff is under way or a chat was taken back: the host is then
        down on purpose. While an exchange runs on a process of its own, no host is started beside it.
        """
        supervisor = self._remote_control_supervisor()
        if supervisor is None or self._state.shared_handoff or self._state.taken_back:
            return ""
        if not self._remote_control_allowed():
            return ""
        if supervisor.state == "starting":
            return "starting"
        if not supervisor.gone():
            return ""
        return supervisor.revive(start=not self._state.running_processes)

    def run_live_exchange(
        self,
        task_id: str, prompt: str, final_file: Path, session_id: str | None, session_holder: dict[str, str],
        options: dict[str, Any], status_calls: list[dict[str, Any]], timeout: float, stall_seconds: float,
    ) -> ExchangeEnd | None:
        """Run one exchange as a turn of the chat's thread in the live process.

        Return None when the live process cannot take the exchange before turn/start is sent (switched off, signed out,
        a failed start or wake); run_task then starts a process for this exchange, as before. On the shared host the same
        failure raises LaunchRefused instead, so that no second process works beside the host. The chat stays live after
        the exchange unless Remote Control is on. A timeout, a stall or a cancel interrupts only this chat's turn.
        """
        host = self.live_host_for(task_id)
        if host is None:
            return None
        shared = isinstance(host, remote_host.SharedHost)
        session = self.load_live_chat(host, task_id, prompt, final_file, session_id, session_holder, options, status_calls)
        if session is None:
            return None
        with self._state.lock:
            self._state.approval_sessions[task_id] = session
        self._write_task_log(task_id, "worker", "Codex runs this message in its live process.")
        errors_mark = host.stderr_mark()
        try:
            try:
                if isinstance(host, SharedChatHost):
                    host.start_page_exchange(session)
                else:
                    session.start()
            except (OSError, ValueError) as exc:
                session.close()
                if shared:
                    raise self._launch_refused_exc()(
                        exc, "The shared connection ended while sending. Check the chat history before retrying.",
                        "The shared connection ended while the message was sent",
                    ) from exc
                # turn/start did not reach Codex, so nothing ran: the start path takes the message.
                # session.start() emits thread.started before writing turn/start, so clear any provisional new-chat id.
                if not session_id and session_holder.get("session_id"):
                    session_holder.pop("session_id", None)
                    self._update_task(task_id, session_id="")
                self._write_task_log(task_id, "worker", f"The live Codex process could not start the turn ({exc}); "
                                                        "starting Codex for it.")
                return None
            outcome = self._wait_for_exchange(session, timeout, stall_seconds)
            self._end_live_turn(host, task_id, session, outcome, stall_seconds)
            error = RuntimeError(session.error) if session.error else None
            if outcome != "finished" or error is not None or session.returncode:
                for line in host.stderr_since(errors_mark):
                    self._write_task_log(task_id, "stderr", line)
            return self._exchange_end()(session, session.returncode, outcome == "timeout", outcome == "stalled", error)
        finally:
            host.detach(task_id)
            if not shared and self._remote_control_supervisor().enabled():
                self._release_live_chat(task_id)
            with self._state.lock:
                sessions = self._state.approval_sessions
                if sessions.get(task_id) is session:
                    sessions.pop(task_id, None)

    def load_live_chat(
        self, host: codex_host.CodexHost, task_id: str, prompt: str, final_file: Path, session_id: str | None,
        session_holder: dict[str, str], options: dict[str, Any], status_calls: list[dict[str, Any]],
    ) -> Any:
        """Load the chat's thread in the live process and attach a session to it; nothing of the turn is sent yet.

        Return None when the worker's own live process cannot load it: the message then gets a process of its own. On
        the shared host the same failure raises LaunchRefused. A load that got no reply is tried once more, and only
        while no turn has been sent: on a new line to the same host (fresh_shared_line) when the connection is given
        up, and on that same connection when another chat keeps it. The turn runs on the thread that the load which
        succeeded returned; for a new chat, the first load may leave an empty chat behind on the host.
        """
        shared = isinstance(host, remote_host.SharedHost)
        line = host.generation if shared else -1

        def open_thread(params: dict[str, Any]) -> tuple[str, Any]:
            thread_id, process = self._live_thread(task_id, params, host=host)
            if shared and session_id and thread_id != session_id:
                raise codex_host.HostError("the load returned another chat than the saved one")
            return thread_id, process

        def load() -> Any:
            # After a failed wake, or a cancel while a new chat loaded, the host may hold a thread that is not this
            # chat's conversation: it lets that thread go, so this message resumes the chat's own.
            host.follow(task_id, session_id)
            session = self._create_approval_session(
                task_id, None, prompt, final_file, session_id, session_holder, options, status_calls,
                open_thread=open_thread)
            host.attach(task_id, session)
            return session

        try:
            try:
                return load()
            except codex_host.HostError as exc:
                if not shared or PHONE_THREAD_HELD in str(exc):
                    raise
                # A line that answered the probe is still up. drop_line gives it up when no chat works on it and no
                # wake or pause runs on it, and the load is then tried on a new line; otherwise it stays, and the
                # load is tried once more on it.
                kept = isinstance(exc, codex_host.ThreadLoadTimeout) and not host.drop_line(
                    line, "no reply to the load of a chat")
                if not kept and not self.fresh_shared_line(host, task_id, line):
                    raise
                self._write_task_log(task_id, "worker", (
                    "The shared connection did not answer the load of the chat, and it stays: another chat is using "
                    "it, or a wake or a pause runs on it. Loading the chat once more on the same connection."
                    if kept else
                    "The shared connection was lost before the message was sent; loading the chat once more on a "
                    "new connection."))
                return load()
        except codex_host.HostError as exc:
            if PHONE_THREAD_HELD in str(exc):
                # The phone holds this chat's thread: a process of its own cannot load it either. run_task records the
                # sentence for the page; the raw error goes to the task log only.
                raise self._phone_holds_exc()(exc) from exc
            if isinstance(exc, codex_host.ThreadLoadTimeout) and not shared:
                raise self._launch_refused_exc()(exc, "The Codex exchange could not finish.") from exc
            if shared:
                raise self._launch_refused_exc()(exc, SHARED_NOT_READY, SHARED_DETAIL) from exc
            self._write_task_log(task_id, "worker", f"The live Codex process could not take this message ({exc}); "
                                                    "starting Codex for it.")
            return None

    def fresh_shared_line(self, host: remote_host.SharedHost, task_id: str, line: int) -> bool:
        """Wait for a new connection to the same shared host after the old line goes away."""
        if line != -1 and host.generation == line:
            return False
        time_mod = self._time()
        deadline = time_mod.monotonic() + worker_constants.SHARED_JOIN_SECONDS
        while self._state.live_codex is host:
            if host.join():
                return self._state.live_codex is host and host.generation not in (-1, line)
            self._checkpoint(task_id)
            if time_mod.monotonic() >= deadline:
                break
            time_mod.sleep(0.2)
        return False

    def release_live_chat(self, task_id: str) -> None:
        """Release an idle thread for Remote Control and recover from a failed unsubscribe."""
        with self._state.lock:
            # A helper of this chat is still addressable after the exchange detached, so an idle unload waits for it.
            # This test is apart from the admission of the next message: an ordinary follow-up may still attach.
            if self._state.live_codex.chat(task_id).working or self._helper_tracker().live(task_id):
                return
        try:
            self._state.live_codex.pause(task_id, idle_only=True)
        except codex_host.HostError:
            with self._state.lock:
                if self._state.live_codex.chat(task_id).working or self._helper_tracker().live(task_id):
                    return
            self._state.live_codex.request_restart("a chat could not unload for Remote Control")

    def let_go_of_old_rules(self, host: remote_host.SharedHost, task_id: str, thread_params: dict[str, Any]) -> None:
        """Let go of a chat whose working folder or page instructions changed, so that the wake after this loads them.

        A thread that another client still holds stays loaded and keeps the old ones. One log line says so, and each next
        message tries again until every client has let go.
        """
        with self._state.lock:
            chat = host.chat(task_id)
            if chat.working or not chat.thread_id:
                return
            thread_id = chat.thread_id
            if thread_id not in host.old_rules and all(
                    chat.thread_params.get(name) == thread_params.get(name) for name in LOADED_ONCE):
                return
        host.pause(task_id)
        time_mod = self._time()
        deadline = time_mod.monotonic() + remote_host.UNLOAD_SECONDS
        while thread_id in host.loaded_threads():
            if time_mod.monotonic() >= deadline:
                if thread_id not in host.old_rules:
                    host.log("Codex host: another client still holds a chat whose working folder or instructions changed; "
                             "it keeps the old ones until every client lets go.")
                host.old_rules.add(thread_id)
                return
            time_mod.sleep(0.1)
        host.old_rules.discard(thread_id)

    def live_thread(
        self, task_id: str, thread_params: dict[str, Any], *, host: codex_host.CodexHost | None = None,
    ) -> tuple[str, Any]:
        """Wake the chat in the live process; return its thread and the process it lives in, read after the wake.

        A crash and a restart during the wake give a new process: the session must write to that one.

        A turn carries the chat's settings itself, but review/start has no fields for them, and Codex ignores the settings
        of thread/resume for a thread that is loaded. So before a review the chat is paused, and the wake loads it again
        with the settings of now. When that cannot be shown to have happened, the review takes a process of its own.
        """
        host = self._state.live_codex if host is None else host
        review = self._turn_command(task_id) == "review"
        if isinstance(host, remote_host.SharedHost):
            self.let_go_of_old_rules(host, task_id, thread_params)
        if review:
            host.pause(task_id)
            if host.restart_due:
                raise codex_host.HostError("the chat did not unload before the review")
        thread_id = host.wake(task_id, thread_params, self._live_tool_programs())
        if review and host.chat(task_id).thread_params != {
                key: value for key, value in thread_params.items() if key != "threadId"}:
            raise codex_host.HostError("the chat was loaded with other settings before the review")
        if review and isinstance(host, remote_host.SharedHost):
            # review/start carries no policy fields: the chat's choice goes through the settings update first, and a
            # review that cannot be applied is not started.
            policy = self.turn_policy(task_id, self._task_mode_settings(task_id, self._read_options()))
            if not host.apply_settings(thread_id, policy, thread_params):
                raise codex_host.HostError("the review's mode could not be applied on the shared host")
        with self._state.lock:
            process = host.process
        if process is None:
            raise codex_host.HostError("no Codex process")
        return thread_id, process

    def end_live_turn(
        self, host: codex_host.CodexHost, task_id: str, session: Any, outcome: str, stall_seconds: float,
    ) -> None:
        """End this chat's turn on the live process, then tidy what a cancelled turn leaves.

        A timeout, a stall or a cancel interrupts the turn and waits for its end (codex_host.cancel); the process and
        the other chats go on. When the turn does not end in time, this waits on until it completes or the process is
        gone, so the chat keeps its place and its next message cannot run beside the old turn. The cancel route does not
        wait for the turn on the live process, so the copies of secret files of a cancelled exchange are removed here,
        once the turn has ended.
        """
        try:
            if outcome == "stalled":
                self._write_task_log(task_id, "worker",
                                     f"No activity from Codex for {stall_seconds} seconds; stopping the task.")
        finally:
            # Also when the log cannot be written: the turn must not outlive the exchange.
            if (outcome != "finished" or session.turn_running) and not host.cancel(task_id):
                host.wait_ended(task_id)
        session.close()
        # The page's tools belong to the thread only while the page's own turn runs: release at the turn's end, not
        # only when the exchange is cleaned up, so a phone turn that starts after the page's turn gets "No running
        # exchange". The cleanup releases again; that is the same answer.
        tool_threads.CHATS.release(task_id)
        if self._task_cancellation_requested(task_id):
            try:
                self._drop_credential_backups(self._get_run_dir(task_id))
            except OSError as exc:
                self._write_task_log(task_id, "worker", f"Could not tidy the backup folder: {exc}")


class SharedChatHost(remote_host.SharedHost):
    """Forward chat notices alongside the existing exchange and permission routing."""

    def __init__(self, *args: Any, observe: Callable[..., None], identify: Callable[..., None], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._active_thread_turns: dict[str, str] = {}
        self._observe_chat = observe
        self._identify_exchange = identify

    def _route(self, message: dict[str, Any], generation: int) -> None:
        method = message.get("method")
        params = message.get("params")
        if message.get("id") is None and isinstance(params, dict) and method in {
            "turn/started", "turn/completed", "item/started", "item/completed",
        }:
            with self.lock:
                task_id = self.chat_for_thread(params.get("threadId"))
                if task_id and generation == self.generation:
                    thread_id = params["threadId"]
                    turn_id = self._notice_turn_id(params)
                    if method == "turn/started" and turn_id:
                        self._active_thread_turns[thread_id] = turn_id
                    elif method == "turn/completed" and self._active_thread_turns.get(thread_id) == turn_id:
                        self._active_thread_turns.pop(thread_id, None)
                    try:
                        self._observe_chat(self, task_id, method, params, self.chats[task_id].session)
                    except (AttributeError, TypeError, ValueError):
                        self.log("A shared chat notice could not be read.")
        super()._route(message, generation)

    def start_page_exchange(self, session: Any) -> None:
        """Remember any turn already reported by the host before this send goes out."""
        with self.lock:
            session.preexisting_turn = self._active_thread_turns.get(session.thread_params["threadId"])
            session.start()

    def _deliver(self, session: Any, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if not message.get("method") and request_id is not None:
            result = message.get("result") or {}
            turn = result.get("turn")
            if isinstance(turn, dict) and getattr(session, "helper_chat", "") and (
                session._requests.get(request_id) == session._turn_method
            ):
                joined = bool(turn.get("id") and turn["id"] == getattr(session, "preexisting_turn", None))
                if self._identify_exchange(session.helper_chat, turn, session.turn_params.get("input"), joined):
                    with self.lock:
                        # The user's input was accepted. Leave control of the existing turn with its owner.
                        session.joined_remote_turn = True
                        session._turn_ended = True
                        session._turn_requested = False
                        session.close()
                        self._early = [entry for entry in self._early if entry[0] is not session]
                    return
        super()._deliver(session, message)
