"""Message exchange preflight, Codex launch, run_task, and background runner lifecycle.

This module never imports server or the other split message modules: MessageRun receives small reader functions
that read the worker's names at the moment of the call, so a test that replaces a name on server reaches this code
too. State, locks, and constants stay in server.py.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import notices
import policy as protected_policy
import safety_block
import tool_threads
from exchange_types import Cancelled, LaunchRefused, PhoneHolds, PreparedExchange
from exchange_wait import stall_summary
from turn_answer import answers_in_old_style, apply_status_calls, end_without_question, parse_final
from uploads import left_out_note
from worker_constants import (
    DEFAULT_OPTIONS, EMPTY_CONFIG_CHECK, PHONE_THREAD_HELD, SANDBOX_MISSING_SUMMARY, SNAPSHOT_FILE, WORKING_FILES,
)
from worker_state import WorkerState


RETRY_WARNING = "the message may have run, so check the chat's history before sending it again."
# The shipped run time limit of one exchange, used when the saved option is no number.
DEFAULT_TASK_TIMEOUT_SECONDS = DEFAULT_OPTIONS["task_timeout_seconds"]
# The two summaries of an exchange whose connection failed; routes_chats_parts.py knows a lost turn by them.
EXCHANGE_FAILED = "The Codex exchange could not finish."
EXCHANGE_UNCERTAIN = "The Codex exchange could not finish; " + RETRY_WARNING
# Stands before the reason of a failed run, in the chat's details and in the task log (whose end the chat can show).
FAILURE_PREFIX = "What happened"


def exchange_failure_summary(error: Exception) -> str:
    """Show the retry warning without publishing arbitrary transport errors."""
    return EXCHANGE_UNCERTAIN if RETRY_WARNING in str(error) else EXCHANGE_FAILED


def stalled_run_summary(stall_seconds: int) -> str:
    """Say how long Codex was silent: in minutes for a limit of whole minutes, else in seconds, never rounded."""
    if stall_seconds % 60 == 0:
        return stall_summary(stall_seconds)
    unit = "second" if stall_seconds == 1 else "seconds"
    return (f"Codex stopped responding for {stall_seconds} {unit}, so the task was stopped. "
            "The network may have dropped. Send the request again, or continue the conversation.")


def task_timeout_seconds(options: dict[str, Any]) -> int:
    """Return how long one exchange may run, in seconds.

    A saved value that is no number (a hand-edited options.json) leaves the exchange on the shipped limit, so one
    wrong option costs that setting and never fails every task. A value of no length (0, none, absent) does the same.
    """
    value = options.get("task_timeout_seconds")
    if isinstance(value, bool) or not value:
        return DEFAULT_TASK_TIMEOUT_SECONDS
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: Infinity or 1e999 in options.json
        return DEFAULT_TASK_TIMEOUT_SECONDS


class MessageRun:
    """Exchange preflight, process launch, run_task flow, and background task runners."""

    def __init__(
        self,
        *,
        state: WorkerState,
        ha_data: Callable[[], Any],
        ha_docs: Callable[[], Any],
        helper_tracker: Callable[[], Any],
        unattended_note: Callable[[], str],
        sign_in_expired_summary: Callable[[], str],
        exchange_end_cls: Callable[[], Any],
        subprocess_module: Callable[[], Any],
        threading_module: Callable[[], Any],
        task_cancellation_requested: Callable[[str], bool],
        update_task: Callable[..., bool],
        utc_now: Callable[[], str],
        note_task_sign_in: Callable[[str], None],
        start_activity: Callable[[str, str], None],
        get_run_dir: Callable[[str], Path],
        start_phase: Callable[[str, str, str], None],
        create_snapshot: Callable[[str], Any],
        finish_phase: Callable[..., None],
        write_task_log: Callable[[str, str, str], None],
        codex_backup_dir: Callable[[Path, str], Path | None],
        task_mode_settings: Callable[[str, dict[str, Any] | None], dict[str, str]],
        cached_exchange_info: Callable[..., Any],
        page_message: Callable[..., str],
        model_pin_error: Callable[[dict[str, Any], dict[str, Any]], str],
        latest_execution: Callable[[str, dict[str, Any]], dict[str, Any]],
        task_options: Callable[[str], dict[str, Any]],
        record_diagnostic: Callable[..., Any],
        prepare_chat_files_dir: Callable[[str], Path],
        permissions_note: Callable[[dict[str, str]], str],
        unattended_run: Callable[[dict[str, Any]], bool],
        rules_stamp: Callable[[str], str],
        build_page_instructions: Callable[[], str],
        check_command: Callable[[str, dict[str, Any]], None],
        build_app_server_args: Callable[[], list[str]],
        sandbox_readiness: Callable[[], dict[str, Any]],
        codex_workdir: Callable[[], str],
        without_remote_control: Callable[[dict[str, str]], dict[str, str]],
        codex_env: Callable[[], dict[str, str]],
        terminate_and_reap_process: Callable[[Any], bool],
        reader_thread: Callable[[str, str, Any], None],
        wait_for_exchange: Callable[[Any, float, float], str],
        reap_approval_process: Callable[[Any], bool],
        run_live_exchange: Callable[..., Any],
        create_approval_session: Callable[..., Any],
        read_options: Callable[[], dict[str, Any]],
        image_generation_items: Callable[[str], list[dict[str, Any]]],
        fail_task_launch: Callable[..., None],
        fail_phone_holds_chat: Callable[[str, Exception], None],
        set_activity_base: Callable[..., None],
        turn_command: Callable[[str], str | None],
        record_exchange_info_read: Callable[[str, str], None],
        drop_credential_backups: Callable[[Path], None],
        redact: Callable[[str], str],
        exchange_unattended: Callable[[str], bool],
        task_failed_on_sign_in: Callable[..., bool],
        clean_choices: Callable[[Any], list[str]],
        collect_generated_images: Callable[..., list[dict[str, Any]]],
        no_turn_checks: Callable[[], dict[str, Any]],
        record_turn_timings: Callable[[str], None],
        record_successful_sign_in: Callable[[str], None],
        public_check: Callable[[dict[str, Any]], dict[str, Any]],
        fire_ha_event: Callable[[str, dict[str, Any]], tuple[bool, str]],
        notify_task_outcome: Callable[..., None],
        refresh_usage_status_async: Callable[..., None],
        notify: Callable[..., None],
        exchange_source: Callable[[dict[str, Any]], str],
        take_task_sign_in: Callable[..., Any],
        finish_activity: Callable[[str], None],
        remove_run_artifacts: Callable[[Path, tuple[str, ...]], None],
        start_next_queued: Callable[..., None],
        start_host_after_take_back: Callable[[str], None],
        cleanup_backups: Callable[[], None],
        full_locked: Callable[..., bool],
        active_task_ids_locked: Callable[[], set[str]],
        get_task_dir: Callable[[str], Path],
        task_turns: Callable[[dict[str, Any]], list[dict[str, Any]]],
        checkpoint_fn: Callable[[str], None],
        begin_exchange_fn: Callable[[str], None],
        record_before_state_fn: Callable[[str, dict[str, Any]], None],
        make_backup_dir_fn: Callable[[str, Path, dict[str, Any]], Path | None],
        reset_final_file_fn: Callable[[Path], None],
        write_exchange_message_fn: Callable[..., str],
        check_model_pin_fn: Callable[[str, dict[str, Any]], None],
        prepare_exchange_fn: Callable[[str, str, str | None, str | None], PreparedExchange],
        start_launch_fn: Callable[[str], list[str]],
        start_codex_process_fn: Callable[[str, list[str]], Any],
        run_process_exchange_fn: Callable[..., Any],
        launch_exchange_fn: Callable[..., Any],
        run_task_fn: Callable[..., None],
        publish_safety_block_fn: Callable[[str, str], None],
        run_background_task_fn: Callable[[str, str, str | None, str | None], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._state = state
        self._ha_data = ha_data
        self._ha_docs = ha_docs
        self._helper_tracker = helper_tracker
        self._unattended_note = unattended_note
        self._sign_in_expired_summary = sign_in_expired_summary
        self._exchange_end = exchange_end_cls
        self._subprocess = subprocess_module
        self._threading = threading_module
        self._task_cancellation_requested = task_cancellation_requested
        self._update_task = update_task
        self._utc_now = utc_now
        self._note_task_sign_in = note_task_sign_in
        self._start_activity = start_activity
        self._get_run_dir = get_run_dir
        self._start_phase = start_phase
        self._create_snapshot = create_snapshot
        self._finish_phase = finish_phase
        self._write_task_log = write_task_log
        self._codex_backup_dir = codex_backup_dir
        self._task_mode_settings = task_mode_settings
        self._cached_exchange_info = cached_exchange_info
        self._page_message = page_message
        self._model_pin_error = model_pin_error
        self._latest_execution = latest_execution
        self._task_options = task_options
        self._record_diagnostic = record_diagnostic
        self._prepare_chat_files_dir = prepare_chat_files_dir
        self._permissions_note = permissions_note
        self._unattended_run = unattended_run
        self._rules_stamp = rules_stamp
        self._build_page_instructions = build_page_instructions
        self._check_command = check_command
        self._build_app_server_args = build_app_server_args
        self._sandbox_readiness = sandbox_readiness
        self._codex_workdir = codex_workdir
        self._without_remote_control = without_remote_control
        self._codex_env = codex_env
        self._terminate_and_reap_process = terminate_and_reap_process
        self._reader_thread = reader_thread
        self._wait_for_exchange = wait_for_exchange
        self._reap_approval_process = reap_approval_process
        self._run_live_exchange = run_live_exchange
        self._create_approval_session = create_approval_session
        self._read_options = read_options
        self._image_generation_items = image_generation_items
        self._fail_task_launch = fail_task_launch
        self._fail_phone_holds_chat = fail_phone_holds_chat
        self._set_activity_base = set_activity_base
        self._turn_command = turn_command
        self._record_exchange_info_read = record_exchange_info_read
        self._drop_credential_backups = drop_credential_backups
        self._redact = redact
        self._exchange_unattended = exchange_unattended
        self._task_failed_on_sign_in = task_failed_on_sign_in
        self._clean_choices = clean_choices
        self._collect_generated_images = collect_generated_images
        self._no_turn_checks = no_turn_checks
        self._record_turn_timings = record_turn_timings
        self._record_successful_sign_in = record_successful_sign_in
        self._public_check = public_check
        self._fire_ha_event = fire_ha_event
        self._notify_task_outcome = notify_task_outcome
        self._refresh_usage_status_async = refresh_usage_status_async
        self._notify = notify
        self._exchange_source = exchange_source
        self._take_task_sign_in = take_task_sign_in
        self._finish_activity = finish_activity
        self._remove_run_artifacts = remove_run_artifacts
        self._start_next_queued = start_next_queued
        self._start_host_after_take_back = start_host_after_take_back
        self._cleanup_backups = cleanup_backups
        self._full_locked = full_locked
        self._active_task_ids_locked = active_task_ids_locked
        self._get_task_dir = get_task_dir
        self._task_turns = task_turns
        self._checkpoint = checkpoint_fn
        self._begin_exchange = begin_exchange_fn
        self._record_before_state = record_before_state_fn
        self._make_backup_dir = make_backup_dir_fn
        self._reset_final_file = reset_final_file_fn
        self._write_exchange_message = write_exchange_message_fn
        self._check_model_pin = check_model_pin_fn
        self._prepare_exchange = prepare_exchange_fn
        self._start_launch = start_launch_fn
        self._start_codex_process = start_codex_process_fn
        self._run_process_exchange = run_process_exchange_fn
        self._launch_exchange = launch_exchange_fn
        self._run_task = run_task_fn
        self._publish_safety_block = publish_safety_block_fn
        self._call_run_background_task = run_background_task_fn

    def checkpoint(self, task_id: str) -> None:
        """Raise Cancelled when the owner has stopped this exchange."""
        if self._task_cancellation_requested(task_id):
            raise Cancelled()

    def begin_exchange(self, task_id: str) -> None:
        """Mark the task running and prepare its tool state and activity record."""
        # The check fields are emptied, so this message never shows the checks of the one before.
        self._update_task(task_id, status="running", started_at=self._utc_now(), error="", verification=[],
                          verification_attachments=[])
        self._note_task_sign_in(task_id)
        self._ha_data().begin(task_id)
        with self._state.lock:
            current_turn_id = str(self._state.tasks.get(task_id, {}).get("current_turn_id") or "")
        self._start_activity(task_id, current_turn_id)

    def record_before_state(self, task_id: str, options: dict[str, Any]) -> None:
        """Save a full snapshot when the owner asked for one and this exchange has none; else read nothing."""
        if not options.get("full_snapshot") or (self._get_run_dir(task_id) / SNAPSHOT_FILE).exists():
            return
        try:
            self._start_phase(task_id, "snapshot", "Saving a full snapshot of your configuration")
            self._update_task(task_id, snapshot=self._create_snapshot(task_id))
            self._finish_phase(task_id, "snapshot")
        except Exception as exc:
            # Otherwise the step would be closed as done when the exchange ends well.
            self._finish_phase(task_id, "snapshot", failed=True)
            self._write_task_log(task_id, "worker", f"Could not save the configuration before the run: {exc}")
            self._update_task(task_id, snapshot_error=str(exc))

    def make_backup_dir(self, task_id: str, task_dir: Path, options: dict[str, Any]) -> Path | None:
        """Create the folder Codex copies files into before it edits them; None when there is none."""
        backup_dir = self._codex_backup_dir(task_dir, self._task_mode_settings(task_id, options)["sandbox"])
        if backup_dir is None:
            return None
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._write_task_log(task_id, "worker", f"Could not create the backup folder: {exc}")
            return None
        return backup_dir

    def reset_final_file(self, final_file: Path) -> None:
        """Remove the final answer of an earlier exchange, so this exchange cannot report it as its own."""
        try:
            final_file.unlink(missing_ok=True)
        except OSError as exc:
            raise LaunchRefused(exc, "Could not prepare the Codex task output.",
                                "Could not reset the Codex final response") from exc

    def write_exchange_message(self, task_id: str, prepared: PreparedExchange, prompt: str, reply: str | None,
                               session_id: str | None, backup_dir: Path | None) -> str:
        """Write the message Codex reads, and set the exchange_info that its tools return."""
        # A new thread gets the page rules as its developer instructions and learns its sandbox when it starts. A resumed
        # thread is told in the message when its rules or its permissions differ from the ones it was last told (run_task
        # records both once the turn starts); with no record (a thread from the ChatGPT app, or from an earlier version of
        # this app) it is told once. For the rules that is a pointer in the message, and exchange_info carries them.
        permissions = prepared.permissions
        with self._state.lock:
            task = self._state.tasks.get(task_id, {})
            told_rules = task.get("told_rules")
            told_permissions = task.get("told_permissions")
            told_exchange_info = task.get("told_exchange_info")
        point_to_rules = bool(session_id) and told_rules != prepared.rules
        changed_permissions = permissions if session_id and told_permissions != permissions else ""
        details = self._cached_exchange_info(task_id, backup_dir, include_rules=point_to_rules,
                                             permissions=permissions)
        self._ha_data().set_exchange_info(task_id, details.info)
        # The record is the revision Codex last read (record_exchange_info_read), kept in task.json across restarts. A
        # thread with no record has read no details: the rules already make it call exchange_info before it acts, and a
        # thread of an earlier build differs in told_rules, so it gets the rules pointer, which asks for the same call.
        session_changed = bool(session_id) and told_exchange_info is not None and told_exchange_info != details.revision
        if not session_id:
            # This thread answers in plain text: answers_in_old_style reads the mark, and so does 0.5 after a rollback.
            # Which rules the thread was told is in told_rules.
            self._update_task(task_id, page_instructions=True)
        try:
            prepared.prompt_file.write_text(
                self._page_message(prompt, reply=reply, point_to_rules=point_to_rules,
                                   changed_permissions=changed_permissions,
                                   changed_exchange_info=session_changed),
                encoding="utf-8",
            )
        except OSError as exc:
            raise LaunchRefused(exc, "Could not prepare the Codex task input.",
                                "Could not write the Codex task prompt") from exc
        return details.revision

    def check_model_pin(self, task_id: str, options: dict[str, Any]) -> None:
        """Stop before Codex starts: a run on another model is an error, never a quiet fallback."""
        pin_error = self._model_pin_error(self._latest_execution(task_id, options), options)
        if pin_error:
            raise LaunchRefused(ValueError(pin_error),
                                "Stopped: this run asked for a model the assistant is not set up to use.", "Model pin")

    def prepare_exchange(self, task_id: str, prompt: str, session_id: str | None, reply: str | None) -> PreparedExchange:
        """The preflight: mark the task running, save the snapshot, write Codex's message.

        The cancel checks keep their places between the steps: a cancel stops the exchange where it did before.
        """
        self._checkpoint(task_id)
        task_dir = self._get_run_dir(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        final_file = task_dir / ("final-resume.json" if reply else "final.json")
        prompt_file = task_dir / ("prompt-resume.txt" if reply else "prompt.txt")
        self._begin_exchange(task_id)
        self._checkpoint(task_id)
        options = self._task_options(task_id)
        self._record_diagnostic("model", task_id, self._latest_execution(task_id, options).get("model", "default"))
        self._record_before_state(task_id, options)
        self._checkpoint(task_id)
        backup_dir = self._make_backup_dir(task_id, task_dir, options)
        self._prepare_chat_files_dir(task_id)
        self._reset_final_file(final_file)
        self._ha_docs().prepare()
        permissions = self._permissions_note(self._task_mode_settings(task_id, options))
        with self._state.lock:
            if self._unattended_run(self._state.tasks.get(task_id, {})):
                permissions += self._unattended_note()
        rules = self._rules_stamp(self._build_page_instructions())
        prepared = PreparedExchange(task_dir, final_file, prompt_file, options, permissions, rules)
        revision = self._write_exchange_message(task_id, prepared, prompt, reply, session_id, backup_dir)
        self._checkpoint(task_id)
        self._check_model_pin(task_id, options)
        self._check_command(task_id, options)
        return prepared._replace(exchange_info_revision=revision)

    def start_launch(self, task_id: str) -> list[str]:
        """Open the launch step and check the sandbox; return the command that starts Codex's app server."""
        # Every exchange runs on the app server, which carries live permission requests.
        args = self._build_app_server_args()
        self._start_phase(task_id, "launch", "Starting Codex")
        readiness = self._sandbox_readiness()
        self._checkpoint(task_id)
        if readiness["required"] and not readiness["ready"]:
            raise LaunchRefused(RuntimeError(str(readiness["message"])), SANDBOX_MISSING_SUMMARY,
                                "Codex sandbox preflight failed")
        return args

    def start_codex_process(self, task_id: str, args: list[str]) -> Any:
        """Start a Codex process for this exchange and register it, so a cancel can stop it."""
        self._write_task_log(task_id, "worker", "Starting Codex: " + " ".join(args))
        sp = self._subprocess()
        codex_env = self._codex_env
        without_remote_control = self._without_remote_control
        try:
            proc = sp.Popen(
                args,
                cwd=self._codex_workdir(),
                env=without_remote_control(codex_env()),
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise LaunchRefused(exc) from exc
        with self._state.lock:
            cancel_after_launch = bool(self._state.tasks.get(task_id, {}).get("cancellation_requested"))
            if not cancel_after_launch:
                self._state.running_processes[task_id] = proc
        if cancel_after_launch:
            # The cancel route did not see this process: stop it here. A process that will not exit stays registered.
            if not self._terminate_and_reap_process(proc):
                with self._state.lock:
                    self._state.running_processes[task_id] = proc
            raise Cancelled()
        return proc

    def run_process_exchange(self, task_id: str, proc: Any, session: Any, timeout: float,
                             stall_seconds: float) -> Any:
        """Run the exchange on its own Codex process, then close the session and reap the process."""
        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None
        with self._state.lock:
            self._state.approval_sessions[task_id] = session
        threading_mod = self._threading()
        sp = self._subprocess()
        stdout_thread = threading_mod.Thread(target=session.read, args=(proc.stdout,), daemon=True)
        stderr_thread = threading_mod.Thread(target=self._reader_thread, args=(task_id, "stderr", proc.stderr),
                                             daemon=True)
        stdout_thread.start()
        stderr_thread.start()
        timed_out = False
        stalled = False
        lifecycle_error: Exception | None = None
        returncode = -1
        process_exit_confirmed = False
        try:
            try:
                session.start()
            except (OSError, ValueError) as exc:
                lifecycle_error = exc
                process_exit_confirmed = self._terminate_and_reap_process(proc)
            if lifecycle_error is None:
                try:
                    outcome = self._wait_for_exchange(session, timeout, stall_seconds)
                    timed_out = outcome == "timeout"
                    stalled = outcome == "stalled"
                    if stalled:
                        self._write_task_log(task_id, "worker",
                                             f"No activity from Codex for {stall_seconds} seconds; stopping the task.")
                    session.close()
                    returncode = session.returncode
                    if session.error:
                        lifecycle_error = RuntimeError(session.error)
                    # The app-server is long-lived; one worker process owns one
                    # exchange, and must be reaped before the queue advances.
                    process_exit_confirmed = self._reap_approval_process(proc)
                except sp.TimeoutExpired:
                    timed_out = True
                    process_exit_confirmed = self._terminate_and_reap_process(proc)
                    returncode = proc.returncode if proc.returncode is not None else -1
                except OSError as exc:
                    lifecycle_error = exc
                    process_exit_confirmed = self._terminate_and_reap_process(proc)
        finally:
            session.close()
            with self._state.lock:
                sessions = self._state.approval_sessions
                if sessions.get(task_id) is session:
                    sessions.pop(task_id, None)
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)
            if process_exit_confirmed:
                with self._state.lock:
                    procs = self._state.running_processes
                    if procs.get(task_id) is proc:
                        procs.pop(task_id, None)
                # This exchange's process is gone, so a helper of it cannot run any more: settle rows and clear handles.
                self._helper_tracker().teardown(task_id, connection=session)
            for thread, stream in ((stdout_thread, proc.stdout), (stderr_thread, proc.stderr)):
                if not thread.is_alive():
                    close = getattr(stream, "close", None)
                    if callable(close):
                        try:
                            close()
                        except (OSError, ValueError):
                            pass
        return self._exchange_end()(session, returncode, timed_out, stalled, lifecycle_error)

    def launch_exchange(self, task_id: str, args: list[str], prepared: PreparedExchange, session_id: str | None,
                        session_holder: dict[str, str], status_calls: list[dict[str, Any]], timeout: float,
                        stall_seconds: float) -> Any:
        """The launch: run the exchange on the live Codex process when it takes it, else on a process of its own.

        This is the one seam between the two start paths; the steps after it read only the ExchangeEnd.
        """
        message = prepared.prompt_file.read_text(encoding="utf-8")
        ended = self._run_live_exchange(task_id, message, prepared.final_file, session_id, session_holder,
                                        prepared.options, status_calls, timeout, stall_seconds)
        if ended is not None:
            return ended
        proc = self._start_codex_process(task_id, args)
        session = self._create_approval_session(task_id, proc, message, prepared.final_file, session_id,
                                                session_holder, prepared.options, status_calls)
        return self._run_process_exchange(task_id, proc, session, timeout, stall_seconds)

    def run_task(self, task_id: str, prompt: str, session_id: str | None = None, reply: str | None = None) -> None:
        """Run one exchange: the preflight, the launch of Codex, then the check and report of what it changed."""
        # Read before the preflight, which marks a new thread, and before the thread's id is saved.
        with self._state.lock:
            old_style = answers_in_old_style(self._state.tasks.get(task_id, {}))
        try:
            prepared = self._prepare_exchange(task_id, prompt, session_id, reply)
            args = self._start_launch(task_id)
            options_now = self._read_options()
            timeout = task_timeout_seconds(options_now)
            stall_seconds = max(0, int(options_now.get("task_stall_seconds", 600) or 0))
            session_holder: dict[str, str] = {}
            # The turn's ask_owner and report_failure calls, read from the app server's events.
            status_calls: list[dict[str, Any]] = []
            # Images recorded before this run belong to earlier exchanges of the session.
            known_image_ids = {item["id"] for item in self._image_generation_items(session_id or "")}
            ended = self._launch_exchange(task_id, args, prepared, session_id, session_holder, status_calls, timeout,
                                          stall_seconds)
        except Cancelled:
            return
        except LaunchRefused as refused:
            self._fail_task_launch(task_id, refused.cause, session_id=session_id, summary=refused.summary,
                                   detail_prefix=refused.detail_prefix)
            return
        except PhoneHolds as held:
            # The phone holds this chat's thread. The page keeps the message and offers Take back.
            self._fail_phone_holds_chat(task_id, held.cause)
            return
        approval_session, returncode, timed_out, stalled, lifecycle_error = ended
        if getattr(approval_session, "joined_remote_turn", False) is True:
            self._update_task(task_id, status="completed", completed_at=self._utc_now())
            return
        self._set_activity_base(task_id, "answer_processing")
        task_dir, final_file = prepared.task_dir, prepared.final_file
        permissions = prepared.permissions
        # Record what Codex was told only once its turn started: after a failed start or a cancel before the turn,
        # Codex never read the message, so the next message must carry the rules pointer and the permissions line again.
        # A repeated line does no harm; a lost one leaves Codex on the old rules or naming the old mode. (update_task
        # changes nothing after a cancel.) A command sends Codex no message, so it tells nothing either.
        if approval_session.turn_id:
            with self._state.lock:
                task = self._state.tasks.get(task_id) or {}
                turns = self._task_turns(task)
                current = next((turn for turn in turns if turn["turn_id"] == task.get("current_turn_id")), None)
                if current is not None:
                    identity = {"codex_turn_id": approval_session.turn_id}
                    input_id = getattr(approval_session, "confirmed_input_id", None)
                    if isinstance(input_id, str):
                        identity["codex_input_id"] = input_id
                    if any(current.get(key) != value for key, value in identity.items()):
                        current.update(identity)
                        self._update_task(task_id, turns=turns)
        if approval_session.turn_id and not self._turn_command(task_id):
            self._update_task(task_id, told_permissions=permissions, told_rules=prepared.rules)
        self._record_exchange_info_read(task_id, prepared.exchange_info_revision)
        if self._task_cancellation_requested(task_id):
            return
        if lifecycle_error is not None and not approval_session.turn_id:
            if PHONE_THREAD_HELD in str(lifecycle_error):
                # A process of its own met the phone's hold, for example with warm_start off.
                self._fail_phone_holds_chat(task_id, lifecycle_error)
                return
            self._fail_task_launch(
                task_id,
                lifecycle_error,
                session_id=session_holder.get("session_id") or session_id,
                summary=exchange_failure_summary(lifecycle_error),
                detail_prefix=FAILURE_PREFIX,
            )
            return

        safety_blocked = bool(approval_session.safety_blocked)
        if lifecycle_error is not None:
            # A started turn may already have changed files. Keep the normal review
            # and backup path even when its transport fails.
            returncode = 1
            if not safety_blocked:
                self._write_task_log(task_id, "worker", f"{FAILURE_PREFIX}: {lifecycle_error}")
        final, codex_failure = apply_status_calls(
            parse_final(final_file, returncode, old_style=old_style), status_calls)
        self._start_phase(task_id, "review", "Checking the changes")
        # The task API and the result event keep the field. The app does not look for what a turn changed.
        changes: dict[str, list[str]] = {"added": [], "changed": [], "deleted": []}
        if self._task_cancellation_requested(task_id):
            return
        # The add-on does not judge the turn: it parses no changed file, runs no configuration check, saves no
        # dashboard and takes no screenshot after it. Codex checks and saves its own work with its tools, as the
        # app's instructions say. Only credential copies in the backup folder are removed, whoever wrote them.
        try:
            self._drop_credential_backups(task_dir)
        except Exception as exc:
            self._write_task_log(task_id, "worker", f"Could not tidy the backup folder: {exc}")
        self._finish_phase(task_id, "review")

        # Why the task failed: the reason Codex gave with report_failure, replaced by the worker's own
        # reason when the worker turns the answer into a failure. A timeout has its own summary.
        reason = codex_failure
        if safety_blocked:
            reason = safety_block.MESSAGE
            final = {"status": "failed", "summary": safety_block.SUMMARY,
                     "details": safety_block.NEXT_STEP, "question": "", "choices": []}
        elif timed_out:
            self._record_diagnostic("event", task_id, {"kind": "error", "type": "TimeoutError"})
            self._record_diagnostic("finish", task_id, "timed_out")
            final = {
                "status": "failed",
                "summary": f"Codex timed out after {timeout} seconds.",
                "details": final.get("summary", ""),
            }
        elif stalled:
            final = {
                "status": "failed",
                "summary": stalled_run_summary(stall_seconds),
                "details": final.get("summary", ""),
            }
        elif lifecycle_error is not None:
            reason = self._redact(str(lifecycle_error))
            final["status"] = "failed"
            final["summary"] = exchange_failure_summary(lifecycle_error)
            final["question"] = ""
            final["details"] = "\n\n".join(part for part in (str(final.get("details") or "").strip(), reason) if part)
        elif returncode != 0 and final.get("status") in {"completed", "needs_input"}:
            # A backstop, kept on purpose. The app server path does not reach it today: the session's
            # returncode stays non-zero only when it also sets an error (approvals.py, turn/completed and
            # fail), and the lifecycle_error branch above takes that case. It stops a non-zero exit from
            # ever reading as a finished answer if that changes.
            final["status"] = "failed"
            final["question"] = ""
            reason = f"Codex exited with {returncode}."
            final["details"] = f"{reason} {final.get('details', '')}".strip()

        # What the notice tells: a scheduled run ends as completed, and its notice still names the question.
        asked = final
        if final.get("status") == "needs_input" and self._exchange_unattended(task_id):
            final = end_without_question(final)  # A run that waits would hold back the schedule's next run.
        if final.get("status") == "failed" and self._task_failed_on_sign_in(
                task_id, reason, final.get("summary"), final.get("details"), lifecycle_error):
            final["summary"] = self._sign_in_expired_summary()
        status = str(final.get("status") or "failed")

        task_status = "waiting_for_input" if status == "needs_input" else status
        # The store stamps the question's turn. The waiting chat and its result event keep an empty completed_at.
        completed_at = self._utc_now() if status != "needs_input" else ""
        choices = self._clean_choices(final.get("choices")) if status == "needs_input" else []
        # The task's error names why it failed, and is empty for every other outcome.
        error = ""
        if status == "failed":
            error = self._redact(reason or str(final.get("summary") or final.get("details") or "Codex reported a failure."))
        tasks_map = self._state.tasks
        session_id = (
            session_holder.get("session_id")
            or session_id
            or tasks_map.get(task_id, {}).get("session_id", "")
        )
        omitted: list[str] = []
        try:
            attachments = self._collect_generated_images(
                task_id, session_id, known_image_ids,
                (approval_session.image_count, approval_session.images_before_answer), omitted)
        except Exception as exc:
            attachments = []
            self._write_task_log(task_id, "worker", f"Could not collect generated images: {exc}")
        if omitted:
            # Added after the error is set: a picture left out is a note in the reply, never why a task failed.
            final["details"] = "\n\n".join(
                part for part in (str(final.get("details") or "").strip(), left_out_note(omitted)) if part)
        no_checks = self._no_turn_checks()
        # A scheduled run that stopped early or ended with a question saves the chat as completed, so no wait ends
        # to dismiss its notice. The chat carries the notice until the owner handles the run (routes_chats_parts.py).
        # A safety block sends its own notice instead, so it never owes this one.
        notice_owed = (not safety_blocked
                       and notices.stopped_early_notice_owed(
                           tasks_map.get(task_id, {}), str(asked.get("status") or "failed")))
        if self._update_task(
            task_id,
            status=task_status,
            completed_at=completed_at,
            returncode=returncode,
            session_id=session_id,
            summary=final.get("summary", ""),
            question=final.get("question", ""),
            choices=choices,
            details=final.get("details", ""),
            error=error,
            changes=changes,
            **no_checks,
            attachments=attachments,
            **({"wait_notice_owed": True} if notice_owed else {}),
        ) is False:
            return
        self._record_turn_timings(task_id)

        if task_status == "completed" and returncode == 0:
            self._record_successful_sign_in(task_id)
        task_record = tasks_map.get(task_id, {})
        turn_id = str(task_record.get("current_turn_id") or "")
        if safety_blocked:
            self._publish_safety_block(task_id, turn_id)
        event_data = {
            "task_id": task_id,
            "turn_id": turn_id,
            "status": task_status,
            "codex_status": status,
            "summary": final.get("summary", ""),
            "question": final.get("question", ""),
            "choices": choices,
            "details": final.get("details", ""), "returncode": returncode,
            "session_id": session_id,
            "completed_at": completed_at,
            "changes": changes,
            **no_checks,
            "attachments": attachments,
            # Home Assistant events and its recorder get request labels, not exact blocked requests.
            "verification": [self._public_check(check) for check in copy.deepcopy(task_record.get("verification") or [])],
            "verification_attachments": copy.deepcopy(task_record.get("verification_attachments") or []),
            "response": {
                "status": status,
                "summary": final.get("summary", ""),
                "question": final.get("question", ""),
                "choices": choices,
                "details": final.get("details", ""),
            },
        }
        ok, detail = self._fire_ha_event("codex_cli_task_result", event_data)
        if not ok:
            print(f"Codex task result event failed: {detail}", flush=True)

        # A safety block already sent its own notice; one cause gets one notice.
        if not safety_blocked:
            self._notify_task_outcome(task_id, str(asked.get('status') or 'failed'), str(final.get('summary') or ''),
                                      turn_id, str(asked.get('question') or ''), choices)
        self._refresh_usage_status_async(force=True)

    def publish_safety_block(self, task_id: str, turn_id: str) -> None:
        """Name the task by id, without copying its prompt or provider error into HA.

        This is the only notice for a blocked task: run_task skips the generic
        "Codex task failed" one. It goes through notify, so it reaches the
        configured notify service like any other failure.
        """
        self._write_task_log(task_id, "worker", safety_block.MESSAGE + " No automatic retry.")
        ok, _ = self._fire_ha_event("codex_cli_safety_blocked", {"task_id": task_id, "turn_id": turn_id})
        if not ok:
            print("Could not send the safety-block event to Home Assistant.", flush=True)
        self._notify(
            "Codex task blocked by the safety filter",
            f"Task {task_id}: {safety_block.MESSAGE}",
            notification_id=f"codex_safety_block_{task_id}",
        )

    def _run_background_task(
        self,
        task_id: str,
        prompt: str,
        session_id: str | None,
        reply: str | None,
    ) -> None:
        """Run an exchange in its thread and always release the worker and clean up afterwards."""
        with self._state.lock:
            diagnostic_task = self._state.tasks.get(task_id, {})
            source = "scheduled_run" if self._exchange_source(diagnostic_task) == "schedule" else "addon_page"
            model = (diagnostic_task.get("chat_settings") or {}).get("model", "default")
        try:
            self._record_diagnostic("begin", task_id, source, model)
            self._run_task(task_id, prompt, session_id, reply)
        except Exception as exc:
            self._record_diagnostic("event", task_id, {"kind": "error", "type": type(exc).__name__})
            self._fail_task_launch(task_id, exc, session_id=session_id, summary="The Codex task could not finish.")
        finally:
            self._ha_data().end(task_id)
            self._take_task_sign_in(task_id)
            try:
                with self._state.lock:
                    approval_session = self._state.approval_sessions.pop(task_id, None)
                    if approval_session:
                        approval_session.close()
                    proc = self._state.running_processes.get(task_id)
                if proc is not None:
                    process_exit_confirmed = self._terminate_and_reap_process(proc)
                    if process_exit_confirmed:
                        with self._state.lock:
                            procs = self._state.running_processes
                            if procs.get(task_id) is proc:
                                procs.pop(task_id, None)
                        # The process of a cancelled exchange is reaped here: no helper of it can run any more.
                        self._helper_tracker().teardown(task_id, connection=approval_session)
            finally:
                # After the session is closed and its process reaped, so no late event binds a thread again.
                tool_threads.CHATS.release(task_id)
            with self._state.lock:
                result = self._state.tasks.get(task_id, {}).get("status")
            self._record_diagnostic("finish", task_id, {"completed": "done", "waiting_for_input": "done",
                                                         "cancelled": "stopped", "failed": "failed"}.get(result, "unknown"))
            self._finish_activity(task_id)
            self._remove_run_artifacts(self._get_run_dir(task_id), WORKING_FILES)
            self._start_next_queued(release=task_id)
            self._start_host_after_take_back(task_id)
            try:
                self._cleanup_backups()
            except Exception as exc:
                print(f"Backup cleanup failed: {self._redact(str(exc))}", flush=True)

    def start_background_task(
        self,
        task_id: str,
        prompt: str,
        session_id: str | None = None,
        reply: str | None = None,
    ) -> Any:
        """Take a place for a task and start the thread that runs its exchange.

        The caller has checked with full_locked that the chat itself does not work, and may hold its place already.
        Raises RuntimeError when the other chats fill every place.
        """
        with self._state.lock:
            if self._full_locked(task_id, reserved=True):
                others = ", ".join(sorted(self._active_task_ids_locked() - {task_id}))
                raise RuntimeError(f"another task is already running: {others}")
            self._state.active_task_runners.add(task_id)
        thread = self._threading().Thread(
            target=self._call_run_background_task,
            args=(task_id, prompt, session_id, reply),
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            with self._state.lock:
                self._state.active_task_runners.discard(task_id)
            raise
        return thread

    def open_task(self, task_id: str, title: str, prompt: str, settings: dict[str, Any], turn: dict[str, Any]) -> None:
        """Record a new chat whose first exchange is about to run.

        A chat that a Read only schedule opens is saved as Read only, so the page shows it and the person's next message
        keeps it until the person picks another mode. A wider mode of the schedule is not carried over to the chat.
        """
        first_mode = 'read-only' if turn.get('background_mode') == 'read-only' else protected_policy.DEFAULT_MODE
        self._update_task(
            task_id,
            status="queued",
            cancellation_requested=False,
            cancellation_event_emitted=False,
            title=title,
            prompt=prompt,
            chat_settings=settings,
            permission_mode=turn.get('permission_mode', first_mode),
            turns=[turn],
            current_turn_id=turn["turn_id"],
            created_at=self._utc_now(),
            summary="",
            question="",
            choices=[],
            details="",
            attachments=[],
        )
        (self._get_task_dir(task_id) / "user-prompt.txt").write_text(prompt, encoding="utf-8")

    def open_turn(self, task_id: str, task: dict[str, Any], turn: dict[str, Any], settings: dict[str, Any]) -> None:
        """Add the next exchange to a saved chat and clear the previous task-level result."""
        turns = self._task_turns(task)
        turns.append(turn)
        incomplete = task.get("history_incomplete", "turns" not in task)
        reply_history = list(task.get("reply_history") or [])
        reply_history.append({"at": turn["created_at"], "reply": turn["message"]})
        self._update_task(
            task_id, status="queued", cancellation_requested=False,
            chat_settings=settings,
            permission_mode=turn.get('permission_mode', task.get('permission_mode', 'default')),
            cancellation_event_emitted=False, turns=turns,
            current_turn_id=turn["turn_id"], history_incomplete=incomplete,
            reply_history=reply_history, summary="", question="", choices=[], details="",
            error="", started_at="", completed_at="", returncode=None, phone_holds_chat=False,
            changes={}, validation_errors=[], lovelace_results=[], attachments=[],
            config_check=dict(EMPTY_CONFIG_CHECK), recovery_files=[], backups=[],
            verification=[], verification_attachments=[], approvals=[],
        )
