"""Start, watch and end the browser terminal: the Codex command line in tmux, shown by ttyd.

ttyd serves the page on a Unix socket and starts one tmux client for each open page. The clients all join one tmux
session, `codex`, which belongs to the tmux server and not to ttyd. So a closed page, or an ended ttyd, ends only the
view: Codex goes on, and the next page finds it.

This module opens no port and decides nothing about who may reach the terminal. The caller makes the private folder
that holds both sockets.
"""

from __future__ import annotations

import os
import shlex
import socket
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

SESSION = "codex"
START_LIMIT = 5.0  # How long a new ttyd may take until its socket accepts.
START_POLL = 0.05
STOP_LIMIT = 5.0  # How long ttyd may take to end by itself before it is killed.
TMUX_LIMIT = 2.0

# The environment of ttyd and Codex, the folder Codex starts in, and the Codex command.
Launch = Callable[[], tuple[dict[str, str], str | Path, list[str]]]


def _log(line: str) -> None:
    print(f"Terminal: {line}", flush=True)


def _end(process: subprocess.Popen[bytes], grace: float) -> None:
    """End a process and reap it; kill it when it does not end in the grace time."""
    if grace:
        process.terminate()
        try:
            process.wait(grace)
            return
        except subprocess.TimeoutExpired:
            pass
    process.kill()
    try:
        process.wait(STOP_LIMIT)
    except subprocess.TimeoutExpired:
        _log("ttyd did not end after it was killed.")


class TerminalSession:
    """One ttyd process and the tmux server behind it.

    - ttyd_socket is the path ttyd listens on. It must end in `.sock` or `.socket`: ttyd takes any other value of
      `-i` for a network interface.
    - tmux_socket is the path of the tmux server's own socket.
    - launch() is called at each start of ttyd, so a changed setting counts from the next start. A tmux session that
      still lives keeps the Codex it has.
    """

    def __init__(self, ttyd_socket: str | Path, tmux_socket: str | Path, launch: Launch) -> None:
        self._ttyd_socket = str(ttyd_socket)
        self._tmux_socket = str(tmux_socket)
        self._launch = launch
        self._lock = threading.Lock()  # One start or close at a time. status() does not take it, so it never waits.
        self._process: subprocess.Popen[bytes] | None = None
        # For the tmux commands of status() and close(). Never the worker's own environment, which holds tokens.
        self._environment = {"PATH": os.environ.get("PATH", os.defpath)}

    def ensure(self) -> bool:
        """Start ttyd unless it runs. Return whether it runs and accepts connections; a failed start is logged."""
        with self._lock:
            if self._running():
                return True
            self._process = None
            try:
                environment, folder, codex = self._launch()
                self._remove_old_socket()
                # ttyd logs the whole command it starts, so its output is not kept.
                process = subprocess.Popen(
                    self._command(folder, codex), env=environment, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, ValueError) as error:
                _log(f"ttyd did not start: {error}")
                return False
            self._environment = dict(environment)
            self._process = process
            problem = self._wait_until_it_accepts(process)
            if problem:
                _end(process, grace=0)
                self._process = None
                _log(f"ttyd did not start: {problem}")
                return False
            return True

    def status(self) -> dict[str, bool | int]:
        """Return whether ttyd runs, and how many browsers look at the session."""
        clients = self._tmux("list-clients", "-t", SESSION)
        return {"running": self._running(), "windows": len(clients.splitlines())}

    def close(self) -> None:
        """End ttyd and the tmux server of this socket, with the Codex in it. ensure() can start both again."""
        with self._lock:
            if self._process is not None:
                _end(self._process, STOP_LIMIT)
                self._process = None
            self._tmux("kill-server")

    def _running(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def _command(self, folder: str | Path, codex: list[str]) -> list[str]:
        """Return the ttyd command. tmux gives its last argument, one string, to a shell."""
        window = f"{shlex.join(codex)}; exec bash -l"
        return ["ttyd", "-i", self._ttyd_socket, "-W", "-T", "xterm-256color",
                "tmux", "-u", "-S", self._tmux_socket, "new-session", "-A", "-s", SESSION, "-c", str(folder), window]

    def _remove_old_socket(self) -> None:
        """Delete the socket file that an ended ttyd left. Any other kind of file stays."""
        try:
            if stat.S_ISSOCK(os.lstat(self._ttyd_socket).st_mode):
                os.unlink(self._ttyd_socket)
        except FileNotFoundError:
            pass

    def _wait_until_it_accepts(self, process: subprocess.Popen[bytes]) -> str:
        """Wait until the socket accepts a connection. Return an empty string, or what went wrong."""
        deadline = time.monotonic() + START_LIMIT
        while (left := deadline - time.monotonic()) > 0:
            if process.poll() is not None:
                return f"it ended with exit code {process.returncode}"
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(left)
                    probe.connect(self._ttyd_socket)
                return ""
            except OSError:
                time.sleep(START_POLL)
        return f"its socket did not accept a connection in {START_LIMIT:g} seconds"

    def _tmux(self, *arguments: str) -> bytes:
        """Run one command on the tmux server of this socket. Return its output, empty after any error."""
        try:
            result = subprocess.run(
                ["tmux", "-S", self._tmux_socket, *arguments], env=self._environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TMUX_LIMIT, check=False)
        except (OSError, subprocess.SubprocessError):
            return b""
        return result.stdout if result.returncode == 0 else b""
