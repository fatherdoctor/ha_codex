"""Shared Remote Control host handoff helpers for live Codex exchanges.

This module never imports server or the other split message modules: MessageSessionParts receives small reader
functions that read the worker's names at the moment of the call, so a test that replaces a name on server reaches
this code too. State, locks, and constants stay in server.py.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import codex_host
import full_access
import remote_host


class MessageSessionParts:
    """SharedHost handoff, restart detection, and stop/retry coordination."""

    def __init__(
        self,
        *,
        lock: Callable[[], Any],
        running_processes: Callable[[], dict[str, Any]],
        active_task_runners: Callable[[], set[str]],
        live_codex: Callable[[], Any],
        set_live_codex: Callable[[Any], None],
        shared_handoff: Callable[[], str],
        set_shared_handoff: Callable[[str], None],
        shared_handoff_error: Callable[[], str],
        set_shared_handoff_error: Callable[[str], None],
        host_inputs: Callable[[], dict[str, str]],
        set_host_inputs: Callable[[dict[str, str]], None],
        remote_control_supervisor: Callable[[], Any],
        codex_home: Callable[[], Path],
        codex_config_path: Callable[[], Path],
        shared_handoff_seconds: Callable[[], float],
        shared_retry_seconds: Callable[[], float],
        os_module: Callable[[], Any],
        threading_module: Callable[[], Any],
        time_module: Callable[[], Any],
        rule_file_text: Callable[[Path], str | None],
        remote_host_env: Callable[[], dict[str, str]],
        runtime_config_text: Callable[[], str],
        await_host_restart: Callable[[], None],
        remote_control_allowed: Callable[[], bool],
        live_host_wiring: Callable[..., dict[str, Any]],
        make_live_codex: Callable[..., Any],
        start_next_queued: Callable[..., None],
        host_input_rows_fn: Callable[[], dict[str, Any]],
        write_host_inputs_fn: Callable[[], None],
        begin_shared_handoff_fn: Callable[..., None],
        joined_host_fn: Callable[[], Any],
        shared_handoff_fn: Callable[[], None],
        host_state_fn: Callable[[], str],
        fail_shared_handoff_fn: Callable[[str], None],
        schedule_shared_retry_fn: Callable[[], None],
        retry_shared_handoff_fn: Callable[[], None],
        close_shared_line_fn: Callable[[], None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._lock = lock
        self._running_processes = running_processes
        self._active_task_runners = active_task_runners
        self._live_codex = live_codex
        self._set_live_codex = set_live_codex
        self._handoff_state = shared_handoff
        self._set_shared_handoff = set_shared_handoff
        self._shared_handoff_error = shared_handoff_error
        self._set_shared_handoff_error = set_shared_handoff_error
        self._host_inputs = host_inputs
        self._set_host_inputs = set_host_inputs
        self._remote_control_supervisor = remote_control_supervisor
        self._codex_home = codex_home
        self._codex_config_path = codex_config_path
        self._shared_handoff_seconds = shared_handoff_seconds
        self._shared_retry_seconds = shared_retry_seconds
        self._os = os_module
        self._threading = threading_module
        self._time = time_module
        self._rule_file_text = rule_file_text
        self._remote_host_env = remote_host_env
        self._runtime_config_text = runtime_config_text
        self._await_host_restart = await_host_restart
        self._remote_control_allowed = remote_control_allowed
        self._live_host_wiring = live_host_wiring
        self._make_live_codex = make_live_codex
        self._start_next_queued = start_next_queued
        self._host_input_rows = host_input_rows_fn
        self._write_host_inputs = write_host_inputs_fn
        self._begin_shared_handoff = begin_shared_handoff_fn
        self._call_joined_host = joined_host_fn
        self._call_shared_handoff = shared_handoff_fn
        self._host_state = host_state_fn
        self._fail_shared_handoff = fail_shared_handoff_fn
        self._schedule_shared_retry = schedule_shared_retry_fn
        self._retry_shared_handoff = retry_shared_handoff_fn
        self._close_shared_line = close_shared_line_fn

    def sign_in_identity(self) -> Any:
        """Return whose sign-in auth.json holds, or None when there is none.

        Codex writes the file again whenever it renews the sign-in, so the file's time would restart the host for nothing.
        """
        try:
            saved = json.loads((self._codex_home() / "auth.json").read_text(encoding="utf-8"))
            renewed = saved.pop("tokens", None) or {}
            saved.pop("last_refresh", None)
            return [saved, renewed.get("account_id")]
        except (OSError, ValueError, AttributeError):
            return None

    def host_input_rows(self) -> dict[str, Any]:
        """Return what reaches the Remote Control host at its start only; a change in a row makes its restart due.

        The rendered config holds the tool programs' arguments and the writable folders of the working folder. What the
        page sends itself (its launch options, its instructions, the folder of a chat) is no row: it takes effect with
        the next turn or load.
        """
        environ = self._os().environ
        return {
            "environment": self._remote_host_env(),
            "versions": [environ.get("ADDON_VERSION", ""), environ.get("CODEX_VERSION", "")],
            "identity": self.sign_in_identity(),
            "requirements": self._rule_file_text(full_access.REQUIREMENTS_PATH),
            "config": self._runtime_config_text(),
        }

    def write_host_inputs(self) -> None:
        """Before the host starts: write a changed config.toml, and remember what this start gives the host."""
        rows = self._host_input_rows()
        config_path = self._codex_config_path()
        try:
            if self._rule_file_text(config_path) != rows["config"]:
                config_path.write_text(rows["config"], encoding="utf-8")
        except OSError as exc:
            print(f"Could not write Codex's config before the Remote Control host starts: {exc}", flush=True)
        self._set_host_inputs(codex_host.fingerprint(rows))

    def check_host_restart(self) -> None:
        """Make a restart of the shared host due when what reaches it at its start has changed.

        Called before a message takes a place, so it waits in the queue. It asks the host nothing, so the caller may hold
        the lock; a thread of its own waits for the work and restarts the host.
        """
        host = self._live_codex()
        if self._handoff_state() or not isinstance(host, remote_host.SharedHost):
            return
        changed = []
        inputs = self._host_inputs()
        if inputs:
            rows = self._host_input_rows()
            if rows["identity"] is not None:
                changed = codex_host.changed_rows(inputs, codex_host.fingerprint(rows))
        if not changed and not host.restart_due:
            return
        with self._lock():
            if self._handoff_state() or self._live_codex() is not host:
                return
            host.restart_due = True
            self._set_shared_handoff("restarting")
        print(f"Remote Control restart due, changed: {', '.join(changed) or 'the state of the connection'}.", flush=True)
        self._threading().Thread(target=self._await_host_restart, daemon=True, name="remote-host-restart").start()

    def begin_shared_handoff(self, *, restart: bool = False) -> None:
        """Hold new page sends, drain the local turns, stop the local process, join the socket, and resume the queue.

        A handoff starts only when the page may run on the shared host. Without `restart` it does not start while the
        page is already on the shared host. After a failed drain, join, handshake or initialization the messages stay in
        the queue with a clear status, and the handoff is tried again.
        """
        if not self._remote_control_allowed():
            return
        with self._lock():
            handoff = self._handoff_state()
            again = handoff == "retry"
            if handoff and not again:
                return
            if isinstance(self._live_codex(), remote_host.SharedHost) and not restart and not again:
                return
            self._set_shared_handoff("holding")
        self._threading().Thread(target=self._call_shared_handoff, daemon=True, name="shared-host-handoff").start()

    def _joined_host(self) -> remote_host.SharedHost | None:
        """Return a SharedHost whose socket joined and initialized, retrying the socket once before the turn.

        The handoff only runs with Remote Control on and its host ready, so the shared host is built here directly;
        the selection of make_live_codex is not asked again.
        """
        for _ in range(2):
            host = remote_host.SharedHost(remote_host.host_socket_path(self._codex_home()),
                                          enabled=self._remote_control_allowed, **self._live_host_wiring())
            if host.ready_for_message():
                return host
            host.close()
        return None

    def _shared_handoff(self) -> None:
        """Drain and stop the local process, then join the socket before resuming the queue."""
        time_mod = self._time()
        try:
            deadline = time_mod.monotonic() + self._shared_handoff_seconds()
            while (self._active_task_runners() or self._running_processes()) and time_mod.monotonic() < deadline:
                time_mod.sleep(0.05)
            if self._active_task_runners() or self._running_processes():
                self._fail_shared_handoff("The page is still working; the message stays and can be sent again.")
                return
            with self._lock():
                if self._handoff_state() != "holding":
                    return
                self._set_shared_handoff("connecting")
            # The host may still be starting: its socket is joined only once the start is over. A host that is off has
            # nothing to join, so the handoff gives up at once.
            deadline = time_mod.monotonic() + remote_host.CONNECT_SECONDS
            while time_mod.monotonic() < deadline and self._host_state() not in ("ready", "off", "error"):
                time_mod.sleep(0.05)
            # In error the host can still run and only lack its connection to the ChatGPT service, so its socket is tried.
            # A host that did not stop when asked may hold old rules, and the page does not join it.
            if self._host_state() not in ("ready", "error") or self._remote_control_supervisor().host == "old":
                self._fail_shared_handoff("The shared host is not ready; the message stays and can be sent again.")
                return
            if not self._remote_control_allowed():
                self._fail_shared_handoff("Remote Control is no longer on; the message stays and can be sent again.")
                return
            old = self._live_codex()
            if isinstance(old, remote_host.SharedHost):
                old.leave()  # A restart: the old line is closed already.
            else:
                old.stop("Remote Control takes the page")
            host = self._call_joined_host()
            if host is None or not isinstance(host, remote_host.SharedHost):
                self._fail_shared_handoff("The shared connection did not start; the message stays and can be sent again.")
                return
            with self._lock():
                if self._handoff_state() == "connecting" and self._remote_control_allowed():
                    self._set_live_codex(host)
                    self._set_shared_handoff("")
                    self._set_shared_handoff_error("")
                else:
                    host.leave()
                    return
        except Exception as exc:
            self._fail_shared_handoff(f"The shared connection did not start: {exc}")
            return
        self._start_next_queued()

    def host_state(self) -> str:
        """Return the state the Remote Control host reports, or "" when it cannot be read."""
        try:
            return str(self._remote_control_supervisor().snapshot().get("state") or "")
        except Exception:
            return ""

    def fail_shared_handoff(self, status: str) -> None:
        """Give up a handoff for now: the messages stay in the queue with a clear status, and it is tried again.

        The page does not go back to a process of its own: Remote Control is still on, and two processes would work in the
        same chats. Turning Remote Control off gives the page its own process.
        """
        with self._lock():
            if self._handoff_state() not in ("holding", "connecting"):
                return
            self._set_shared_handoff("retry")
            self._set_shared_handoff_error(status)
        print(f"Shared host handoff: {status}", flush=True)
        self._schedule_shared_retry()

    def schedule_shared_retry(self) -> None:
        """Try the handoff again after a pause."""
        timer = self._threading().Timer(self._shared_retry_seconds(), self._retry_shared_handoff)
        timer.daemon = True
        timer.start()

    def retry_shared_handoff(self) -> None:
        """Try a handoff again that did not finish, unless a stop or a restart came meanwhile.

        A host in error whose socket could not be joined is started again first; its start ends an old one before.
        """
        if self._handoff_state() != "retry":
            return
        if not self._remote_control_allowed():
            self._schedule_shared_retry()
            return
        supervisor = self._remote_control_supervisor()
        if self._host_state() == "error" and supervisor.signed_in():
            self._write_host_inputs()
            supervisor.resume()
        self._begin_shared_handoff()

    def hold_for_remote_stop(self) -> None:
        """Hold page sends before closing the client and asking the host to stop."""
        with self._lock():
            self._set_shared_handoff("stopping")
        self._close_shared_line()

    def close_shared_line(self) -> None:
        """Close the page's connection to the host's socket before an existing stop path; the host serves the other
        client on its own."""
        host = self._live_codex()
        if isinstance(host, remote_host.SharedHost):
            host.close_line()

    def finish_shared_host(self, confirmed: bool) -> None:
        """Give the page back its own process after the host confirmed stop.

        The waiting messages use the local path only after a confirmed stop, when the host is meant to stay off; an
        unsuccessful stop leaves them held with a clear status.
        """
        with self._lock():
            host = self._live_codex()
            if isinstance(host, remote_host.SharedHost):
                host.leave()
                if confirmed:
                    self._set_live_codex(self._make_live_codex(local_only=True))
            self._set_shared_handoff("" if confirmed else "stop failed")
            if confirmed:
                self._set_shared_handoff_error("")
            else:
                self._set_shared_handoff_error(
                    "Remote Control did not stop cleanly; the waiting messages stay and can be sent again.")
        if confirmed:
            self._start_next_queued()
        else:
            print(f"Shared host: {self._shared_handoff_error()}", flush=True)
