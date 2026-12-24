"""Proofs P1 to P7, P9 and P10 of the long-lived Codex design, and P11 and P12, run against the pinned Codex CLI.

The design keeps one `codex app-server` process alive and runs each chat as a thread in
it. Before any of that is built, these tests check what the design assumes about the pinned program:

- P1: after `thread/start` or `thread/resume`, every required tool program runs, and Codex sends a ready notice
  for each (`mcpServer/startupStatus/updated`).
- P2: with `thread_unload_delay_secs=0`, `thread/unsubscribe` unloads an idle thread, its tool programs stop,
  and `thread/closed` arrives.
- P3: `thread/resume` of a paused thread gives the same thread id and its history, and the next turn sees the
  earlier turns.
- P4: a turn whose permission mode differs from the thread's applies that mode and starts no tool program again.
- P5: three times (process start to `initialize`; `thread/start` to all tools ready; `thread/resume` of a chat
  with 20 turns to all tools ready). Not a gate: the times are printed for the pull request.
- P6: after `turn/interrupt`, `turn/completed` arrives and the thread accepts a new turn.
- P7: what Codex does when a second process (as remote control is) adds a turn to a thread that is live here.
  Recorded, not a gate, unless Codex damages the session file.
- P9: each tool program receives `_meta.threadId` in `tools/call`, equal to the chat's thread id, and the id of a
  new thread is known before its first tool call. A sub-agent's call carries the sub-agent's own thread id.
- P10: two threads of one process run a turn at the same time, each event names its thread, each thread has its
  own required tool programs and shares the one that is not required (GitHub), and `turn/interrupt` of one does
  not stop the other.
- P11: Codex takes its session answer (acceptForSession) for a plain command, although it lists it only for a
  network request: the same command does not ask again in that thread, and a different command does.
- P12: Codex writes its memory folder (memory_home.py) with no question when it is the last writable root, also through
  the links at its old places, and Codex's settings beside it stay read-only.

P8 (the sandbox and the worker's sockets) is in test_sandbox_sockets.py.

RemoteControlCommands runs Codex's own Remote Control commands without an account. What they answer is
written in docs/design/remote-control-commands.md.

No account and no network: a local HTTP server stands in for the model and answers with scripted items. The
tool programs are the worker's own, launched with the worker's own arguments (server.build_app_server_args),
each behind a small relay that writes every line Codex sends it to a log. Their sockets do not exist here, so a
tool call returns an error to Codex; the proofs read only what Codex sent.

The tests skip when the pinned CLI is not present, and fail instead when HA_TEST_REQUIRE_CODEX=1 (the
Verification checks container job sets it). A proof that runs a sandboxed command also skips, with Bubblewrap's own
message, on a computer where Bubblewrap cannot make a network namespace; that job never skips it. Run them by hand with HA_TEST_CODEX=<path to the codex binary of the
pinned package> (SANDBOX_TESTING.md).
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import queue
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

PINNED_VERSION = "0.179.0"
CODEX = os.environ.get("HA_TEST_CODEX", "/usr/local/bin/codex")
MODEL = "gpt-5.1-codex"
WAIT = 45
STARTUP_WAIT = 40  # seconds Codex waits for a tool program to answer; it must stay under WAIT


def pinned_cli_present() -> bool:
    """Return True when the binary in HA_TEST_CODEX (or the image's) is the pinned version."""
    try:
        version = subprocess.run([CODEX, "--version"], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return PINNED_VERSION in version


def needs_cli(test_class: type) -> type:
    """Skip a test class without the pinned CLI, or fail at once when HA_TEST_REQUIRE_CODEX=1 asks for it.

    The container step of the verification workflow sets HA_TEST_REQUIRE_CODEX=1. A move of the Codex pin that
    leaves PINNED_VERSION behind then fails the step, so a green step always means the proofs ran.
    """
    if pinned_cli_present():
        return test_class
    reason = f"the pinned Codex CLI {PINNED_VERSION} is not at {CODEX}"
    if os.environ.get("HA_TEST_REQUIRE_CODEX") == "1":
        raise RuntimeError(f"HA_TEST_REQUIRE_CODEX=1, but {reason}")
    return unittest.skip(reason)(test_class)


def no_network_namespace() -> str:
    """Return why Bubblewrap cannot make a network namespace on this computer, or "" when it can.

    Codex starts each sandboxed command in a new network namespace, and Bubblewrap needs a netlink socket to set
    up its loopback. A test runner that is itself in a sandbox can refuse that socket; then no sandboxed command
    runs, and a proof that needs one cannot be made there. Only a Bubblewrap that ran and failed counts. With
    HA_TEST_REQUIRE_CODEX=1 the answer is always "", so in the container job such a proof fails and never skips.
    """
    if os.environ.get("HA_TEST_REQUIRE_CODEX") == "1":
        return ""
    # Codex takes the bwrap on PATH, else the one in its package.
    bwrap = shutil.which("bwrap") or str(Path(CODEX).resolve().parents[1] / "codex-resources" / "bwrap")
    try:
        probe = subprocess.run([bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "true"],
                               capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    if probe.returncode == 0:
        return ""
    return f"Bubblewrap cannot make a network namespace on this computer: {probe.stderr.strip()}"


NO_NETWORK_NAMESPACE = no_network_namespace()
needs_network_namespace = unittest.skipIf(bool(NO_NETWORK_NAMESPACE), NO_NETWORK_NAMESPACE)


def allow_local_sockets() -> None:
    """Allow the stand-in model's local HTTP server and the Unix sockets under pytest.

    The Home Assistant pytest plugin blocks socket creation before each test. These tests need a TCP server on
    127.0.0.1 and Unix sockets, so they lift the block and keep connections limited to 127.0.0.1 and Unix
    sockets. Call it in setUp: the plugin blocks again before the next test. Outside pytest it does nothing.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        import pytest_socket

        pytest_socket.enable_socket()
        pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)


# ---------------------------------------------------------------------------------------------------------------
# The stand-in model
# ---------------------------------------------------------------------------------------------------------------

def message_text(item: dict[str, Any]) -> str:
    """Return the text of one input message item of a Responses request."""
    parts = item.get("content")
    if isinstance(parts, str):
        return parts
    return "".join(part.get("text", "") for part in parts or [] if isinstance(part, dict))


class QuietHTTPServer(ThreadingHTTPServer):
    """An HTTP server that does not print the broken pipe of a request Codex stopped (an interrupted turn)."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Ignore a client that went away; report anything else."""
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


class ScriptedModel:
    """A Responses API stand-in that answers each request from the script named in the latest user message.

    A user message that contains `[script:<name>]` selects `scripts[<name>]`, a list of steps. The step taken is
    the number of tool outputs after that message, so one request gets one step and the model needs no state.
    A step is a dict: {"shell": <command>, **extra arguments}, {"tool": (<server>, <tool>), "arguments": {...}},
    {"spawn": <message for a sub-agent>}, {"hold": <threading.Event>} (wait, then answer with the next step), or
    {"final": <text>}. Past the end of the script the model answers "done".

    A request from Codex's own reviewer (Auto-review) is told apart by its output schema and answered with
    `review_outcome` ("allow" or "deny"); it counts in `reviews`, not in the scripts.
    """

    def __init__(self) -> None:
        self.scripts: dict[str, list[dict[str, Any]]] = {}
        self.review_outcome = "deny"
        self.reviews: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.in_flight = 0
        self.most_in_flight = 0
        self._lock = threading.Lock()
        model = self

        class Handler(BaseHTTPRequestHandler):
            """Serve one Responses request as an event stream."""

            def log_message(self, *_args: Any) -> None:
                """Keep the stand-in's access log out of the test output."""

            def do_POST(self) -> None:
                """Answer one request with the step its script names."""
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                item = model.answer(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in (
                    {"type": "response.created", "response": {"id": "resp"}},
                    {"type": "response.output_item.added", "output_index": 0, "item": item},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": {"id": "resp", "status": "completed",
                                                                "output": [item]}},
                ):
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()

        self.http = QuietHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        """Return the address Codex's model provider setting points at."""
        return f"http://127.0.0.1:{self.http.server_port}/v1"

    def close(self) -> None:
        """Stop the HTTP server."""
        self.http.shutdown()
        self.http.server_close()

    def requests_for(self, name: str) -> list[dict[str, Any]]:
        """Return the requests whose latest user message selected the script `name`."""
        return [request for request in self.requests if script_name(request) == name]

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        """Pick the step for one request, waiting first when the step says hold."""
        if is_review(request):
            with self._lock:
                self.reviews.append(request)
            verdict = {"risk_level": "low", "user_authorization": "unknown", "outcome": self.review_outcome,
                       "rationale": "scripted test reviewer"}
            return self.item(request, {"final": json.dumps(verdict)}, "review")
        with self._lock:
            self.requests.append(request)
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            name = script_name(request)
            steps = self.scripts.get(name or "", [])
            index = outputs_since_user(request)
            step = steps[index] if index < len(steps) else {"final": "done"}
            if "hold" in step:
                step["hold"].wait(WAIT)
                step = steps[index + 1] if index + 1 < len(steps) else {"final": "done"}
            return self.item(request, step, f"{name}_{index}")
        finally:
            with self._lock:
                self.in_flight -= 1

    @staticmethod
    def item(request: dict[str, Any], step: dict[str, Any], call_id: str) -> dict[str, Any]:
        """Build the one output item of a step."""
        if "final" in step:
            return {"type": "message", "role": "assistant", "status": "completed", "phase": "final_answer",
                    "content": [{"type": "output_text", "text": step["final"], "annotations": []}]}
        if "shell" in step:
            namespace, tool = find_tool(request, "exec_command")
            arguments = {"cmd": step["shell"], "max_output_tokens": 4000,
                         **{key: value for key, value in step.items() if key != "shell"}}
        elif "spawn" in step:
            namespace, tool = find_tool(request, "spawn_agent")
            arguments = {"message": step["spawn"]}
        else:
            server, wanted = step["tool"]
            namespace, tool = find_tool(request, wanted, server)
            arguments = step.get("arguments", {})
        item = {"type": "function_call", "call_id": call_id, "name": tool, "arguments": json.dumps(arguments)}
        if namespace:
            item["namespace"] = namespace
        return item


def is_review(request: dict[str, Any]) -> bool:
    """Return True for a request from Codex's reviewer: it asks for an answer with an allow or deny outcome."""
    schema = ((request.get("text") or {}).get("format") or {}).get("schema") or {}
    return "outcome" in (schema.get("properties") or {})


def script_name(request: dict[str, Any]) -> str | None:
    """Return the script the latest user message of a request names, or None."""
    for item in reversed(request.get("input") or []):
        if item.get("type") == "message" and item.get("role") == "user":
            text = message_text(item)
            if "[script:" in text:
                return text.split("[script:", 1)[1].split("]", 1)[0]
    return None


def outputs_since_user(request: dict[str, Any]) -> int:
    """Count the tool outputs after the latest user message that names a script."""
    count = 0
    for item in reversed(request.get("input") or []):
        if item.get("type") == "message" and item.get("role") == "user" and "[script:" in message_text(item):
            return count
        if str(item.get("type", "")).endswith("_output"):
            count += 1
    return count


def offered_tools(request: dict[str, Any]) -> list[tuple[str | None, str]]:
    """Return (namespace, name) for each function a request offers the model."""
    found = []
    for tool in request.get("tools") or []:
        if tool.get("type") == "namespace":
            found.extend((tool.get("name"), child.get("name")) for child in tool.get("tools") or [])
        else:
            found.append((None, tool.get("name")))
    return found


def find_tool(request: dict[str, Any], name: str, server: str | None = None) -> tuple[str | None, str]:
    """Return (namespace, function name) of one offered function.

    Without `server`, the function is named `name` (a built-in such as exec_command). With it, the function is
    the MCP tool `name` of that server: Codex offers it in a namespace or under a name that holds the server's.
    """
    for namespace, offered in offered_tools(request):
        if server is None and offered == name:
            return namespace, offered
        if server is not None and offered and offered.endswith(name) and server in f"{namespace}{offered}":
            return namespace, offered
    raise AssertionError(f"no such tool offered: {server or ''} {name}: {offered_tools(request)}")


# ---------------------------------------------------------------------------------------------------------------
# The tool programs, each behind a relay that logs what Codex sends
# ---------------------------------------------------------------------------------------------------------------

RELAY = textwrap.dedent('''
    """Start one tool program and write each line Codex sends it, with the time and process id, to a log."""
    import json, os, subprocess, sys, threading, time
    log, real = sys.argv[1], sys.argv[2:]
    child = subprocess.Popen(real, stdin=subprocess.PIPE, stdout=sys.stdout, bufsize=0)
    def write(kind, value):
        with open(log, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": kind, "pid": os.getpid(), "time": time.time(), "value": value}) + "\\n")
    write("start", real)
    for line in sys.stdin.buffer:
        try:
            write("in", json.loads(line))
        except ValueError:
            write("raw", line.decode(errors="replace"))
        child.stdin.write(line)
        child.stdin.flush()
    write("eof", None)
    child.stdin.close()
    child.wait()
''')


def worker_app_server_args(root: Path) -> tuple[list[str], list[str]]:
    """Return the worker's own app-server arguments with each tool program behind the relay, and the server names.

    server.build_app_server_args is the launch the chat page uses. Only the binary and each tool program's
    command change: the command becomes the relay, which then starts the same program with the same arguments.

    The option home_assistant_mcp is off here: these proofs cover the worker's own tool programs, and the bundled
    hass-mcp (installed only in the image, with a Supervisor token) cannot start on a test runner, so Codex would
    report it failed after its 30 second start timeout. test_ha_mcp_option.py covers that server's launch.
    """
    import hass_mcp
    import server

    relay = root / "relay.py"
    relay.write_text(RELAY, encoding="utf-8")
    with patch.object(hass_mcp, "enabled", lambda _options: False):
        args = server.build_app_server_args()
    assert args[1] == "app-server", args[:2]
    args = args[2:]
    names = []
    rewritten = []
    index = 0
    while index < len(args):
        flag, value = args[index], args[index + 1] if index + 1 < len(args) else ""
        if flag == "--config" and value.startswith("mcp_servers.") and ".command=" in value:
            name = value.split(".")[1]
            names.append(name)
            program = json.loads(value.split("=", 1)[1])
            # The program's own args follow in the next --config pair (".args="); fold them into the relay's.
            arg_value = args[index + 3]
            assert arg_value.startswith(f"mcp_servers.{name}.args="), arg_value
            program_args = json.loads(arg_value.split("=", 1)[1])
            rewritten += ["--config", f"mcp_servers.{name}.command={json.dumps(sys.executable)}",
                          "--config", f"mcp_servers.{name}.args="
                          + json.dumps([str(relay), str(root / f"tool-{name}.log"), program, *program_args])]
            index += 4
            continue
        rewritten.append(flag)
        index += 1
    # Codex gives each program 30 seconds to answer its first message (hass_mcp.TOOL_START_SECONDS). A busy test
    # runner can be slower still: a required program then fails the thread, and GitHub's never reports ready. These
    # proofs are about threads, turns and processes, not about the speed of the host, so they wait longer.
    for name in names:
        rewritten += ["--config", f"mcp_servers.{name}.startup_timeout_sec={STARTUP_WAIT}"]
    return rewritten, names


def tool_log(root: Path, name: str) -> list[dict[str, Any]]:
    """Return the lines the relay of one tool program wrote."""
    path = root / f"tool-{name}.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def tool_processes(root: Path, names: list[str]) -> dict[str, list[int]]:
    """Return the relay process ids that started, by tool program."""
    return {name: [line["pid"] for line in tool_log(root, name) if line["kind"] == "start"] for name in names}


def pid_alive(pid: int) -> bool:
    """Return True while a process runs and is not a zombie."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def process_table() -> dict[int, tuple[int, int, str]]:
    """Return {pid: (parent pid, process group, start time)} of every live process that is not a zombie."""
    table = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        # After the name: state, parent pid, process group, ...; the start time is field 22 of stat(5).
        state, parent, group, started = fields[0], int(fields[1]), int(fields[2]), fields[19]
        if state != "Z":
            table[int(entry.name)] = (parent, group, started)
    return table


def process_group(group_id: int) -> set[tuple[int, str]]:
    """Return (pid, start time) of every live member of one process group.

    The start time tells a process from a later one that gets the same pid.
    """
    return {(pid, started) for pid, (_parent, group, started) in process_table().items() if group == group_id}


def process_tree(root_pid: int) -> set[tuple[int, str]]:
    """Return (pid, start time) of every live descendant of a running process."""
    table = process_table()
    found = set()
    pending = [root_pid]
    while pending:
        parent_pid = pending.pop()
        for pid, (parent, _group, _started) in table.items():
            if parent == parent_pid and pid not in found:
                found.add(pid)
                pending.append(pid)
    return {(pid, table[pid][2]) for pid in found}


def still_running(processes: set[tuple[int, str]]) -> set[tuple[int, str]]:
    """Return the processes of the set that still run as the same process."""
    table = process_table()
    return {(pid, started) for pid, started in processes if pid in table and table[pid][2] == started}


def end_processes(processes: set[tuple[int, str]], timeout: float = 5) -> None:
    """Wait for each process to end; stop it with SIGTERM, then SIGKILL, when it outlives the timeout."""
    for signal_number in (None, signal.SIGTERM, signal.SIGKILL):
        if signal_number is not None:
            for pid, _started in still_running(processes):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal_number)
        deadline = time.monotonic() + timeout
        while still_running(processes) and time.monotonic() < deadline:
            time.sleep(0.05)
        if not still_running(processes):
            return
    raise AssertionError(f"processes left after SIGKILL: {sorted(still_running(processes))}")


def tool_calls(root: Path, names: list[str]) -> list[tuple[str, dict[str, Any]]]:
    """Return (server name, params) of every tools/call request Codex sent to a tool program."""
    calls = []
    for name in names:
        for line in tool_log(root, name):
            value = line.get("value")
            if line["kind"] == "in" and isinstance(value, dict) and value.get("method") == "tools/call":
                calls.append((name, value.get("params") or {}))
    return calls


# ---------------------------------------------------------------------------------------------------------------
# A JSON-RPC client for `codex app-server`
# ---------------------------------------------------------------------------------------------------------------

def accept_everything(method: str, _params: dict[str, Any]) -> dict[str, Any]:
    """Accept every request from Codex, in the form the worker's own session answers it (approvals.py)."""
    from approvals import TOOL_APPROVAL, decision_result

    return decision_result("tool" if method == TOOL_APPROVAL else "command", "allow")


class AppServer:
    """One `codex app-server` process with a reader that keeps every message.

    approve(method, params) answers a request from Codex; by default every approval is accepted.
    """

    def __init__(self, root: Path, model: ScriptedModel, extra_args: list[str] | None = None,
                 tool_args: list[str] | None = None, home: Path | None = None) -> None:
        self.home = home or root / "codex-home"
        self.home.mkdir(exist_ok=True)
        settings = {
            "model_provider": "fixture", "model_providers.fixture.name": "Fixture",
            "model_providers.fixture.base_url": model.base_url,
            "model_providers.fixture.wire_api": "responses",
            "model_providers.fixture.requires_openai_auth": False,
            "check_for_update_on_startup": False,
        }
        config = [part for key, value in settings.items() for part in ("-c", f"{key}={json.dumps(value)}")]
        self.stderr = (root / "stderr.log").open("a", encoding="utf-8")
        self.started_at = time.monotonic()
        self.proc = subprocess.Popen(
            [CODEX, "app-server", *config, *(tool_args or []), *(extra_args or [])],
            cwd=root / "workspace", env={**os.environ, "CODEX_HOME": str(self.home)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
            text=True, bufsize=1, start_new_session=True)
        self.messages: list[dict[str, Any]] = []
        self.changed = threading.Condition()
        self.responses: dict[int, queue.Queue] = {}
        self.next_id = 0
        self.write_lock = threading.Lock()
        self.requests_seen: list[tuple[str, dict[str, Any]]] = []
        self.approve: Callable[[str, dict[str, Any]], dict[str, Any]] = accept_everything
        threading.Thread(target=self.read, daemon=True).start()

    def read(self) -> None:
        """Keep each notification, route each response, and answer each request from Codex."""
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "id" in message and "method" in message:
                self.requests_seen.append((message["method"], message.get("params") or {}))
                self.send({"id": message["id"], "result": self.approve(message["method"], message.get("params") or {})})
            elif "id" in message:
                box = self.responses.get(message["id"])
                if box:
                    box.put(message)
            with self.changed:
                self.messages.append(message)
                self.changed.notify_all()

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC line."""
        with self.write_lock:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return the whole answer, a result or an error."""
        self.next_id += 1
        box: queue.Queue = queue.Queue()
        self.responses[self.next_id] = box
        self.send({"id": self.next_id, "method": method, "params": params or {}})
        return box.get(timeout=WAIT)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return its result; fail on an error answer."""
        answer = self.call(method, params)
        assert "error" not in answer, (method, answer)
        return answer["result"]

    def initialize(self) -> float:
        """Run the handshake; return the seconds from process start to its answer."""
        self.request("initialize", {"clientInfo": {"name": "live-proofs", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        elapsed = time.monotonic() - self.started_at
        self.send({"method": "initialized"})
        return elapsed

    def wait_for(self, test: Callable[[dict[str, Any]], bool], after: int = 0, timeout: float = WAIT) -> dict[str, Any]:
        """Wait for the first message at or after index `after` that passes `test`."""
        deadline = time.monotonic() + timeout
        with self.changed:
            while True:
                for message in self.messages[after:]:
                    if test(message):
                        return message
                left = deadline - time.monotonic()
                assert left > 0, f"timed out; last messages: {self.messages[-8:]}"
                self.changed.wait(left)

    def mark(self) -> int:
        """Return the index of the next message, for wait_for."""
        with self.changed:
            return len(self.messages)

    def notices(self, method: str, after: int = 0) -> list[dict[str, Any]]:
        """Return the notifications of one method at or after index `after`."""
        with self.changed:
            return [m for m in self.messages[after:] if m.get("method") == method and "id" not in m]

    def turn(self, thread_id: str, text: str, wait: bool = True, **settings: Any) -> dict[str, Any]:
        """Start one turn; with wait, return its turn/completed notice."""
        start = self.mark()
        turn = self.request("turn/start", {"threadId": thread_id, "input": [{"type": "text", "text": text}],
                                           **settings})["turn"]
        if not wait:
            return turn
        return self.wait_for(lambda m: m.get("method") == "turn/completed"
                             and (m.get("params") or {}).get("turn", {}).get("id") == turn["id"], start)

    def close(self) -> None:
        """Close the input, stop the process, and wait until each process it started has ended too.

        Codex starts child processes (the tool programs, and a git clone of its plugins under CODEX_HOME). A child
        can outlive the app-server and still write in the test's folder when tearDown removes it, which fails with
        "Directory not empty". The app-server runs in its own process group, so the children that leave its tree
        when it exits are still found. Calling close a second time does nothing more.
        """
        children = set()
        if self.proc.poll() is None:
            children = process_tree(self.proc.pid) | process_group(self.proc.pid)
        with contextlib.suppress(OSError, ValueError):
            self.proc.stdin.close()
        deadline = time.monotonic() + 5
        while self.proc.poll() is None and time.monotonic() < deadline:
            children |= process_tree(self.proc.pid)
            time.sleep(0.05)
        if self.proc.poll() is None:
            children |= process_tree(self.proc.pid)
            self.proc.kill()
        self.proc.wait(timeout=5)
        # The process group id is the app-server's pid (start_new_session). The kernel keeps that id in use while
        # the group has a member, so the group still names only Codex's children after the app-server is gone.
        end_processes(children | process_group(self.proc.pid))
        self.stderr.close()
        with contextlib.suppress(OSError, ValueError):
            self.proc.stdout.close()


def ready_servers(app: AppServer, after: int) -> dict[str, str]:
    """Return the latest startup status of each tool program since index `after`."""
    status = {}
    for notice in app.notices("mcpServer/startupStatus/updated", after):
        params = notice.get("params") or {}
        status[params.get("name")] = params.get("status")
    return status


def wait_ready(app: AppServer, names: list[str], after: int) -> float:
    """Wait until every named tool program reports ready since `after`; return the seconds it took."""
    begin = time.monotonic()
    app.wait_for(lambda _m: all(ready_servers(app, after).get(name) == "ready" for name in names), after)
    return time.monotonic() - begin


STAND_IN = """\
import os, subprocess, sys, time
from pathlib import Path

# Two writers that keep adding files under the stand-in's CODEX_HOME, as Codex's plugin clone does:
# one in a session of its own, still a child here, and one whose parent exits at once, so it leaves this tree.
home = Path(os.environ["CODEX_HOME"])
writer = ("import itertools, sys, time\\n"
          "for n in itertools.count():\\n"
          "    open(f'{sys.argv[1]}/{n}', 'w').close(); time.sleep(0.02)\\n")
(home / "own").mkdir()
(home / "orphan").mkdir()
own = subprocess.Popen([sys.executable, "-c", writer, str(home / "own")], start_new_session=True,
                       stdout=subprocess.DEVNULL)
launcher = subprocess.Popen([sys.executable, "-c",
                             "import subprocess, sys; "
                             "print(subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL).pid)",
                             sys.executable, "-c", writer, str(home / "orphan")], stdout=subprocess.PIPE, text=True)
orphan = int(launcher.communicate()[0])
(home / "pids").write_text(f"{own.pid} {orphan}")
sys.stdin.read()
"""


# A stdio tool server with two tools, for a chat that gets it from config.toml alone.
TWO_TOOLS = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    params, result = message.get("params") or {}, {}
    if message["method"] == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "rivet", "version": "1"}}
    elif message["method"] == "tools/list":
        result = {"tools": [{"name": name, "description": name, "inputSchema": {"type": "object", "properties": {}}}
                            for name in ("look", "change")]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class HostClient:
    """A client on the host's Unix socket. It speaks WebSocket, as the ChatGPT app's side of the host does."""

    def __init__(self, path: Path) -> None:
        import websocket

        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(WAIT)
        raw.connect(str(path))
        self.connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=WAIT)
        self.next_id = 0
        self.request("initialize", {"clientInfo": {"name": "live-proofs", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        self.connection.send(json.dumps({"method": "initialized"}))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its result; fail on an error answer."""
        self.next_id += 1
        self.connection.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            answer = json.loads(self.connection.recv())
            if answer.get("id") == self.next_id and "method" not in answer:
                assert "error" not in answer, (method, answer)
                return answer["result"]
        raise AssertionError(f"no answer to {method}")


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class RemoteControlCommands(unittest.TestCase):
    """`codex remote-control start|pair|stop` in an empty home: no account, and no Home Assistant name.

    Without an account the host runs and answers on its socket, but it cannot reach the ChatGPT service.
    """

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "codex-home"
        state = self.home / "app-server-daemon"
        state.mkdir(parents=True, mode=0o700)
        # Codex's updater is a second process that stays after `stop`. Off, as the app wants it: a new Codex comes
        # with a new image.
        (state / "settings.json").write_text(json.dumps({"updater": {"autoUpdateEnabled": False}}), encoding="utf-8")
        self.socket = self.home / "app-server-control" / "app-server-control.sock"
        # Runs before the folder goes, also after a failed test.
        self.addCleanup(lambda: end_processes(self.processes(), timeout=0))

    def processes(self, word: str = "") -> set[tuple[int, str]]:
        """Return (pid, start time) of every live process that names this test's folder, and the word when given."""
        table, found = process_table(), set()
        for pid, (_parent, _group, started) in table.items():
            with contextlib.suppress(OSError):
                line = Path(f"/proc/{pid}/cmdline").read_bytes()
                if str(self.root).encode() in line and word.encode() in line:
                    found.add((pid, started))
        return found

    def codex(self, *arguments: str) -> tuple[int, dict[str, Any] | None]:
        """Run one command; return its exit code and its one JSON object, or None when it printed nothing."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        done = subprocess.run([CODEX, *arguments], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90, check=False)
        self.errors = "\n".join(line for line in done.stderr.splitlines() if not line.startswith("{"))
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else None

    def start(self) -> None:
        """Start the host. Exit code 1 says that it is not connected, not that it does not run: ask `version`."""
        code, answer = self.codex("remote-control", "start", "--json")
        if code == 0:
            self.assertLessEqual({"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}, set(answer))
            self.assertIn(answer["status"], ("connecting", "errored"))
        else:
            self.assertEqual((code, answer), (1, None), self.errors)
        self.assertEqual(self.version(), "running", self.errors)

    def version(self) -> str:
        """Return `running`, or `down` for the exit code 1 with nothing on stdout that means no host."""
        started_errors = getattr(self, "errors", "")
        code, answer = self.codex("app-server", "daemon", "version")
        if code == 0:
            self.assertEqual((answer["status"], answer["appServerVersion"]), ("running", PINNED_VERSION))
            return "running"
        self.assertEqual((code, answer), (1, None), self.errors)
        self.errors = f"{started_errors}\n{self.errors}"
        return "down"

    def test_start_pair_and_stop_answer_what_the_worker_reads(self) -> None:
        start, pair, stop = (("remote-control", name, "--json") for name in ("start", "pair", "stop"))
        version = ("app-server", "daemon", "version")
        common = {"status", "managedCodexPath", "socketPath", "cliVersion"}
        ready = {"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}
        # Exit code 1 of `start` does not say whether the host runs, so `version` follows each one.
        started = {(0, "connecting"), (0, "errored"), (1, None)}
        # Each row: the command, each (exit code, status) it may give, the fields of its JSON object, and what the
        # worker uses. The status is None when stdout is empty.
        steps = (
            (version, {(1, None)}, set(), "exit code: no host"),
            (stop, {(0, "notRunning")}, common, "exit code: no host is left"),
            (start, started, ready, "status and serverName, with exit code 0 only"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (start, started, ready, "the same; the running host stays"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (pair, {(1, None)}, set(), "exit code: no account, so no code"),
            (stop, {(0, "stopped")}, common, "exit code: no host is left"),
            (version, {(1, None)}, set(), "exit code: no host"),
        )
        hosts: set[tuple[int, str]] = set()
        said = ""
        for number, (command, outcomes, fields, use) in enumerate(steps, 1):
            code, answer = self.codex(*command)
            said += f"\n{number}. {' '.join(command)} ({use}): {code} {self.errors}"
            self.assertIn((code, None if answer is None else answer["status"]), outcomes, said)
            self.assertLessEqual(fields if code == 0 else set(), set(answer or {}), said)
            if command != version:
                continue
            # Codex also starts `git` for its plugin list, so count only the host and its updater.
            found = self.processes("app-server")
            self.assertEqual(len(found), 1 if code == 0 else 0, f"one host and no updater, or nothing{said}")
            if code == 0:
                self.assertEqual(answer["appServerVersion"], PINNED_VERSION)
                self.assertEqual(stat.S_IMODE(self.socket.parent.stat().st_mode), 0o700)
                self.assertEqual(found, hosts or found, f"a second start leaves the running host alone{said}")
            hosts = found

    def test_start_works_after_the_host_was_killed(self) -> None:
        self.start()
        [(host, _started)] = self.processes("app-server")
        os.kill(host, signal.SIGKILL)
        end_processes(self.processes())
        records = [path.read_text(encoding="utf-8") for path in (self.home / "app-server-daemon").glob("*.pid")]
        self.assertTrue(any(re.search(rf'"pid":\s*{host}\b', record) for record in records),
                        "the killed host's process number is still on file")
        # A new container has an empty /tmp, where the socket itself is; the link to it is in the kept folder.
        self.socket.resolve().unlink(missing_ok=True)
        self.assertTrue(self.socket.is_symlink())
        self.assertEqual(self.version(), "down")
        self.start()

    def test_a_chat_gets_its_tools_folders_and_sandbox_from_the_app(self) -> None:
        tool = self.root / "two_tools.py"
        tool.write_text(TWO_TOOLS, encoding="utf-8")
        extra = self.root / "extra"
        extra.mkdir()
        (self.home / "config.toml").write_text(textwrap.dedent(f"""\
            sandbox_mode = "workspace-write"
            [sandbox_workspace_write]
            writable_roots = ["{extra}"]
            [mcp_servers.rivet]
            command = "{sys.executable}"
            args = ["{tool}"]
            required = false
            [mcp_servers.rivet.tools.look]
            approval_mode = "approve"
            [mcp_servers.rivet.tools.change]
            approval_mode = "prompt"
            """), encoding="utf-8")
        self.start()
        client = HostClient(self.socket)
        self.addCleanup(client.connection.close)
        chat = client.request("thread/start", {"cwd": str(self.root)})
        self.assertIn(str(extra), chat["sandbox"]["writableRoots"])
        servers = client.request("mcpServerStatus/list", {"threadId": chat["thread"]["id"]})["data"]
        self.assertEqual([(server["name"], set(server["tools"])) for server in servers],
                         [("rivet", {"look", "change"})])
        self.assertEqual(client.request("remoteControl/status/read", {})["serverName"], socket.gethostname())
        # The programs between the host and a running command show which bwrap started it.
        with ThreadPoolExecutor(1) as pool:
            command = pool.submit(client.request, "command/exec",
                                  {"command": ["sleep", "3"], "cwd": str(extra)})
            programs: set[str] = set()
            while not command.done():
                for pid, _started in {found for host, _ in self.processes() for found in process_tree(host)}:
                    with contextlib.suppress(OSError):
                        programs.add(os.readlink(f"/proc/{pid}/exe"))
                time.sleep(0.1)
            self.assertEqual(command.result()["exitCode"], 0, command.result())
        self.assertEqual({name for name in programs if "bwrap" in name}, {"/opt/codex-sandbox/bwrap.exec"})


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class SandboxGitIdentity(unittest.TestCase):
    def test_git_resolves_worker_and_repository_identities_in_the_sandbox(self) -> None:
        import server

        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as folder:
            root = Path(folder)
            home = root / "data" / "codex-home"
            home.mkdir(parents=True)
            with (patch.multiple(server, DATA_ROOT=home.parent, CODEX_HOME=home),
                  patch.object(server, "read_options", return_value={})):
                server.write_git_identity_defaults({})
                env = server.codex_env()
            checkout = root / "checkout"
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            # Git reports the identities it would put on a commit. This works with read-only .git metadata.
            for identity in ("ChatGPT Codex <noreply@openai.com>", "Example Project <project@example.invalid>"):
                if identity.startswith("Example"):
                    subprocess.run(["git", "config", "user.name", "Example Project"], cwd=checkout, check=True)
                    subprocess.run(["git", "config", "user.email", "project@example.invalid"], cwd=checkout, check=True)
                result = subprocess.run(
                    [CODEX, "sandbox", "--config", 'sandbox_mode="read-only"', "--", "sh", "-ec",
                     "git var GIT_AUTHOR_IDENT && git var GIT_COMMITTER_IDENT"],
                    cwd=checkout, env=env, text=True, capture_output=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                identities = [line.rsplit(" ", 2)[0] for line in result.stdout.splitlines()]
                self.assertEqual(identities, [identity, identity])


class NetworkNamespaceProbe(unittest.TestCase):
    """The probe gives a reason only when Bubblewrap ran and failed, and never in the container job."""

    def probe(self, script: str | None, required: str = "") -> str:
        """Run the probe with a stand-in bwrap that holds `script`, or with none."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "bwrap"
            if script is not None:
                program.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
                program.chmod(0o755)
            with (patch.dict(os.environ, {"PATH": folder, "HA_TEST_REQUIRE_CODEX": required}),
                  patch.dict(globals(), {"CODEX": f"{folder}/bin/codex"})):
                return no_network_namespace()

    def test_only_a_failed_bubblewrap_gives_a_reason(self) -> None:
        refused = "echo 'bwrap: loopback: Failed to create NETLINK_ROUTE socket' >&2; exit 1"
        self.assertIn("NETLINK_ROUTE", self.probe(refused))
        self.assertEqual(self.probe(refused, required="1"), "")
        self.assertEqual(self.probe("exit 0"), "")
        self.assertEqual(self.probe(None), "")


class CloseWaitsForChildren(unittest.TestCase):
    """AppServer.close ends what the app-server started, so tearDown can remove the folder.

    A stand-in for the codex binary starts two writers and exits when its input closes; no Codex is needed.
    """

    def test_close_ends_the_children_before_the_folder_goes(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="ha-live-proofs-close-")
        root = Path(temporary.name)
        (root / "workspace").mkdir()
        program = root / "codex"
        program.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
        program.chmod(0o755)
        model = type("Model", (), {"base_url": "http://127.0.0.1:9/v1"})()
        # The stand-in's writers never end on their own, so close always waits out the first grace period of
        # end_processes (5 s by default) before it sends SIGTERM. Give that period 0.3 s here.
        real_end_processes = end_processes

        def quick_end_processes(processes: set[tuple[int, str]]) -> None:
            real_end_processes(processes, timeout=0.3)

        # The patch stays on until the test ends, because close runs after the constructor.
        patcher = patch.dict(globals(), {"CODEX": str(program), "end_processes": quick_end_processes})
        patcher.start()
        self.addCleanup(patcher.stop)
        app = AppServer(root, model)
        pids = root / "codex-home" / "pids"
        deadline = time.monotonic() + WAIT
        while not pids.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        writers = [int(pid) for pid in pids.read_text().split()]
        self.assertTrue(all(pid_alive(pid) for pid in writers), writers)
        app.close()
        self.assertFalse([pid for pid in writers if pid_alive(pid)], "a child of the app-server outlived close")
        app.close()
        temporary.cleanup()
        self.assertFalse(root.exists())


THREAD = {"cwd": None, "sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "user",
          "model": MODEL}


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    """Run the proofs of test_live_proofs_more.py too when unittest loads this file and not that one.

    The Verification checks container job names this file only, and `discover -p test_live_proofs.py` finds this
    file only. Discovery with a pattern that also fits the other file finds it itself, so nothing is added then.
    pytest does not call this. So no test runs twice. Name this file alone with unittest, never both files: the
    proofs of the other one would run twice.
    """
    if pattern is not None and fnmatch.fnmatch("test_live_proofs_more.py", pattern):
        return tests
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_live_proofs_more

    tests.addTests(loader.loadTestsFromModule(test_live_proofs_more))
    return tests


if __name__ == "__main__":
    unittest.main(verbosity=2)
