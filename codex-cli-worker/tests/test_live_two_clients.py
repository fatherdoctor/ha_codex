"""Whether two clients of one Codex host can share one chat: a live proof with a fake model and no account.

The card: a user wants one chat on the page and on the phone. This test starts the host — `codex remote-control
start`, which is `codex app-server` on its own control socket, started by hand with the codex binary in
HA_TEST_CODEX (the image's own when that is what runs the test) in place of the built image's app; the test
prints which binary it used — and connects two clients to its socket, speaking WebSocket as the ChatGPT app's
side does (test_live_proofs_more.HostClient). One test answers the card's six questions, each answer one
printed line for the pull request; what the test could not see says [not seen]:

1. Both open one chat; client A sends a message. Does B get the message and the answer? Then the other way round.
2. A turn asks for permission. Do both get the question? A answers: does B learn that it is settled?
3. A sends a turn in another mode. Which mode does B's next turn have?
4. A message during the other side's turn: does it join, wait or get refused?
5. Do commands still go through our sandbox (codex-bwrap)? Only in the built image; elsewhere [not seen].
6. How many seconds does unload and load take, with the page's tool programs?

The model is test_live_proofs.ScriptedModel, a local HTTP stand-in on 127.0.0.1, so no account is needed; the
host's own connection to the ChatGPT service then fails without an account, as RemoteControlCommands records.
The page's tool programs run as they run for a page chat (server.build_app_server_args, behind the relay of
test_live_proofs.worker_app_server_args); their sockets do not exist here, so a tool call returns an error to
Codex, and this proof reads only what the host sends. The host's config.toml carries the fake model, the page's
tool programs, the chat's sandbox folder, and thread_unload_delay_secs = 0 for the unload timing.

The sandbox questions (3 and 5) answer [not seen] on a computer where Bubblewrap cannot make a network
namespace, the case test_live_proofs.needs_network_namespace skips on: there the sandbox cannot start, a
sandboxed command never runs, and a mode comparison read from two failed commands would say nothing.

A fake client is not the phone. How the ChatGPT app behaves stays [not seen] until the owner's test.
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_proofs import (
    CODEX,
    MODEL,
    NO_NETWORK_NAMESPACE,
    WAIT,
    ScriptedModel,
    accept_everything,
    allow_local_sockets,
    end_processes,
    needs_cli,
    process_table,
    process_tree,
    worker_app_server_args,
)

# The image's sandbox wrapper; a run without the image does not have it.
BWRAPPER = "/opt/codex-sandbox/bwrap"


def names_thread(message: dict[str, Any], thread_id: str) -> bool:
    """Return True when one notice or item names this thread."""
    params = message.get("params") or {}
    thread = params.get("thread")
    return params.get("threadId") == thread_id or (isinstance(thread, dict) and thread.get("id") == thread_id)


class SocketClient:
    """One client on the host's Unix socket, speaking WebSocket as the ChatGPT app's side does.

    Unlike test_live_proofs_more.HostClient, this one keeps every frame in a list and answers each request the
    host sends (an approval with the default accept), so a test reads what the second client receives while the
    first one works.
    """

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
        """Keep every frame, and answer each request the host sends with the worker's own accept."""
        import websocket

        while True:
            try:
                received = self.connection.recv()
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
            if "id" in message and "method" in message:
                try:
                    answer = {"id": message["id"],
                              "result": accept_everything(message["method"], message.get("params") or {})}
                except Exception:
                    answer = {"id": message["id"], "error": {"code": -32603, "message": "no answer"}}
                self.send(answer)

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

    def saw_chat_events(self, thread_id: str, after: int, timeout: float = 3.0) -> list[str]:
        """Wait a moment for the thread's turn and item notices, then return the methods seen at or after `after`."""
        def is_chat_notice(message: dict[str, Any]) -> bool:
            return ("id" not in message and str(message.get("method", "")).startswith(("turn/", "item/"))
                    and names_thread(message, thread_id))

        self.saw(is_chat_notice, after=after, timeout=timeout)
        with self.changed:
            return sorted({str(message.get("method")) for message in self.frames[after:]
                           if is_chat_notice(message)})


@unittest.skipUnless(importlib.util.find_spec("websocket") is not None, "websocket-client is not installed")
@needs_cli
class TwoClientsOneHost(unittest.TestCase):
    """The card's one test: two clients on one host's socket, six questions, each answer one printed line."""

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="ha-two-clients-", dir=cache)
        # resolve(): processes() matches the root in /proc/*/cmdline, and Codex's own paths are canonical, so a
        # link anywhere in the temp path would hide every host process from both scans (RemoteControlCommands).
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self.remove_root)
        self.home = self.root / "codex-home"
        state = self.home / "app-server-daemon"
        state.mkdir(parents=True, mode=0o700)
        # Codex's updater is a second process that stays after `stop`. Off, as the app wants it
        # (RemoteControlCommands).
        (state / "settings.json").write_text(json.dumps({"updater": {"autoUpdateEnabled": False}}), encoding="utf-8")
        control = self.home / "app-server-control"
        control.mkdir(mode=0o700, exist_ok=True)
        self.socket = control / "app-server-control.sock"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.model = ScriptedModel()
        self.addCleanup(self.model.close)
        self.tool_args, self.names = worker_app_server_args(self.root)
        self.clients: list[SocketClient] = []
        (self.home / "config.toml").write_text(self.config_text(), encoding="utf-8")

    def tearDown(self) -> None:
        for client in getattr(self, "clients", []):
            with contextlib.suppress(Exception):
                client.connection.close()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            self.codex("remote-control", "stop", "--json")
        end_processes(self.processes(), timeout=1)

    def config_text(self) -> str:
        """The host's config.toml: the fake model, the page's tool programs, and the chat's sandbox folder.

        A repeated key takes its later value, as a repeated --config argument does on the command line: the
        worker's arguments repeat approval_policy and approvals_reviewer, and append a longer startup_timeout_sec
        to each tool program. TOML refuses a duplicate key outright, so the lines merge into one setting each.
        """
        settings: dict[str, str] = {
            "check_for_update_on_startup": "false",
            "model_provider": '"fixture"',
            "model_providers.fixture.base_url": json.dumps(self.model.base_url),
            "model_providers.fixture.name": '"Fixture"',
            "model_providers.fixture.wire_api": '"responses"',
            "model_providers.fixture.requires_openai_auth": "false",
            "approval_policy": '"on-request"',
            "approvals_reviewer": '"user"',
            "sandbox_mode": '"workspace-write"',
            "sandbox_workspace_write.writable_roots": json.dumps([str(self.workspace)]),
            "thread_unload_delay_secs": "0",
        }
        # The worker's own tool arguments (test_live_proofs.worker_app_server_args), as config.toml lines.
        for index in range(0, len(self.tool_args) - 1, 2):
            flag, value = self.tool_args[index], self.tool_args[index + 1]
            assert flag == "--config", flag
            key, _, setting = value.partition("=")
            settings[key] = setting
        return "".join(f"{key} = {value}\n" for key, value in settings.items())

    def remove_root(self) -> None:
        """Remove the test folder; Codex's plugin clone can still write in it for a moment (LiveProofs)."""
        for attempt in range(10):
            try:
                self.temporary.cleanup()
                return
            except OSError:
                if attempt == 9:
                    break
                time.sleep(0.5)
        scratch = (self.root / "codex-home" / ".tmp").resolve()

        def ignore_scratch(function: Any, path: str, error: BaseException) -> None:
            """Remove everything except what Codex keeps writing in its own scratch folder."""
            here = Path(path).resolve()
            if here != scratch and scratch not in here.parents and here not in scratch.parents:
                raise error

        shutil.rmtree(self.root, onexc=ignore_scratch)

    def codex(self, *arguments: str) -> tuple[int, dict[str, Any] | None, str]:
        """Run one Codex command with the test's home; return its exit code, its JSON object (or None), its words."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"],
               "LANG": "C.UTF-8"}
        done = subprocess.run([CODEX, *arguments], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90, check=False)
        answer = json.loads(done.stdout) if done.stdout.strip() else None
        return done.returncode, answer, done.stderr

    def processes(self, word: str = "") -> set[tuple[int, str]]:
        """Return (pid, start time) of every live process that names this test's folder, and the word when given."""
        table, found = process_table(), set()
        for pid, (_parent, _group, started) in table.items():
            with contextlib.suppress(OSError):
                line = Path(f"/proc/{pid}/cmdline").read_bytes()
                if str(self.root).encode() in line and word.encode() in line:
                    found.add((pid, started))
        return found

    def start_host(self) -> None:
        """Start the host and wait until it answers on its socket.

        Exit code 1 of `start` says that it is not connected, not that it does not run: `version` decides
        (RemoteControlCommands). The host is `codex app-server` on its own control socket.
        """
        _code, _answer, errors = self.codex("remote-control", "start", "--json")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            code, answer, errors = self.codex("app-server", "daemon", "version")
            if code == 0 and (answer or {}).get("status") == "running":
                break
            time.sleep(0.5)
        else:
            self.fail(f"the host did not run after `remote-control start`: {errors}")
        deadline = time.monotonic() + 20
        while not self.socket.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.socket.exists(), f"the host left no socket at {self.socket}")

    def client(self, name: str) -> SocketClient:
        """Connect one client to the host's socket; keep it for tearDown."""
        client = SocketClient(self.socket, name)
        self.clients.append(client)
        return client

    def required_names(self) -> list[str]:
        """Return the tool programs the worker marks required (LiveProofs.required_names)."""
        return [name for name in self.names if name != "codex_github"]

    def wait_tools(self, client: SocketClient, thread_id: str, names: list[str],
                   timeout: float = 90.0) -> float | None:
        """Wait until every named tool program is listed with its tools for the chat; return the seconds, or None."""
        begin = time.monotonic()
        deadline = begin + timeout
        while time.monotonic() < deadline:
            try:
                data = client.request("mcpServerStatus/list", {"threadId": thread_id})["data"]
            except AssertionError:
                data = []
            if {server["name"] for server in data if server.get("tools")} >= set(names):
                return time.monotonic() - begin
            time.sleep(0.2)
        return None

    def test_two_clients_of_one_host_share_one_chat(self) -> None:
        """The card's six questions, each answer one printed line; the pull request carries the same lines."""
        self.start_host()
        image = Path(BWRAPPER).exists()
        used = "HA_TEST_CODEX" if os.environ.get("HA_TEST_CODEX") else "the image's own codex"
        print(f"\nWhere the host ran: `codex remote-control start` by hand, with the binary in {used}, so the host "
              "is `codex app-server` on its control socket and the built image's app stack was not used. The "
              f"image's sandbox wrapper codex-bwrap: {'present' if image else 'not part of this run'}.")

        client_a = self.client("client-a")
        client_b: SocketClient | None = None
        refused_b = ""
        try:
            client_b = self.client("client-b")
        except Exception as exc:
            refused_b = f"{type(exc).__name__}: {exc}"

        # The baseline the other live proofs hold: the chat opens and the page's tool programs list for it.
        thread_id = client_a.request("thread/start", {"cwd": str(self.workspace), "model": MODEL})["thread"]["id"]
        required = self.required_names()
        ready = self.wait_tools(client_a, thread_id, required)
        self.assertIsNotNone(ready, f"the required tool programs did not list for the chat: {required}")

        def record(question: str, run: Callable[[], str]) -> None:
            """Print one question's answer; an answer the test could not make prints [not seen] with its reason."""
            try:
                print(f"{question}: {run()}")
            except Exception as exc:
                print(f"{question}: [not seen] ({type(exc).__name__}: {exc})")

        def q1() -> str:
            self.model.scripts["q1a"] = [{"final": "answer from A"}]
            b_opened = False
            if client_b is None:
                opened = f"no, B never connected ({refused_b})"
            else:
                answer = client_b.call("thread/resume", {"threadId": thread_id, "cwd": str(self.workspace)})
                b_opened = "result" in answer
                opened = ("yes, A started it and B resumed the same chat" if b_opened else
                          f"no: B's resume was refused: {answer['error'].get('message')}")
            mark_b = client_b.mark() if client_b is not None else 0
            turn_a = client_a.start_turn(thread_id, "[script:q1a] message from A")
            done_a = client_a.turn_done(turn_a["id"])
            if not b_opened:
                a_to_b = "[not seen] (B never opened the chat)"
            else:
                b_events = client_b.saw_chat_events(thread_id, mark_b)
                a_to_b = (f"B saw {', '.join(b_events) or 'no notice'} of A's turn, "
                          f"{'including its end' if 'turn/completed' in b_events else 'without its end'}")
            if not b_opened:
                b_to_a = "[not seen] (B never opened the chat)"
            else:
                mark_a = client_a.mark()
                self.model.scripts["q1b"] = [{"final": "answer from B"}]
                turn_b = client_b.start_turn(thread_id, "[script:q1b] message from B")
                done_b = client_b.turn_done(turn_b["id"])
                a_events = client_a.saw_chat_events(thread_id, mark_a)
                b_to_a = (f"A saw {', '.join(a_events) or 'no notice'} of B's turn; B saw its own end: "
                          f"{'yes' if done_b else 'no'}")
            return (f"both open one chat: {opened}. A sends a message: A saw its turn's end: "
                    f"{'yes' if done_a else 'no'}; {a_to_b}. The other way round: {b_to_a}.")

        def q2() -> str:
            from approvals import COMMAND_APPROVAL

            target = self.workspace / "asked.txt"
            escalate = {"sandbox_permissions": "require_escalated", "justification": "Write one file the proof needs"}
            self.model.scripts["q2"] = [{"shell": f"printf q2 > {target}", **escalate},
                                        {"final": "asked and answered"}]
            mark_b = client_b.mark() if client_b is not None else 0
            turn = client_a.start_turn(thread_id, "[script:q2] run a command that asks")
            asked_a = client_a.saw(lambda m: m.get("method") == COMMAND_APPROVAL, timeout=10)
            done = client_a.turn_done(turn["id"])
            ran = target.exists()
            if client_b is None:
                b_part = f"; B: [not seen] (the second client never connected: {refused_b})"
            else:
                asked_b = client_b.saw(lambda m: m.get("method") == COMMAND_APPROVAL, after=mark_b, timeout=3)
                settled = client_b.saw(
                    lambda m: "id" not in m and m.get("method") == "item/completed"
                    and ((m.get("params") or {}).get("item") or {}).get("type") == "commandExecution"
                    and names_thread(m, thread_id), timeout=3)
                b_part = (f"; B got the question: {'yes' if asked_b else 'no'}; after the answer B saw the "
                          f"command run: {'yes' if settled else 'no'}")
            return (f"the question reached A: {'yes' if asked_a else 'no'} (a client answers a question it "
                    f"receives with the default accept); the command ran after the answer: "
                    f"{'yes' if ran else 'no'}; the turn completed: {'yes' if done else 'no'}{b_part}")

        def q3() -> str:
            if NO_NETWORK_NAMESPACE:
                return (f"[not seen] ({NO_NETWORK_NAMESPACE}); both turns run sandboxed commands, so with no "
                        f"namespace neither would have run at all")
            if client_b is None:
                return f"[not seen] (the second client never connected: {refused_b})"
            read_only = {"sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                         "approvalPolicy": "on-request", "approvalsReviewer": "user"}
            a_target, b_target = self.workspace / "mode-a.txt", self.workspace / "mode-b.txt"
            self.model.scripts["q3a"] = [{"shell": f"printf a > {a_target}"}, {"final": "read only turn"}]
            turn = client_a.start_turn(thread_id, "[script:q3a] a turn in another mode", **read_only)
            client_a.turn_done(turn["id"])
            a_wrote = a_target.exists()
            self.model.scripts["q3b"] = [{"shell": f"printf b > {b_target}"}, {"final": "B next"}]
            turn = client_b.start_turn(thread_id, "[script:q3b] B's next turn")
            client_b.turn_done(turn["id"])
            b_wrote = b_target.exists()
            phrase = ("wrote, so it ran in a mode that allows writing, not Read only" if b_wrote
                      else "could not write, like A's turn")
            return (f"A's turn in Read only wrote a file: {'yes' if a_wrote else 'no'}; "
                    f"B's next turn {phrase}")

        def q4() -> str:
            if client_b is None:
                return f"[not seen] (the second client never connected: {refused_b})"
            release = threading.Event()
            self.model.scripts["q4a"] = [{"hold": release}, {"final": "A late"}]
            self.model.scripts["q4b"] = [{"final": "B joined"}]
            turn_a = client_a.start_turn(thread_id, "[script:q4a] A holds the thread")
            deadline = time.monotonic() + WAIT
            while not self.model.requests_for("q4a") and time.monotonic() < deadline:
                time.sleep(0.05)
            box: list[Any] = []

            def ask_b() -> None:
                try:
                    box.append(client_b.request(
                        "turn/start", {"threadId": thread_id,
                                       "input": [{"type": "text", "text": "[script:q4b] B now"}]}))
                except Exception as exc:
                    box.append(exc)

            asker = threading.Thread(target=ask_b, daemon=True)
            asker.start()
            asker.join(10)
            waited = asker.is_alive()  # the turn was still blocked while A's turn held the thread
            release.set()
            client_a.turn_done(turn_a["id"])
            asker.join(15)  # a turn that waited for the thread may be answered once A's turn ended
            if asker.is_alive():
                fate = "waited: no answer to B's turn/start in 25 s [not seen]"
            elif isinstance(box[0], Exception):
                fate = f"was refused: {box[0]}"
            elif waited:
                fate = "waited for A's turn to end, then joined"
            else:
                fate = "joined at once: its turn/start returned while A's turn was still running"
            if box and not isinstance(box[0], Exception):
                done_b = client_b.turn_done(box[0]["turn"]["id"], timeout=15)
                fate += f"; B's turn completed: {'yes' if done_b else 'no [not seen]'}"
            return f"a message during A's turn {fate}"

        def q5() -> str:
            if not image:
                return "[not seen] — codex-bwrap ships in the built image only, and this run has no image"
            if NO_NETWORK_NAMESPACE:
                return (f"[not seen] ({NO_NETWORK_NAMESPACE}); command/exec runs sandboxed, so the command "
                        f"would not have run at all")
            with ThreadPoolExecutor(1) as pool:
                command = pool.submit(client_a.request, "command/exec",
                                      {"command": ["sleep", "3"], "cwd": str(self.workspace)})
                programs: set[str] = set()
                while not command.done():
                    for pid, _started in {found for host, _ in self.processes() for found in process_tree(host)}:
                        with contextlib.suppress(OSError):
                            programs.add(os.readlink(f"/proc/{pid}/exe"))
                    time.sleep(0.1)
                answer = command.result()
            through = ', '.join(sorted(name for name in programs if "bwrap" in name)) or 'no bwrap process seen'
            if answer["exitCode"] != 0:
                return (f"[not seen] (command/exec exited with code {answer['exitCode']}, so the command did not "
                        f"run to watch; through {through})")
            return f"a sandboxed command ran (exit code {answer['exitCode']}) through {through}"

        def q6() -> str:
            def thread_closed(message: dict[str, Any]) -> bool:
                return ("id" not in message and message.get("method") == "thread/closed"
                        and names_thread(message, thread_id))

            t0 = time.monotonic()
            answer = client_a.call("thread/unsubscribe", {"threadId": thread_id})
            if "error" in answer:
                return f"[not seen] (thread/unsubscribe was refused: {answer['error'].get('message')})"
            mark_b = client_b.mark() if client_b is not None else 0
            closed = client_a.saw(thread_closed, timeout=15)
            if closed is None and client_b is not None:
                closed = client_b.saw(thread_closed, after=mark_b, timeout=5)
            unload = f"{time.monotonic() - t0:.2f}" if closed else "[not seen] (no thread/closed)"
            t1 = time.monotonic()
            answer = client_a.call("thread/resume", {"threadId": thread_id, "cwd": str(self.workspace)})
            if "error" in answer:
                load = f"[not seen] (thread/resume was refused: {answer['error'].get('message')})"
            else:
                ready = self.wait_tools(client_a, thread_id, required, timeout=90)
                load = (f"{time.monotonic() - t1:.2f}" if ready is not None
                        else "[not seen] (the required tool programs did not list)")
            return (f"unload (thread/unsubscribe to thread/closed, thread_unload_delay_secs = 0): {unload} s; "
                    f"load (thread/resume to the required tool programs listed, {', '.join(required)}): "
                    f"{load} s")

        record("1. one chat, two clients", q1)
        record("2. a turn that asks for permission", q2)
        record("3. a turn in another mode", q3)
        record("4. a message during the other side's turn", q4)
        record("5. the sandbox of commands", q5)
        record("6. unload and load", q6)
        print("A fake client is not the phone: how the ChatGPT app behaves stays [not seen] until the owner's "
              "test.")


class RootIsResolved(unittest.TestCase):
    """setUp resolves the temporary folder.

    processes() matches the root string in /proc/*/cmdline, and Codex's own paths are canonical, so a link
    anywhere in the temp path would hide every host process from the q5 scan and from tearDown's backstop.
    RemoteControlCommands resolves its root for the same reason.
    """

    def test_the_root_has_no_link_in_its_path(self) -> None:
        """Build the fixture through a link and hold the root that comes out without one."""
        original = tempfile.TemporaryDirectory
        links: list[Path] = []

        def through_a_link(*args: Any, **kwargs: Any) -> Any:
            real = original(*args, **kwargs)
            link = Path(real.name).parent / (Path(real.name).name + "-link")
            link.symlink_to(real.name)
            links.append(link)

            class ThroughLink:
                """The temp folder's place, reached through a link; cleanup removes the folder and the link."""

                name = str(link)

                def cleanup(self) -> None:
                    real.cleanup()
                    link.unlink(missing_ok=True)

            return ThroughLink()

        with patch.object(tempfile, "TemporaryDirectory", through_a_link):
            case = TwoClientsOneHost("test_two_clients_of_one_host_share_one_chat")
            case.setUp()
            try:
                self.assertEqual(case.root, case.root.resolve())
                self.assertEqual(case.root, Path(links[0]).resolve())
            finally:
                case.tearDown()
                case.doCleanups()


if __name__ == "__main__":
    unittest.main(verbosity=2)