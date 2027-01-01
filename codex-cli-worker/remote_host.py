"""Codex's own Remote Control host, run through Codex's own commands.

`codex remote-control start`, `pair` and `stop` start a host that runs beside the app, give a pairing code, and end
the host. This module runs those commands, keeps the owner's choice, and says in plain words when the ChatGPT app
cannot reach this house. What each command answers is in docs/design/remote-control-commands.md.

It reads only exit codes and the one JSON object on stdout. No text of Codex reaches a message, a log line or an
exception; the machine's name and the pairing code are the only values it shows, each after a check of its form.

The page's connection to the host's socket (HostLine, SharedHost and the constants it reads) stands in
remote_host_parts.py, except UNLOAD_SECONDS, which stays here. Every name a caller imports from this module stays
here.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time
import types  # noqa: F401 (used by remote_host_parts)
import urllib.parse
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

import approvals  # noqa: F401 (used by remote_host_parts)
import codex_host  # noqa: F401 (used by remote_host_parts)
import tool_threads  # noqa: F401 (used by remote_host_parts)

# remote_host_parts holds the page's connection to the host's socket. This module keeps every name it had before the
# split, whether its own code uses it or a caller imports it from here.
from remote_host_parts import (CONNECT_SECONDS, CLOSING, HostLine, QUIET_STATUS, SharedHost,  # noqa: F401
                               TOOL_POLL_SECONDS, TOOL_STATUS)

START = ("remote-control", "start", "--json")
PAIR = ("remote-control", "pair", "--json")
STOP = ("remote-control", "stop", "--json")
# Prints JSON without an option. Exit code 0 means that the host runs.
VERSION = ("app-server", "daemon", "version")
# The host runs a copy of Codex below CODEX_HOME. This replaces the copy with the calling version, our pinned one.
REFRESH = ("app-server", "daemon", "update", "--from-cli", "--yes")

COMMAND_SECONDS = 90.0
STOP_SECONDS = 30.0
RETRY_SECONDS = 15.0
MINUTE = 60.0
HOUR = 3600.0
DAY = 24 * HOUR
WEEKDAY_DAYS = 6
LOG_LINES = 40
MAX_ANSWER_BYTES = 1024 * 1024
FAILED_STATUS = ("errored", "disabled")
# The exit code this module gives for a command that did not start, was ended, or passed its limit.
NO_ANSWER = 124

# The socket the Remote Control host listens on: a link in the kept folder points at the socket in the private
# folder, and the page joins it there. The first card's proof opened two clients on this socket.
HOST_SOCKET_NAME = "app-server-control.sock"
# How long a thread may take to unload: the first card measured 3 s until its tools ended. remote_host_parts reads it
# at the moment of the call, so a test that replaces it here reaches that code too.
UNLOAD_SECONDS = 10.0

DEFAULT_NAME = "Home Assistant"
MAX_NAME_BYTES = 63
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{3,63}")

OFF = "Remote Control is off."
STARTING = "Starting Remote Control…"
READY = "The ChatGPT app can reach this house."
STOP_FAILED = "Remote Control could not be stopped. Turn it on and off again, or restart the app."
KEPT_CHOICE_STOP = "Remote Control stopped; the saved choice stays."
BUSY = "Remote Control is busy with another step. Try again in a moment."
TURN_ON_FIRST = "Turn Remote Control on first."
NO_PAIRING = "Codex could not provide a new pairing code. Check that Remote Control is on and ready, then try again."
# The page's name for the code that a person types.
PAIRING_FIELD = "pairing_code"
WHAT_TO_DO = {
    "signed_out": "Sign in to Codex again, then turn Remote Control off and on.",
    "host_down": "Turn Remote Control off and on again.",
    "start_failed": "Check the internet connection, then turn Remote Control off and on again.",
}


def machine_name(value: Any) -> str:
    """Return the name to show in the ChatGPT app: the option, cleaned, or "Home Assistant" when it is empty.

    Letters, digits, spaces, dots, dashes and underscores are kept; anything else becomes a space, runs of spaces
    collapse, and the result is cut to 63 bytes, the longest host name Linux accepts.
    """
    text = re.sub(r"[^A-Za-z0-9 ._-]", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" .-_")
    return text.encode("ascii")[:MAX_NAME_BYTES].decode("ascii").rstrip(" .-_") or DEFAULT_NAME


def qr_data_url(text: str) -> str:
    """Return a QR code for the text as a data: URL of an SVG with a white background; empty if qrcode is missing."""
    try:
        from qrcode import QRCode
        from qrcode.image.svg import SvgPathFillImage
    except ImportError:
        return ""
    qr = QRCode(border=4)
    qr.add_data(text)
    qr.make(fit=True)
    buffer = io.BytesIO()
    qr.make_image(image_factory=SvgPathFillImage).save(buffer)
    return "data:image/svg+xml;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def socket_folder(user_id: int) -> Path:
    """Return the folder that holds the host's real socket; Codex takes no setting for it."""
    return Path(f"/tmp/codex-daemon-{user_id}")


def host_socket_path(codex_home: Path) -> Path:
    """Return the link that points at the host's socket (docs/design/remote-control-commands.md)."""
    return Path(codex_home) / "app-server-control" / HOST_SOCKET_NAME


def socket_gone(path: Path) -> bool:
    """Return whether no host listens on this socket: the connection is refused, or the socket is not there.

    The probe opens the socket and closes it again; it sends nothing. Any other answer, a slow one too, counts as a
    host that listens.
    """
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        try:
            probe.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            return True
        except OSError:
            return False
    return False


def command_runner(codex_binary: str, env_factory: Callable[[], dict[str, str]]) -> Callable[..., tuple[int, str]]:
    """Return the function that RemoteHost runs its commands with; it never raises for a command that fails."""

    def run(arguments: list[str], *, cwd: str, timeout: float, cancelled: threading.Event) -> tuple[int, str]:
        """Run one Codex command with stdin closed; end it at its limit, or as soon as `cancelled` is set."""
        # A file and not a pipe: the host that `start` leaves behind can then never keep the answer open.
        with tempfile.TemporaryFile() as output:
            try:
                proc = subprocess.Popen([codex_binary, *arguments], cwd=cwd, env=env_factory(),
                                        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
            except OSError:
                return NO_ANSWER, ""
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                if cancelled.is_set() or time.monotonic() >= deadline:
                    _end(proc)
                    return NO_ANSWER, ""
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            output.seek(0)
            return proc.returncode, output.read(MAX_ANSWER_BYTES).decode("utf-8", errors="replace")

    return run


def _end(proc: subprocess.Popen[bytes]) -> None:
    """End a command and what it started in its own session; a host that already runs has a session of its own."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with suppress(OSError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            continue


# The hosts that the sign-out of this thread has stopped so far; None outside check_after_sign_out.
_STOPPED_BY_SIGN_OUT: ContextVar[list[RemoteHost] | None] = ContextVar("stopped_by_sign_out", default=None)


@contextmanager
def check_after_sign_out() -> Iterator[None]:
    """Look once at each host that the block stopped with its choice kept, so the page says "signed out" at once.

    Only a sign-out uses this. Take back and a restart also stop a host and keep the choice, but they start it again
    themselves and need no look.
    """
    stopped: list[RemoteHost] = []
    mark = _STOPPED_BY_SIGN_OUT.set(stopped)
    try:
        yield
    finally:
        _STOPPED_BY_SIGN_OUT.reset(mark)
    for host in stopped:
        host.check()


class RemoteHost:
    """Own the Remote Control host: the owner's choice, the commands one at a time, and the state for the page.

    `lock` guards the fields and is never held while a command runs. `turn` is held by the one step that runs
    commands. Each stop sets the current `cancel` event and puts a new one in its place, so every step that began
    before the stop ends its command and leaves the state alone. A stop that a newer start overtakes leaves the
    stopping to that start.
    """

    def __init__(
        self,
        run: Callable[..., tuple[int, str]],
        codex_home: Path,
        state_path: Path,
        name_factory: Callable[[], Any],
        signed_in: Callable[[], bool | None],
        workdir_factory: Callable[[], str],
        keep_folders: Callable[[], Any] = lambda: None,
        zone: Callable[[], tzinfo | None] = lambda: None,
        clock: Callable[[], float] = time.time,
        ticks: Callable[[], float] = time.monotonic,
        pause: Callable[[threading.Event, float], bool] = lambda event, seconds: event.wait(seconds),
        private_socket_folder: Path | None = None,
        gone: Callable[[], bool] | None = None,
    ) -> None:
        """Keep the functions the host needs; nothing runs and nothing is written here.

        run(arguments, cwd=, timeout=, cancelled=) gives the exit code and stdout (command_runner makes the real
        one). signed_in answers True, False, or None when the sign-in check did not finish. clock is the time of day,
        for the pairing code's end and the day of the message; ticks only counts seconds, for waits, so a clock that
        is set at start does not end them. pause waits, and returns True when its event was set meanwhile. gone says
        whether nothing listens on the host's socket; without one, the socket below codex_home is probed
        (socket_gone).
        """
        self.run = run
        self.codex_home = codex_home
        self.state_path = state_path
        self.name_factory = name_factory
        self.signed_in = signed_in
        self.workdir_factory = workdir_factory
        self.keep_folders = keep_folders
        self.zone = zone
        self.clock = clock
        self.ticks = ticks
        self.pause = pause
        self.gone = gone or (lambda: socket_gone(host_socket_path(codex_home)))
        # The first folder holds the link that clients open, the second one the socket itself. codex-bwrap hides both.
        self.private_folders = (codex_home / "app-server-control", private_socket_folder or socket_folder(os.geteuid()))
        self.settings_path = codex_home / "app-server-daemon" / "settings.json"
        self.program = codex_home / "packages" / "app-server-daemon" / "current" / "bin" / "codex"
        self.lock = threading.RLock()
        self.turn = threading.Lock()
        self.cancel = threading.Event()
        self.starting: threading.Event | None = None
        self.starts = 0  # Counts the starts, so a stop that waited for the turn sees that a newer start came.
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        # What is known of the host: "up", "stopped", "old" (a stop failed, so it may hold old rules), or "" (unknown).
        self.host = ""
        self.state = "off"
        self.message = OFF
        self.server_name = ""
        self.code = ""
        self.code_url = ""
        self.code_end = 0.0
        self.down_since: float | None = None
        self.down_reason = ""
        self.cut_off: float | None = None  # When a stop that keeps the choice began, until the host is back.
        self.revived: float | None = None  # When revive() last started a host that was down, until one is ready.

    def prepare(self) -> None:
        """Make the socket's folders, mode 0700, before any sandbox starts: codex-bwrap hides only what exists."""
        self.codex_home.mkdir(parents=True, exist_ok=True)
        for folder in self.private_folders:
            folder.mkdir(mode=0o700, exist_ok=True)
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                raise OSError("The private socket folder must be a real folder that the worker owns.")
            if stat.S_IMODE(info.st_mode) != 0o700:
                folder.chmod(0o700)

    # Saved choice -------------------------------------------------------------------------------

    def enabled(self) -> bool:
        """Return the owner's saved choice; a file that is missing, unreadable or of another shape is off."""
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8")).get("enabled") is True
        except (OSError, ValueError, AttributeError):
            return False

    def _save_enabled(self, value: bool) -> None:
        """Save the owner's choice, in the file and the shape used since 0.5.0; the caller holds the lock."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled": value}), encoding="utf-8")
        os.replace(tmp, self.state_path)

    # Actions ------------------------------------------------------------------------------------

    def resume(self) -> dict[str, Any]:
        """At the app's start, start the host again if the owner left Remote Control on."""
        with self.lock:
            if self.enabled():
                self._begin()
        return self.snapshot()

    def start(self) -> dict[str, Any]:
        """Save the choice and start the host in a thread; a start that is under way goes on."""
        with self.lock:
            self._save_enabled(True)
            self._begin()
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        """Save the choice off, end a command that still runs, and stop the host."""
        return self._stop(keep_choice=False)

    def stop_keeping_choice(self) -> dict[str, Any]:
        """Stop the host and keep the owner's saved choice: after Codex signed out, when the page takes a chat back
        from the phone, and for a restart."""
        stopped = _STOPPED_BY_SIGN_OUT.get()
        if stopped is not None:
            stopped.append(self)
        return self._stop(keep_choice=True)

    def pair(self) -> tuple[bool, dict[str, Any]]:
        """Ask the host for a pairing code; the state has a plain `error` when there is none."""
        with self.lock:
            if not self.enabled():
                return False, {**self.snapshot(), "error": TURN_ON_FIRST}
            if self.starting is not None or not self.turn.acquire(blocking=False):
                return False, {**self.snapshot(), "error": BUSY}
            cancel = self.cancel
            may_ask = self.host != "old"
            self._clear_code()
        try:
            pairing = self._new_code(cancel) if may_ask else None
            with self.lock:
                if pairing is not None and not cancel.is_set():
                    self.code, self.code_url, self.code_end = pairing
                    self.log.append("A new pairing code is ready on this page.")
                    return True, self.snapshot()
                self.log.append("Codex gave no pairing code.")
        finally:
            self.turn.release()
        return False, {**self.snapshot(), "error": NO_PAIRING}

    def check(self) -> bool:
        """Look whether the ChatGPT app can reach the house; a host that runs stays as it is.

        Returns False when it did not look: the choice is off, or another step runs and the next turn is soon enough.
        """
        with self.lock:
            if not self.enabled() or self.starting is not None or not self.turn.acquire(blocking=False):
                return False
            cancel = self.cancel
        try:
            reason = self._why_down(cancel)
            with self.lock:
                if cancel.is_set() or self.starting is not None:
                    return False
                if reason:
                    self._set_down(reason)
                else:
                    self._set_ready()
            return True
        finally:
            self.turn.release()

    def revive(self, start: bool = True) -> str:
        """After the host's socket refused a connection or was gone: look at once, and start a host that is down.

        Returns the state after the look: "starting" when a start is under way, "error" when the host is down and no
        start is tried now. A host that does not start is started again an hour later at the earliest, so a caller
        never waits twice for the same failure. With `start` False it only looks. A signed-out Codex starts no host.
        """
        with self.lock:
            if not self.enabled() or self.state == "off":
                return self.state
            if self.state == "ready" and self.gone():
                self._set_down("host_down")
        self.check()
        with self.lock:
            down = self.state == "error" and self.down_reason != "signed_out"
            if start and down and self.starting is None and self.enabled():
                now = self.ticks()
                if self.revived is None or now - self.revived >= HOUR:
                    self.revived = now
                    self._begin()
            return self.state

    def watch(self, ended: threading.Event | None = None) -> None:
        """Check at once, then each day, and each hour while the house is down; keep the writable folders each minute.

        Each minute it also probes the socket of a host that counts as ready; one that is gone is looked at then and
        started again (revive).
        """
        ended = ended or threading.Event()
        checked: float | None = None
        while True:
            try:
                # Codex starts no command when a writable folder of its settings is gone.
                self.keep_folders()
            except Exception:
                with self.lock:
                    self.log.append("A writable folder could not be made again.")
            now = self.ticks()
            if self.state == "ready" and self.gone():
                self.revive()
                checked = now
            elif checked is None or now - checked >= (HOUR if self.down_since is not None else DAY):
                if self.check():
                    checked = now
            if self.pause(ended, MINUTE):
                return

    # Steps --------------------------------------------------------------------------------------

    def _begin(self) -> None:
        """Start the thread of one start, unless one is under way; the caller holds the lock."""
        if self.starting is not None:
            return
        cancel = self.starting = self.cancel
        self.starts += 1
        self._clear_code()
        self.state, self.message = "starting", STARTING
        self.log.append(STARTING)
        threading.Thread(target=self._start, args=(cancel,), name="remote-host-start", daemon=True).start()

    def _start(self, cancel: threading.Event) -> None:
        """Wait for the turn, bring the host up and record how it went, unless a stop came meanwhile."""
        with self.turn:
            try:
                answer = self._bring_up(cancel)
            except Exception:
                answer = None
            # Asked before the lock is taken: the sign-in check runs a command.
            signed_out = answer is None and not cancel.is_set() and self._signed_out()
            with self.lock:
                if cancel.is_set():
                    return
                self.starting = None
                if answer is None:
                    self.log.append("Remote Control did not start.")
                    self._set_down("signed_out" if signed_out else "start_failed")
                else:
                    name = answer.get("serverName")
                    self.server_name = machine_name(name) if isinstance(name, str) and name.strip() else ""
                    self._set_ready()

    def _bring_up(self, cancel: threading.Event) -> dict[str, Any] | None:
        """Run the commands of one start; return the answer of a connected host, or None."""
        if self.host not in ("up", "stopped") and not self._end_host(cancel):
            return None
        self._write_settings()
        if self.program.exists():
            code, answer = self._ask(REFRESH, COMMAND_SECONDS, cancel)
            refreshed = code == 0 and answer is not None and answer.get("status") in ("updated", "noUpdate")
            if not refreshed:
                with self.lock:
                    if not cancel.is_set():
                        self.host = "old"
                        self.log.append("The host's copy of Codex could not be refreshed.")
                return None
        deadline: float | None = None
        while not cancel.is_set():
            limit = COMMAND_SECONDS if deadline is None else min(COMMAND_SECONDS, deadline - self.ticks())
            if limit <= 0:
                return None
            code, answer = self._ask(START, limit, cancel)
            now = self.ticks()
            deadline = now + CONNECT_SECONDS if deadline is None else deadline
            # Exit code 1 does not say that no host runs: it can also run without a connection yet.
            remaining = deadline - now
            if remaining <= 0 or not self._runs(cancel, min(COMMAND_SECONDS, remaining)):
                return None
            if self.ticks() >= deadline or (answer is None and code != 1):
                return None
            if answer is not None:
                status = answer.get("status")
                if self._connected(answer):
                    return answer
                if status not in ("connected", "connecting", "timedOut"):
                    return None
            remaining = deadline - self.ticks()
            if remaining <= RETRY_SECONDS:
                self.pause(cancel, remaining)
                return None
            if self.pause(cancel, RETRY_SECONDS):
                return None
        return None

    def _stop(self, keep_choice: bool) -> dict[str, Any]:
        """End what runs, wait for the host's own answer to a stop, and record it unless a newer start came."""
        with self.lock:
            if not keep_choice:
                self._save_enabled(False)
            self.cancel.set()
            self.cancel = threading.Event()
            self.starting = None
            self.cut_off = self.ticks() if keep_choice else None
            starts = self.starts
            # Until the stop has answered: a start that gets the turn first then stops the host itself.
            self.host = "old"
            off = KEPT_CHOICE_STOP if keep_choice and self.enabled() else OFF
            self._set_off(off)
        with self.turn:
            with self.lock:
                overtaken = self.starts != starts
            if not overtaken:
                # Its own event, never set: a second stop waits for this one and does not break it off.
                stopped = self._end_host(threading.Event())
                with self.lock:
                    self.log.append("Remote Control stopped." if stopped else "Remote Control did not stop.")
                    if self.starts == starts:
                        # Written again: a check may have had the turn just before this step.
                        self._set_off(off)
                        if not stopped:
                            self.state, self.message = "error", STOP_FAILED
        return self.snapshot()

    def _end_host(self, cancel: threading.Event) -> bool:
        """Stop the host; True when Codex says that none runs now."""
        code, answer = self._ask(STOP, STOP_SECONDS, cancel)
        stopped = code == 0 and answer is not None and answer.get("status") in ("stopped", "notRunning")
        with self.lock:
            self.host = "stopped" if stopped else "old"
        return stopped

    def _runs(self, cancel: threading.Event, limit: float = COMMAND_SECONDS) -> bool:
        """Ask Codex whether the host runs; this step only reads."""
        code, answer = self._ask(VERSION, limit, cancel)
        return code == 0 and answer is not None and answer.get("status") == "running"

    @staticmethod
    def _connected(answer: dict[str, Any] | None) -> bool:
        """Return whether this answer to START says that the host is connected to the ChatGPT service."""
        return answer is not None and answer.get("status") == "connected" and answer.get("timedOut") is not True

    def _signed_out(self) -> bool:
        """Return True only for a clear "no" of the sign-in check; one that did not finish says nothing."""
        try:
            return self.signed_in() is False
        except Exception:
            return False

    def _why_down(self, cancel: threading.Event) -> str:
        """Return why the app cannot reach the house, or an empty text when the host runs and is connected."""
        if self._signed_out():
            return "signed_out"
        # Without a clear answer whether the host runs is still worth asking.
        if self.host == "old":
            return "start_failed"  # A host that would not stop may hold old rules, so it is never called ready.
        # VERSION first, so that a check does not start a host that is gone.
        if not self._runs(cancel):
            return "start_failed" if self.down_reason == "start_failed" else "host_down"
        # VERSION asks only the local socket. START leaves a host that runs alone and says how its connection is.
        _code, answer = self._ask(START, COMMAND_SECONDS, cancel)
        return "" if self._connected(answer) else "start_failed"

    def _new_code(self, cancel: threading.Event) -> tuple[str, str, float] | None:
        """Return a code that a person can type, the address for its QR code, and its end time; or None."""
        code, answer = self._ask(PAIR, COMMAND_SECONDS, cancel)
        if code != 0 or answer is None:
            return None
        typed, end, opaque = answer.get("manualPairingCode"), answer.get("expiresAt"), answer.get("pairingCode")
        if not isinstance(typed, str) or not CODE_RE.fullmatch(typed):
            return None
        # Seconds since 1970, as in the fixture of codex-rs/cli/src/remote_control_cmd.rs, rust-v0.179.0.
        if isinstance(end, bool) or not isinstance(end, (int, float)) or not self.clock() < end < float("inf"):
            return None
        url = ""
        if isinstance(opaque, str) and 0 < len(opaque) <= 2048:
            with suppress(UnicodeError):
                url = "https://chatgpt.com/codex/pair?pairing_code=" + urllib.parse.quote(opaque, safe="")
        return typed, url if len(url.encode("utf-8")) <= 2048 else "", end

    def _write_settings(self) -> None:
        """Turn the host's own updater off before its first start: the app pins its Codex. A file that is there stays."""
        if os.path.lexists(self.settings_path):
            return
        self.settings_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updater": {"autoUpdateEnabled": False}}), encoding="utf-8")
        os.replace(tmp, self.settings_path)

    def _ask(self, command: tuple[str, ...], limit: float, cancel: threading.Event) -> tuple[int, dict[str, Any] | None]:
        """Run one command; return its exit code and its JSON object, or None for any answer that is a failure."""
        if cancel.is_set():
            return NO_ANSWER, None
        try:
            code, text = self.run(list(command), cwd=self.workdir_factory(), timeout=limit, cancelled=cancel)
            if code != 0:
                return (NO_ANSWER if text.strip() else code), None
            answer = json.loads(text)
        except ValueError:
            return 0, None
        except Exception:
            return NO_ANSWER, None
        if not isinstance(answer, dict) or answer.get("status") in FAILED_STATUS:
            return code, None
        return code, answer

    # State --------------------------------------------------------------------------------------

    def _clear_code(self) -> None:
        self.code, self.code_url, self.code_end = "", "", 0.0

    def _set_off(self, message: str) -> None:
        """Record a stop; the caller holds the lock."""
        self._clear_code()
        self.down_since, self.down_reason = None, ""
        self.state, self.message = "off", message

    def _set_ready(self) -> None:
        """Record a good start or a good check; the caller holds the lock."""
        if self.state != "ready":
            self.log.append(READY)
        if self.cut_off is not None:
            self.log.append(f"The phone was cut off for {self.ticks() - self.cut_off:.0f} seconds.")
            self.cut_off = None
        self.host = "up"
        self.revived = None
        self.state, self.message = "ready", READY
        self.down_since, self.down_reason = None, ""

    def _set_down(self, reason: str) -> None:
        """Record a failed start or a bad check; the first one sets the day. The caller holds the lock."""
        if self.down_since is None:
            self.down_since = self.clock()
            self.log.append("The ChatGPT app can't reach this house.")
        self.down_reason = reason
        if self.host != "old":
            self.host = ""
        self.state = "error"
        self._clear_code()

    def _down_message(self, since: float, reason: str) -> str:
        """Say since when the house is down, in its own time zone, and what to do."""
        day = ""
        try:
            zone = self.zone()
            if zone is not None:
                first = datetime.fromtimestamp(since, zone)
                days = (datetime.fromtimestamp(self.clock(), zone).date() - first.date()).days
                day = f" since {first:%A}" if days < WEEKDAY_DAYS else f" since {first:%B} {first.day}"
        except Exception:
            day = ""
        return f"The ChatGPT app can't reach this house{day}. {WHAT_TO_DO[reason]}"

    def snapshot(self) -> dict[str, Any]:
        """Return the state the page shows. While a start is under way, an earlier fault is kept but not shown."""
        configured = machine_name(self.name_factory())
        with self.lock:
            enabled = self.enabled()
            state, message, name, log = self.state, self.message, self.server_name, list(self.log)
            since, reason = (self.down_since, self.down_reason) if state == "error" else (None, "")
            shown = enabled and bool(self.code) and self.clock() < self.code_end
            code, url = (self.code, self.code_url) if shown else ("", "")
        if since is not None:
            message = self._down_message(since, reason)
        warning = (f"The ChatGPT app shows this house as “{name}”, not as “{configured}”."
                   if enabled and name and name != configured else "")
        return {
            "enabled": enabled,
            "state": state,
            "message": message,
            "machine_name": name,
            "configured_name": configured,
            PAIRING_FIELD: code,
            "pairing_url": url,
            "pairing_qr": qr_data_url(url or code) if code else "",
            "name_warning": warning,
            "policy_warning": "",
            # A page that an older version left in the cache still reads this field; the version holds nothing back now.
            "available": True,
            "log": log,
            "down_since": "" if since is None else datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="seconds"),
            "down_reason": reason,
        }
