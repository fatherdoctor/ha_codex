"""Live two-client proof using a local app-server socket and a scripted model.

Run with HA_TEST_CODEX and pytest -s to see the results for the pull request.
ChatGPT app behavior stays [not seen] until the owner's test.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))  # unittest in the built image does not add this folder
from test_live_proofs import (
    CODEX, MODEL, NO_NETWORK_NAMESPACE, WAIT, ScriptedModel, allow_local_sockets,
    end_processes, needs_cli, pid_alive, process_group, process_tree, tool_processes,
    worker_app_server_args,
)
from approvals import COMMAND_APPROVAL, decision_result


class SocketClient:
    """Capture each frame without automatically answering server requests."""

    def __init__(self, path: Path, name: str) -> None:
        import websocket

        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(WAIT)
        raw.connect(str(path))
        self.connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=WAIT)
        raw.settimeout(None)  # the reader blocks for frames; a closed connection ends it
        self.name = name
        self.frames: list[dict[str, Any]] = []
        self.changed = threading.Condition()
        self.next_id = 0
        self.write_lock = threading.Lock()
        threading.Thread(target=self.read, daemon=True, name=f"two-clients-{name}").start()
        try:
            self.request("initialize", {"clientInfo": {"name": name, "version": "1"},
                                        "capabilities": {"experimentalApi": True}})
            self.send({"method": "initialized"})
        except Exception:
            with contextlib.suppress(Exception):
                self.connection.close()
            raise

    def read(self) -> None:
        """Keep every frame until the connection closes."""
        import websocket

        while True:
            try:
                received = self.connection.recv()
                if not received:
                    return
            except (websocket.WebSocketException, OSError):
                return
            try:
                message = json.loads(received)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            with self.changed:
                self.frames.append(message)
                self.changed.notify_all()

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message."""
        with self.write_lock:
            self.connection.send(json.dumps(message))

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return its whole answer, which holds a `result` or an `error`."""
        with self.changed:
            self.next_id += 1
            wanted = self.next_id
        self.send({"id": wanted, "method": method, "params": params or {}})
        deadline = time.monotonic() + WAIT
        with self.changed:
            while True:
                for frame in self.frames:
                    if frame.get("id") == wanted and "method" not in frame:
                        return frame
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no answer to {method} from {self.name}")
                self.changed.wait(left)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return its result; fail on an error answer."""
        answer = self.call(method, params)
        assert "error" not in answer, (method, answer)
        return answer["result"]

    def mark(self) -> int:
        """Return the index of the next frame, for saw."""
        with self.changed:
            return len(self.frames)

    def saw(self, test: Callable[[dict[str, Any]], bool], after: int = 0,
            timeout: float = WAIT) -> dict[str, Any] | None:
        """Wait for the first frame at or after `after` that passes `test`; None when none comes in time."""
        deadline = time.monotonic() + timeout
        with self.changed:
            while True:
                for frame in self.frames[after:]:
                    if test(frame):
                        return frame
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.changed.wait(left)

    def start_turn(self, thread_id: str, text: str, **settings: Any) -> dict[str, Any]:
        """Start one turn and return its turn object; an error answer raises with the host's words."""
        answer = self.call("turn/start", {"threadId": thread_id,
                                          "input": [{"type": "text", "text": text}], **settings})
        if "error" in answer:
            raise AssertionError(f"turn/start was refused: {answer['error'].get('message') or answer['error']}")
        return answer["result"]["turn"]

    def turn_done(self, turn_id: str, timeout: float = WAIT) -> dict[str, Any] | None:
        """Return this client's turn/completed for one turn, or None when it does not come in time."""
        return self.saw(lambda m: "id" not in m and m.get("method") == "turn/completed"
                        and (m.get("params") or {}).get("turn", {}).get("id") == turn_id, timeout=timeout)

def wait_until(check, description, timeout=WAIT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(description)


def event(method, thread, turn=None):
    def matches(frame):
        params = frame.get("params", {})
        return (frame.get("method") == method and params.get("threadId") == thread
                and (turn is None or params.get("turnId") == turn))
    return matches


def receive_text(client, thread, turn, kind, expected, timeout=2):
    matches = event("item/completed", thread, turn)

    def has_text(frame):
        if not matches(frame):
            return False
        item = frame["params"]["item"]
        if item["type"] != kind:
            return False
        return (item["text"] == expected if kind == "agentMessage"
                else any(part.get("text") == expected for part in item["content"]))

    return client.saw(has_text, timeout=timeout) is not None


@unittest.skipUnless(importlib.util.find_spec("websocket"), "websocket-client is required")
@needs_cli
class TwoClientsOneHost(unittest.TestCase):
    def test_two_clients_of_one_host_share_one_chat(self):
        allow_local_sockets()
        temporary = tempfile.TemporaryDirectory(prefix="two-clients-", dir=Path.cwd())
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        workspace = root / "workspace"
        workspace.mkdir()
        (root / "codex-home").mkdir()
        model = ScriptedModel()
        self.addCleanup(model.close)
        args, names = worker_app_server_args(root)
        required = set(names) - {"codex_github"}
        socket_dir = root / "rpc"
        socket_dir.mkdir(mode=0o700)
        path = socket_dir / "host.sock"
        scratch = root / "scratch"
        scratch.mkdir()
        env = {"HOME": str(root), "CODEX_HOME": str(root / "codex-home"),
               "TMPDIR": str(scratch), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        if os.environ.get("HA_TEST_RELAY_NAMESPACE") == "1":
            env["HA_TEST_RELAY_NAMESPACE"] = "1"
        with (root / "host.log").open("wb") as log:
            host = subprocess.Popen(
                [CODEX, "app-server", "--listen", f"unix://{path}", *args,
                 "-c", 'model_provider="fixture"',
                 "-c", 'model_providers.fixture.name="Fixture"',
                 "-c", f"model_providers.fixture.base_url={json.dumps(model.base_url)}",
                 "-c", 'model_providers.fixture.wire_api="responses"',
                 "-c", 'model_providers.fixture.requires_openai_auth=false',
                 "-c", "thread_unload_delay_secs=0"],
                cwd=workspace, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                env=env,
                start_new_session=True,
            )

        def stop_host():
            end_processes(process_group(host.pid) | process_tree(host.pid))
            host.wait(timeout=5)

        self.addCleanup(stop_host)
        wait_until(lambda: path.exists() or host.poll() is not None, "host did not create its socket")
        assert host.poll() is None, (root / "host.log").read_text()
        a, b = [self.connect(path, name) for name in ("client-a", "client-b")]
        cwd = {"cwd": str(workspace)}
        opened = a.request("thread/start", {**cwd, "model": MODEL, "sandbox": "workspace-write",
                                            "approvalPolicy": "on-request", "approvalsReviewer": "user"})
        thread = opened["thread"]["id"]
        scope = {"threadId": thread}
        print("\nHost: pinned codex app-server on a Unix socket, with the page tool programs and a local fake model.")
        self.addCleanup(print, "ChatGPT app behavior: [not seen] (owner's test required).")

        def run(client, script, **settings):
            return client.start_turn(thread, f"[script:{script}]", **settings)["id"]

        def finish(client, turn):
            done = client.turn_done(turn)
            assert done and done["params"]["turn"]["status"] == "completed", done

        def tools_ready(client, after):
            ready = set()

            def update(frame):
                if (frame.get("method") == "mcpServer/startupStatus/updated"
                        and frame["params"].get("threadId", thread) == thread):
                    params = frame["params"]
                    if params["status"] == "ready":
                        ready.add(params["name"])
                return ready >= required

            if client.saw(update, after=after):
                return
            raise AssertionError(f"tool programs did not report ready: {required - ready}")

        # A first turn creates the saved chat before B resumes it.
        model.scripts["initial"] = [{"final": "Chat opened"}]
        finish(a, run(a, "initial"))
        assert b.request("thread/resume", {**cwd, **scope})["thread"]["id"] == thread
        for sender, receiver, script, reply in (
            (a, b, "from-a", "Reply for A"),
            (b, a, "from-b", "Reply for B"),
        ):
            model.scripts[script] = [{"final": reply}]
            turn = run(sender, script)
            finish(sender, turn)
            sent = receive_text(sender, thread, turn, "userMessage", f"[script:{script}]")
            answered = receive_text(sender, thread, turn, "agentMessage", reply)
            assert sent and answered, "sending client did not see its own exchange"
            message = receive_text(receiver, thread, turn, "userMessage", f"[script:{script}]")
            answer = receive_text(receiver, thread, turn, "agentMessage", reply)
            print(f"Shared chat {sender.name} to {receiver.name}: message={message}, answer={answer}.")

        # Keep the request pending while checking B. Only A sends a decision.
        model.scripts["approval"] = [
            {"shell": "printf approved", "sandbox_permissions": "require_escalated",
             "justification": "Print the approval proof marker"},
            {"final": "Approval complete"},
        ]
        turn = run(a, "approval")
        question = event(COMMAND_APPROVAL, thread, turn)
        asked_a = a.saw(question)
        assert asked_a is not None, "A did not receive its approval request"
        item_id = asked_a["params"]["itemId"]
        asked_b = b.saw(lambda frame: question(frame) and frame["params"]["itemId"] == item_id, timeout=2)
        mark = b.mark()
        a.send({"id": asked_a["id"], "result": decision_result("command", "allow")})
        finish(a, turn)
        resolved = b.saw(
            lambda frame: event("serverRequest/resolved", thread)(frame)
            and frame["params"].get("requestId") == (asked_b or asked_a)["id"],
            after=mark, timeout=2,
        )
        def approved_command(frame):
            return (event("item/completed", thread, turn)(frame)
                    and frame["params"]["item"]["id"] == item_id)

        executed = a.saw(approved_command)
        assert executed and executed["params"]["item"]["exitCode"] == 0, executed
        command_done = b.saw(approved_command, after=mark, timeout=2)
        print(f"Approval: A received the question, B received it={asked_b is not None}, "
              f"B received a resolution={resolved is not None}, B saw the command finish={command_done is not None}.")

        if NO_NETWORK_NAMESPACE:
            print(f"Mode: [not seen] ({NO_NETWORK_NAMESPACE}).")
            print(f"codex-bwrap: [not seen] ({NO_NETWORK_NAMESPACE}).")
        else:
            probes = []
            for client, script, settings in (
                (a, "baseline", {}),
                (a, "read-only", {"sandboxPolicy": {"type": "readOnly", "networkAccess": False}}),
                (b, "next", {}),
            ):
                target = workspace / script
                model.scripts[script] = [{"shell": f"printf ran; printf wrote > {target.name}"},
                                         {"final": "Write probe complete"}]
                turn = run(client, script, **settings)
                finish(client, turn)
                execution = client.saw(lambda frame: event("item/completed", thread, turn)(frame)
                                       and frame["params"]["item"]["type"] == "commandExecution")
                # A blocked command can report only the sandbox's refusal; the file proves what each later turn may do.
                assert execution, "the write probe did not run"
                if script == "baseline":
                    assert "ran" in execution["params"]["item"]["aggregatedOutput"], execution
                probes.append(target.exists())
            assert probes[:2] == [True, False], probes
            print(f"Mode: A's default allowed writing and A's read-only turn blocked it. "
                  f"B's next turn allowed writing={probes[2]}.")
            self.check_wrapper(b, host.pid, cwd)

        release = threading.Event()
        model.scripts["held"] = [{"hold": release}, {"final": "Held reply"}]
        model.scripts["overlap"] = [{"final": "Overlap reply"}]
        first = run(a, "held")
        wait_until(lambda: model.requests_for("held"), "A's turn did not reach the model")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(b.call, "turn/start",
                                  {**scope, "input": [{"type": "text", "text": "[script:overlap]"}]})
            try:
                pending.result(timeout=2)
                responded_while_held = True
            except TimeoutError:
                responded_while_held = False
            finally:
                release.set()
            result = pending.result()
        finish(a, first)
        if "error" in result:
            print(f"Overlap: B's turn/start was refused (RPC {result['error']['code']}).")
        else:
            second = result["result"]["turn"]["id"]
            finish(b, second)
            assert model.requests_for("overlap"), "accepted input did not reach the model"
            if second == first:
                outcome = "joined A's turn"
            else:
                outcome = "ran in a separate turn"
            print(f"Overlap: B's message {outcome}. The RPC answered while A was held={responded_while_held}.")

        running = tool_processes(root, sorted(required))
        assert all(running.values()), running
        b.request("thread/unsubscribe", scope)
        mark = a.mark()
        start = time.monotonic()
        a.request("thread/unsubscribe", scope)
        closed = a.saw(event("thread/closed", thread), after=mark)
        assert closed is not None, "final unsubscribe did not produce thread/closed"
        wait_until(lambda: not any(pid_alive(pid) for pids in running.values() for pid in pids),
                   "tool programs survived unload")
        unloaded = time.monotonic()
        mark = a.mark()
        assert a.request("thread/resume", {**cwd, **scope})["thread"]["id"] == thread
        tools_ready(a, mark)
        print(f"Timing: unload {unloaded - start:.2f} s through tool shutdown, "
              f"reload {time.monotonic() - unloaded:.2f} s through required tool readiness (zero unload delay).")

    def connect(self, path, name):
        client = SocketClient(path, name)
        self.addCleanup(client.connection.close)
        return client

    def check_wrapper(self, client, host_pid, cwd):
        wrapper = Path("/opt/codex-sandbox/bwrap")
        if not wrapper.is_file():
            print("codex-bwrap: [not seen] (image wrapper unavailable).")
            return
        assert shutil.which("bwrap") == str(wrapper), "image wrapper is outside the test's bwrap search path"
        with ThreadPoolExecutor(max_workers=1) as pool:
            command = pool.submit(client.request, "command/exec", {**cwd, "command": ["sleep", "3"]})
            programs = set()
            while not command.done():
                for pid, _ in process_tree(host_pid):
                    with contextlib.suppress(OSError):
                        programs.add(os.readlink(f"/proc/{pid}/exe"))
                time.sleep(0.05)
            assert command.result()["exitCode"] == 0
        assert str(wrapper.with_name("bwrap.real")) in programs, programs
        print("codex-bwrap: B's command ran with the image's bwrap.real in the host process tree.")
