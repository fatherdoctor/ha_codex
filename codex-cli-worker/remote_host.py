"""Codex's own Remote Control host, run through Codex's own commands.

`codex remote-control start`, `pair` and `stop` start a host that runs beside the app, give a pairing code, and end
the host. This module runs those commands, keeps the owner's choice, and says in plain words when the ChatGPT app
cannot reach this house. What each command answers is in docs/design/remote-control-commands.md.

It reads only exit codes and the one JSON object on stdout. No text of Codex reaches a message, a log line or an
exception; the machine's name and the pairing code are the only values it shows, each after a check of its form.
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
import types
import urllib.parse
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

import approvals
import codex_host
import tool_threads

UNAVAILABLE = "Remote Control is not in this version."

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
CONNECT_SECONDS = 120.0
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
# The statuses of a thread that runs no turn (ThreadStatus at rust-v0.179.0); any other one keeps a due restart waiting.
QUIET_STATUS = ("idle", "notLoaded", "systemError")
# A tool program's runtimeStatus (McpServerConnectionStatus) in the words of its startup notice; the others still start.
TOOL_STATUS = {"connected": "ready", "failed": "failed", "cancelled": "cancelled", "disabled": "failed",
               "authenticationRequired": "failed"}
TOOL_POLL_SECONDS = 0.25
# Codex's refusal while a thread unloads, and how long that may take: the first card measured 3 s until its tools ended.
CLOSING = "is closing; retry"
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
        signed_in: Callable[[], bool],
        workdir_factory: Callable[[], str],
        keep_folders: Callable[[], Any] = lambda: None,
        zone: Callable[[], tzinfo | None] = lambda: None,
        clock: Callable[[], float] = time.time,
        ticks: Callable[[], float] = time.monotonic,
        pause: Callable[[threading.Event, float], bool] = lambda event, seconds: event.wait(seconds),
        private_socket_folder: Path | None = None,
    ) -> None:
        """Keep the functions the host needs; nothing runs and nothing is written here.

        run(arguments, cwd=, timeout=, cancelled=) gives the exit code and stdout (command_runner makes the real
        one). clock is the time of day, for the pairing code's end and the day of the message; ticks only counts
        seconds, for waits, so a clock that is set at start does not end them. pause waits, and returns True when
        its event was set meanwhile.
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

    @property
    def available(self) -> bool:
        """Remote Control is available in beta versions of the app."""
        return "-beta." in os.environ.get("ADDON_VERSION", "")

    def enabled(self) -> bool:
        """Return whether this version can use the owner's saved choice."""
        if not self.available:
            return False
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
        if not self.available:
            return {**self.snapshot(), "error": UNAVAILABLE}
        with self.lock:
            self._save_enabled(True)
            self._begin()
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        """Save the choice off, end a command that still runs, and stop the host."""
        return self._stop(keep_choice=False)

    def stop_keeping_choice(self) -> dict[str, Any]:
        """Stop the host and keep the owner's saved choice: before Codex signs out, and when the page takes a
        chat back from the phone."""
        return self._stop(keep_choice=True)

    def pair(self) -> tuple[bool, dict[str, Any]]:
        """Ask the host for a pairing code; the state has a plain `error` when there is none."""
        if not self.available:
            return False, {**self.snapshot(), "error": UNAVAILABLE}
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

    def watch(self, ended: threading.Event | None = None) -> None:
        """Check at once, then each day, and each hour while the house is down; keep the writable folders each minute."""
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
            if checked is None or now - checked >= (HOUR if self.down_since is not None else DAY):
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
            with self.lock:
                if cancel.is_set():
                    return
                self.starting = None
                if answer is None:
                    self.log.append("Remote Control did not start.")
                    self._set_down("start_failed")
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

    def _why_down(self, cancel: threading.Event) -> str:
        """Return why the app cannot reach the house, or an empty text when the host runs and is connected."""
        try:
            signed_in = bool(self.signed_in())
        except Exception:
            signed_in = True  # Nobody could say; whether the host runs is still worth asking.
        if not signed_in:
            return "signed_out"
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
            "available": self.available,
            "log": log,
            "down_since": "" if since is None else datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="seconds"),
            "down_reason": reason,
        }


# The page's connection to the host's socket ----------------------------------------------------------------------------


class HostLine:
    """One client's connection to the host's socket, seen as the line reader and line writer codex_host expects.

    The host speaks WebSocket over its Unix socket. Each message holds whole JSON-RPC lines, and the host puts no
    newline at the end of one, so the end of a message is the end of a line. Each flush goes out as one message.
    Closing the line closes this connection only: the host goes on for every other client.
    """

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self._pending: deque[str] = deque()
        self._condition = threading.Condition()
        self._closed = False
        self._write_lock = threading.Lock()
        self._outbox: list[str] = []
        threading.Thread(target=self._read_frames, daemon=True, name="shared-host-frame-reader").start()

    @classmethod
    def connect(cls, path: Path, timeout: float = CONNECT_SECONDS) -> HostLine:
        """Open the host's Unix socket and speak WebSocket on it; a failure raises and leaves no socket behind."""
        import websocket  # The installed WebSocket library from the proof (websocket-client).
        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(timeout)
        try:
            raw.connect(str(path))
            connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=timeout)
        except BaseException:
            raw.close()
            raise
        raw.settimeout(None)  # The reader waits for messages until the connection closes, as the proof did.
        return cls(connection)

    def write(self, text: str) -> None:
        """Buffer one written line; flush sends it as one frame. A closed line refuses every write."""
        with self._write_lock:
            if self._closed:
                raise OSError("the shared line is closed")
            self._outbox.append(text)

    def flush(self) -> None:
        """Send every buffered line as one frame; a frame the connection cannot take ends the line."""
        with self._write_lock:
            if not self._outbox:
                return
            text = "".join(self._outbox)
            self._outbox.clear()
        try:
            self.connection.send(text)
        except Exception as exc:
            self.close()
            raise OSError("the shared line broke") from exc

    def _read_frames(self) -> None:
        """Keep the lines of every message until the connection ends; readline hands them out."""
        try:
            while True:
                frame = self.connection.recv()
                if not frame:
                    break
                text = frame if isinstance(frame, str) else frame.decode("utf-8", "replace")
                with self._condition:
                    self._pending.extend(f"{line}\n" for line in text.split("\n") if line.strip())
                    self._condition.notify_all()
        except Exception:
            pass
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def readline(self) -> str:
        """The next line of the connection, or "" when it has ended."""
        with self._condition:
            self._condition.wait_for(lambda: self._pending or self._closed)
            return self._pending.popleft() if self._pending else ""

    def close(self) -> None:
        """Close this connection only; the host serves every other client on its own. Done twice is done once."""
        with self._write_lock:
            self._closed = True
        with self._condition:
            self._condition.notify_all()
        with suppress(Exception):
            self.connection.close()


class SharedHost(codex_host.CodexHost):
    """A page client on the existing Remote Control process."""

    def __init__(self, socket_path: Path, *, connector: Callable[[Path], HostLine] | None = None, **options: Any) -> None:
        self.socket_path = Path(socket_path)
        self.connector = connector or HostLine.connect
        self._join_lock = threading.Lock()
        self._leave = False  # The page left on purpose: the line stays closed and nothing joins again.
        self._early: list[tuple[Any, dict[str, Any]]] = []  # (session, notice) kept until the turn is identified.
        self._restart_due = False
        self.old_rules: set[str] = set()  # Threads that still run on an earlier folder or instructions (server.py).
        options["session_file"] = lambda _thread_id: None

        def open_line(_args: list, _env: dict) -> types.SimpleNamespace:
            """The socket join as a start: any failure of it is an OSError the start path retries once."""
            if self._leave:  # Read under the lock, so a leave that came first always wins.
                raise OSError("the page left the shared chat")
            try:
                line = self.connector(self.socket_path)
            except Exception as exc:  # noqa: BLE001 - a handshake failure is a start failure, like a dead socket.
                raise OSError(f"the host's socket did not take the connection: {exc}") from exc
            return types.SimpleNamespace(line=line, stdin=line, stdout=line, stderr=io.StringIO(), poll=lambda: None)

        super().__init__(spawn=open_line, reap=lambda process: process.line.close(), **options)

    @property
    def restart_due(self) -> bool:
        """Whether the host itself has to restart. A new line to the same host changes nothing in it, so this stays
        True until the host has restarted: the page then joins it with a new SharedHost."""
        return self._restart_due

    @restart_due.setter
    def restart_due(self, due: bool) -> None:
        self._restart_due = self._restart_due or due

    def _start(self, new_fingerprint: dict[str, str]) -> bool:
        """Start the line; a join that failed is tried once more, unless the page left on purpose meanwhile."""
        result = super()._start(new_fingerprint)
        if not result and self.process is None and not self._closed and not self._leave:
            result = super()._start(new_fingerprint)
        return result

    def close_line(self) -> None:
        """Close the page's connection without waiting, for good; the host serves the other client on its own."""
        with self.lock:
            self._leave = True
            process = self.process
        if process is not None:
            process.line.close()

    def leave(self) -> None:
        """Close the line, end the page's running exchanges, and disable reconnect."""
        self.close_line()
        with self.lock:
            taken = self._take_process() if self.process is not None and not self._closed else None
        if taken is not None:
            self._finish_stop(taken, "the page left the shared chat", "The page left the shared chat.")

    def _unload(self, thread_id: str) -> bool:
        """Release this client's subscription even if other clients keep the thread loaded."""
        self._call("thread/unsubscribe", {"threadId": thread_id})
        return True

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request of the host; after the load of a chat, also ask for the state of its tool programs."""
        generation = self._generation
        result = self._ask_open(method, params)
        if method in ("thread/start", "thread/resume"):
            threading.Thread(target=self._watch_tools, args=((result.get("thread") or {}).get("id"), generation),
                             daemon=True, name="shared-host-tools").start()
        return result

    def _ask_open(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request; one that meets a thread which is just unloading is sent again until the thread has closed."""
        deadline = self.clock() + UNLOAD_SECONDS
        while True:
            try:
                return super()._call(method, params)
            except codex_host.HostError as exc:
                if CLOSING not in str(exc) or self.clock() >= deadline:
                    raise
            time.sleep(TOOL_POLL_SECONDS)

    def _watch_tools(self, thread_id: Any, generation: int) -> None:
        """Ask for the tool programs that a waking chat waits for: a client that joins a thread which another
        client loaded gets no startup notice (seen in the first card's proof)."""
        deadline = self.clock() + self.ready_timeout
        while self.clock() < deadline:
            with self.lock:
                chat = self.chats.get(self.chat_for_thread(thread_id))
                names = list(chat.tool_names) if chat is not None else []
                waiting = self._tool_report(names, thread_id)[1]
                over = (chat is not None and chat.live) or (bool(names) and not waiting)
                if over or generation != self._generation or self.process is None:
                    return
            for name in waiting:
                with suppress(codex_host.HostError):
                    page = self._call("mcpServerStatus/list", {"threadId": thread_id, "serverName": name})
                    for entry in page.get("data") or []:
                        if entry.get("name") == name and entry.get("runtimeStatus") in TOOL_STATUS:
                            with self.lock:
                                self._tool_status[(thread_id, name)] = TOOL_STATUS[entry["runtimeStatus"]]
                                self._notice.notify_all()
            time.sleep(TOOL_POLL_SECONDS)

    def apply_settings(self, thread_id: str, settings: dict[str, Any], load: dict[str, Any]) -> bool:
        """Give the host a chat's policy fields for its next turn; True only when the host acknowledged them. A thread
        that nobody has loaded is loaded with `load` for the update and let go again. A lost answer is settled by a
        second update on a new line: the same update twice is the same setting."""
        for _ in range(2):
            if not self.join():
                continue
            with suppress(codex_host.HostError, OSError, ValueError), self._wake_lock:
                loaded = thread_id in self.loaded_threads()
                if not loaded:
                    self._ask_open("thread/resume", {**load, "threadId": thread_id})
                try:
                    self._call("thread/settings/update", {"threadId": thread_id, **settings})
                finally:
                    if not loaded:
                        with suppress(codex_host.HostError):
                            self._call("thread/unsubscribe", {"threadId": thread_id})
                return True
        return False

    def loaded_threads(self) -> list[str]:
        """Every thread the host has loaded, for any client; HostError also for an answer that cannot be read."""
        threads: list[str] = []
        cursor: Any = None
        while True:
            page = self._call("thread/loaded/list", {"limit": 50, "cursor": cursor})
            data = page.get("data") if isinstance(page, dict) else None
            if not isinstance(data, list) or not all(isinstance(item, str) and item for item in data):
                raise codex_host.HostError("the list of loaded threads cannot be read")
            threads.extend(data)
            cursor = page.get("nextCursor")
            if not cursor:
                return threads

    def host_reports_work(self) -> bool:
        """Whether the host reports work on any loaded thread, also on one this page never subscribed to. A query
        that fails and an unknown status count as work: only a quiet host lets a restart through."""
        try:
            for thread_id in self.loaded_threads():
                read = self._call("thread/read", {"threadId": thread_id, "includeTurns": False})
                thread = read.get("thread")
                status = thread.get("status") if isinstance(thread, dict) else None
                kind = status.get("type") if isinstance(status, dict) else None
                if not isinstance(kind, str) or kind not in QUIET_STATUS:
                    return True
            return False
        except (codex_host.HostError, OSError, ValueError):
            return True

    def join(self) -> bool:
        """Whether the line is up; join the socket when it is not. A line the page left joins nothing again."""
        with self._join_lock:  # A second caller waits until the first one has initialized the line.
            with self.lock:
                if self._closed or self._leave or not self.enabled():
                    return False
                if self.process is not None:
                    return True
            return self._start({})

    def ready_for_message(self) -> bool:
        """Whether a new message may start here: never while a restart of the host is due, with or without a line.
        The worker does that restart once nothing works (server.restart_host_when_idle)."""
        return not self.restart_due and self.join() and not self.restart_due

    def _crash(self, generation: int, reason: str) -> None:
        """A broken shared line fails the page's running exchanges and joins again, without charging the crash
        budget of the worker's own process. A line the page closed on purpose stays closed."""
        with self.lock:
            if generation != self._generation or self.process is None or self._leave:
                return
            taken = self._take_process()
            self._early.clear()
        self._finish_stop(taken, None, failure="The shared connection ended before the exchange finished; the "
                           "message may have run, so check the chat's history before sending it again.")
        with self.lock:
            if self._closed or self._leave or not self.enabled():
                return
            self.log("The shared connection ended; joining the host's socket again.")
            # join, not ready_for_message: the line comes back also while a restart of the host is due.
            self._restart_thread = threading.Thread(target=self.join, daemon=True, name="shared-host-restart")
            self._restart_thread.start()

    def _route(self, message: dict[str, Any], generation: int) -> None:
        """Route replies and owned requests, buffering notices until the start reply."""
        with self.lock:
            if generation != self._generation:
                return
            request_id = message.get("id")
            method = message.get("method")
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if request_id is not None and not method:
                session = self._reply_owner(request_id)
                if session is None:
                    return
            elif request_id is not None:
                if not self._owned_turn(params):
                    return
                session = self._session_for(params)
            else:
                if not self._noted_later(method, params):
                    self._note(method, params)
                session = self._session_for(params)
                if session is None:
                    if method in ("item/started", "item/completed") and not self.chat_for_thread(codex_host._thread_of(params)):
                        self._note(method, params)
                    return
                if self._early_needed(session, params):
                    self._early.append((session, message))
                    return
        self._deliver(session, message)

    def _deliver(self, session: Any, message: dict[str, Any]) -> None:
        """Deliver the message and drain buffered notices after the start reply identifies the turn."""
        params = message.get("params") or {}
        turn_id = self._notice_turn_id(params)
        session_turn = getattr(session, "turn_id", "")
        thread_id = codex_host._thread_of(params)
        method = message.get("method")
        # A turn that ends before the page's turn has a name (a compaction still waits for it) is another client's.
        if method in ("turn/started", "turn/completed") and not turn_id:
            return  # A turn without an ID cannot be attributed to this session.
        if turn_id and turn_id != session_turn and (session_turn or method == "turn/completed"):
            if thread_id not in getattr(session, "child_threads", ()):
                return
        with self.lock:
            if self._session_for(params) is session and self._noted_later(method, params):
                self._note(method, params)
        if method == "turn/completed" and turn_id and turn_id == session_turn:
            with self.lock:
                task_id = self.chat_for_thread(thread_id)
                if thread_id == getattr(session, "thread_id", None) and self._session_for(params) is session and task_id:
                    tool_threads.CHATS.release(task_id)
        try:
            session.receive(message)
        except Exception as exc:  # noqa: BLE001 - any error of one session ends that exchange, never the reader.
            with self.lock:
                self._early = [item for item in self._early if item[0] is not session]
            session.fail(f"The shared permission connection failed: {exc}")
            return
        if message.get("id") is not None and getattr(session, "turn_id", ""):
            with self.lock:
                kept = [item for item in self._early if item[0] is session]
                self._early = [item for item in self._early if item[0] is not session]
            for item, buffered in kept:
                self._deliver(item, buffered)

    def _session_for(self, params: dict[str, Any]) -> Any:
        """The session of the chat the message's thread belongs to, or None. Lock held."""
        thread_id = codex_host._thread_of(params)
        chat = self.chats.get(self.chat_for_thread(thread_id))
        if chat is None and isinstance(thread_id, str):
            chat = next((item for item in self.chats.values() if thread_id in item.child_threads
                         or thread_id in getattr(item.session, "child_threads", ())), None)
        return chat.session if chat is not None else None

    def _noted_later(self, method: Any, params: dict[str, Any]) -> bool:
        """Whether _deliver notes this notice, once it is known to belong to the page's turn: an item, and a turn on
        the chat's own thread while a page session is attached. Another client's turn is then never noted. Lock held."""
        thread_id = codex_host._thread_of(params)
        chat = self.chats.get(self.chat_for_thread(thread_id))
        attached = chat is not None and chat.session is not None and chat.thread_id == thread_id
        return method in ("item/started", "item/completed") or (attached and method in ("turn/started", "turn/completed"))

    def _owned_turn(self, params: dict[str, Any]) -> bool:
        """Whether a request of Codex belongs to this page's own turn or its helpers, by RPC and turn ID. Lock held."""
        session = self._session_for(params)
        if session is None:
            return False
        thread_id = params.get("threadId")
        if isinstance(thread_id, str) and thread_id and thread_id in getattr(session, "child_threads", ()):
            return True  # A helper's request: the session answers it without a card of its own.
        turn_id = params.get("turnId")
        return isinstance(turn_id, str) and bool(turn_id) and turn_id == getattr(session, "turn_id", "")

    def _early_needed(self, session: Any, params: dict[str, Any]) -> bool:
        """Buffer early turn notices. Compaction learns its turn ID from a notice."""
        turn_id = self._notice_turn_id(params)
        return bool(turn_id and not getattr(session, "turn_id", "")
                    and getattr(session, "_turn_method", None) != approvals.COMPACT_REQUEST)

    @staticmethod
    def _notice_turn_id(params: dict[str, Any]) -> str:
        turn = params.get("turn")
        value = params.get("turnId") or (turn.get("id") if isinstance(turn, dict) else None)
        return value if isinstance(value, str) else ""
