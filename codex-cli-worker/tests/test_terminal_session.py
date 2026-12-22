"""The browser terminal: ttyd and tmux start, end and start again.

A small Python program stands for ttyd. It takes the same flags, writes down its arguments and environment, and
listens on the socket. A connection that sends something is an open page: the program then runs its command in a
terminal of its own, as ttyd does.
"""
import contextlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from terminal_session import TerminalSession  # noqa: E402

FAKE_TTYD = """\
import getopt, json, os, pty, socket, sys, threading, time

options, command = getopt.getopt(sys.argv[1:], "i:WT:")
options = dict(options)
folder = os.path.dirname(options["-i"])
with open(os.path.join(folder, f"start-{os.getpid()}.json"), "w") as record:
    json.dump({"pid": os.getpid(), "args": sys.argv[1:], "command": command, "env": dict(os.environ)}, record)
mode = os.environ.get("FAKE_MODE")
if mode == "ends":
    sys.exit(3)
if mode == "silent":
    time.sleep(60)


def drain(terminal):
    try:
        while os.read(terminal, 4096):
            pass
    except OSError:
        pass


listener = socket.socket(socket.AF_UNIX)
listener.bind(options["-i"])
listener.listen()
while True:
    connection, _ = listener.accept()
    with connection:
        page = connection.recv(16)
    if page:
        pid, terminal = pty.fork()
        if pid == 0:
            os.environ["TERM"] = options["-T"]
            os.execvp(command[0], command)
        threading.Thread(target=drain, args=(terminal,), daemon=True).start()
"""

FAKE_CODEX = """\
import json, os, sys

with open(os.path.join(os.environ["HOME"], "codex.jsonl"), "a") as record:
    record.write(json.dumps(sys.argv[1:]) + "\\n")
"""

HARD_ARGUMENT = """a b'c"d; exit 7; $HOME"""


def wait_for(condition, limit=10):
    """Wait until condition() is true, and return whether it became so."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class TerminalSessionTests(unittest.TestCase):
    def setUp(self):
        try:
            import pytest_socket
        except ImportError:
            pass
        else:  # The Home Assistant plugin blocks sockets before each test.
            pytest_socket.enable_socket()
            pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
        # A socket path must be short, so the folder is not under a long temporary folder of the test run.
        folder = tempfile.TemporaryDirectory(prefix="ts-", dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.programs = self.folder / "bin"
        self.programs.mkdir()
        for name, source in (("ttyd", FAKE_TTYD), ("codex", FAKE_CODEX)):
            program = self.programs / name
            program.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
            program.chmod(0o755)
        self.ttyd_socket = self.folder / "ttyd.sock"
        self.tmux_socket = self.folder / "tmux.sock"
        # LC_ALL keeps Python, which stands for ttyd here, from adding a locale variable of its own.
        self.env = {"PATH": f"{self.programs}:{os.environ.get('PATH', os.defpath)}", "HOME": str(self.folder),
                    "LC_ALL": "C.UTF-8", "SHELL": "/bin/sh"}
        self.codex = ["codex", HARD_ARGUMENT]
        self.session = TerminalSession(self.ttyd_socket, self.tmux_socket,
                                       lambda: (self.env, str(self.folder), self.codex))
        self.addCleanup(self.session.close)

    def starts(self):
        """Return what each started ttyd wrote down, by process id."""
        records = [json.loads(path.read_text(encoding="utf-8")) for path in self.folder.glob("start-*.json")]
        return {record["pid"]: record for record in records}

    def kill_ttyd(self, pid):
        os.kill(pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not self.session.status()["running"]))

    def open_page(self):
        with socket.socket(socket.AF_UNIX) as page:
            page.connect(str(self.ttyd_socket))
            page.sendall(b"page")

    def codex_runs(self):
        record = self.folder / "codex.jsonl"
        return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []

    def test_two_calls_start_one_process(self):
        barrier = threading.Barrier(2)
        results = []

        def call():
            barrier.wait()
            results.append(self.session.ensure())

        threads = [threading.Thread(target=call) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, [True, True])
        self.assertTrue(self.session.ensure())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.session.status(), {"running": True, "windows": 0})

    def test_starts_again_after_a_kill_and_after_close(self):
        for case, end in (("killed", self.kill_ttyd), ("closed", lambda _pid: self.session.close())):
            with self.subTest(case):
                self.assertTrue(self.session.ensure())
                before = self.starts()
                end(max(before, key=lambda pid: (self.folder / f"start-{pid}.json").stat().st_mtime_ns))
                self.assertFalse(self.session.status()["running"])
                self.assertTrue(self.ttyd_socket.is_socket(), "the old socket file is in place")
                self.codex = ["codex", f"changed after {case}"]
                self.assertTrue(self.session.ensure())
                new = [record for pid, record in self.starts().items() if pid not in before]
                self.assertEqual(len(new), 1)
                self.assertIn(f"changed after {case}", new[0]["command"][-1])

    def test_a_bad_start_is_false_with_one_log_line(self):
        nothing = self.folder / "empty"
        nothing.mkdir()
        cases = {"no ttyd program": {"PATH": str(nothing)}, "ends at once": {"FAKE_MODE": "ends"},
                 "never listens": {"FAKE_MODE": "silent"}}
        good = self.env
        for case, change in cases.items():
            with self.subTest(case):
                self.env = {**good, **change}
                output = io.StringIO()
                began = time.monotonic()
                with contextlib.redirect_stdout(output):
                    self.assertFalse(self.session.ensure())
                self.assertLess(time.monotonic() - began, 7)
                self.assertEqual(len(output.getvalue().splitlines()), 1)
                self.assertFalse(self.session.status()["running"])
        self.env = good
        self.assertTrue(self.session.ensure(), "a failed start does not block the next one")

    def test_arguments_and_environment(self):
        self.assertTrue(self.session.ensure())
        (start,) = self.starts().values()
        self.assertEqual(start["env"], self.env)
        self.assertNotIn("-p", start["args"])
        for flag, value in (("-i", self.ttyd_socket), ("-S", self.tmux_socket), ("-c", self.folder)):
            self.assertEqual(start["args"][start["args"].index(flag) + 1], str(value))
        subprocess.run(["sh", "-c", start["command"][-1]], env=self.env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
        self.assertEqual(self.codex_runs(), [[HARD_ARGUMENT]])

    @unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
    def test_the_tmux_session_outlives_codex_and_ttyd(self):
        def tmux(path, *arguments):
            return subprocess.run(["tmux", "-S", str(path), *arguments], env=self.env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=10, check=False)

        def windows(count):
            return wait_for(lambda: self.session.status()["windows"] == count)

        def shell_runs():
            panes = tmux(self.tmux_socket, "list-panes", "-t", "codex", "-F", "#{pane_current_command}")
            return panes.stdout.strip() == "bash"

        other = self.folder / "other.sock"
        self.assertEqual(tmux(other, "new-session", "-d", "sleep 60").returncode, 0)
        self.addCleanup(tmux, other, "kill-server")

        self.assertTrue(self.session.ensure())
        self.open_page()
        self.assertTrue(windows(1))
        self.assertTrue(wait_for(shell_runs), "a shell follows Codex")
        self.assertEqual(self.codex_runs(), [[HARD_ARGUMENT]])

        self.kill_ttyd(*self.starts())
        self.assertTrue(windows(0))
        self.assertTrue(shell_runs(), "the session lives without ttyd")
        self.assertTrue(self.session.ensure())
        self.open_page()
        self.assertTrue(windows(1))
        self.assertEqual(len(self.codex_runs()), 1, "the new page joined the old session")

        self.session.close()
        self.assertNotEqual(tmux(self.tmux_socket, "has-session").returncode, 0)
        self.assertEqual(tmux(other, "has-session").returncode, 0, "another tmux server goes on")


if __name__ == "__main__":
    unittest.main()
