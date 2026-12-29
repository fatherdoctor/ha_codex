"""Proof: can two clients of one Codex host share one chat?

One `codex app-server` listens on a Unix socket, with the page's tool programs and a stand-in model, and two
clients connect to it. No account and no network. The run prints one line for each answer, with [not seen] for what
it could not see. It fails only when a step could not be made or a command left the app's sandbox; the other answers
are recorded, not required.

By hand: HA_TEST_CODEX=<pinned codex> pytest -s <this file>. That is the pinned app-server without the image, so the
answer about codex-bwrap is [not seen] there. The Verification checks container job runs this file in the built
image, through load_tests of test_live_proofs.py, whose list of sibling modules must also name
test_live_two_clients_more.py, or the moved half of the proof does not run in that job.

A stand-in client is not the phone: how the ChatGPT app behaves stays [not seen] until the owner's test.

The table of gaps the later cards depend on moved to test_live_two_clients_more.py; the host, the two clients and the
turns both halves share stay here, in TwoClientsShared, which holds no test method.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import queue
import socket
import sys
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_live_proofs_more as proofs  # as a module: its test classes must not run again from this file
from test_live_proofs import (
    NO_NETWORK_NAMESPACE,
    THREAD,
    WAIT,
    AppServer,
    needs_cli,
    pid_alive,
    process_tree,
    tool_processes,
    wait_ready,
)

SEEN_WAIT = 10  # seconds the other client gets to see something, before the answer is "no"
WRAPPER = Path("/opt/codex-sandbox/bwrap")  # codex-bwrap in the image; it starts bwrap.real beside it


class SocketClient(AppServer):
    """A client on the host's socket. It keeps every message and answers no request from Codex by itself."""

    def __init__(self, path: Path) -> None:
        import websocket

        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(WAIT)
        raw.connect(str(path))
        self.connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=WAIT)
        raw.settimeout(None)  # the reader waits for messages until the connection closes
        self.started_at = time.monotonic()
        self.messages: list[dict[str, Any]] = []
        self.changed = threading.Condition()
        self.responses: dict[int, queue.Queue] = {}
        self.next_id = 0
        self.write_lock = threading.Lock()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self) -> None:
        """Keep each message and route each response, until the connection closes."""
        with contextlib.suppress(Exception):
            while received := self.connection.recv():
                message = json.loads(received)
                if "id" in message and "method" not in message:
                    self.responses[message["id"]].put(message)
                with self.changed:
                    self.messages.append(message)
                    self.changed.notify_all()

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message."""
        with self.write_lock:
            self.connection.send(json.dumps(message))

    def close(self) -> None:
        """Close the connection; the host goes on."""
        with contextlib.suppress(Exception):
            self.connection.close()

    def saw(self, test: Callable[[dict[str, Any]], bool], timeout: float = SEEN_WAIT) -> dict[str, Any] | None:
        """Return the first message that passes `test`, or None when none comes in time."""
        with contextlib.suppress(AssertionError):
            return self.wait_for(test, timeout=timeout)
        return None

    def saw_item(self, turn: str, test: Callable[[dict[str, Any]], bool],
                 timeout: float = SEEN_WAIT) -> dict[str, Any] | None:
        """Return the first completed item of one turn that passes `test`, or None."""
        message = self.saw(lambda m: m.get("method") == "item/completed" and m["params"].get("turnId") == turn
                           and test(m["params"]["item"]), timeout)
        return message and message["params"]["item"]

    def ended(self, turn: str) -> str:
        """Wait for the end of one turn and return its status."""
        return self.wait_for(lambda m: m.get("method") == "turn/completed"
                             and m["params"]["turn"]["id"] == turn)["params"]["turn"]["status"]


def said(found: Any) -> str:
    """Write one observation; a "no" names its time limit."""
    return "yes" if found else f"no (not within {SEEN_WAIT} s)"


if os.environ.get("HA_TEST_REQUIRE_CODEX") == "1" and importlib.util.find_spec("websocket") is None:
    raise RuntimeError("The built-image two-client proof requires websocket-client")


class TwoClientsShared:
    """The host, the two clients and the turns both two-client proofs share. It holds no test method."""

    tearDown = proofs.LiveProofs.tearDown
    required_names = proofs.LiveProofs.required_names

    def setUp(self) -> None:
        proofs.LiveProofs.setUp(self)  # the folder, the stand-in model and the page's tool programs
        folder = self.root / "rpc"
        folder.mkdir(mode=0o700)
        path = folder / "host.sock"
        self.socket_path = path
        self.host = AppServer(self.root, self.model, ["--listen", f"unix://{path}",
                                                      "-c", "thread_unload_delay_secs=0"], self.tool_args)
        self.apps.append(self.host)
        try:
            self.until(lambda: path.exists() or self.host.proc.poll() is not None, "the host made no socket")
            self.assertIsNone(self.host.proc.poll(), (self.root / "stderr.log").read_text(encoding="utf-8"))
            for _number in range(2):
                self.apps.insert(0, SocketClient(path))  # in front: tearDown closes the clients before the host
                self.apps[0].initialize()
        except BaseException:
            self.tearDown()  # unittest does not call it after a failed setUp
            raise
        self.b, self.a = self.apps[:2]

    def until(self, check: Callable[[], Any], problem: str) -> None:
        """Wait until `check` holds; fail with `problem` when it does not in time."""
        deadline = time.monotonic() + WAIT
        while not check():
            self.assertLess(time.monotonic(), deadline, problem)
            time.sleep(0.05)

    def start(self, client: SocketClient, name: str, *steps: dict[str, Any], **settings: Any) -> str:
        """Start one turn that follows `steps` on the shared chat; return its id."""
        return self.start_on(client, self.chat, name, *steps, **settings)

    def start_on(self, client: SocketClient, chat: str, name: str, *steps: dict[str, Any], **settings: Any) -> str:
        """Start one turn that follows `steps` on one chat; return its id."""
        self.model.scripts[name] = list(steps)
        return client.turn(chat, f"[script:{name}]", wait=False, **settings)["id"]


@unittest.skipUnless(importlib.util.find_spec("websocket"), "websocket-client is required")
@needs_cli
class TwoClientsOneHost(TwoClientsShared, unittest.TestCase):
    def test_two_clients_of_one_host_share_one_chat(self) -> None:
        a, b = self.a, self.b
        image = "in the built image" if WRAPPER.is_file() else "without the built image"
        print(f"\nHost: the pinned codex app-server on a Unix socket, {image}.\nChatGPT app: [not seen].")
        opened = {"cwd": str(self.root / "workspace")}
        self.chat = a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        # Codex saves a chat at its first turn, and only a saved chat can be opened by the other client.
        self.assertEqual(a.ended(self.start(a, "first", {"final": "Chat opened"})), "completed")
        self.assertEqual(b.request("thread/resume", {**opened, "threadId": self.chat})["thread"]["id"], self.chat)
        self.messages_both_ways()
        self.permission_question()
        if NO_NETWORK_NAMESPACE:
            print(f"Mode of the next turn: [not seen] ({NO_NETWORK_NAMESPACE}).")
        else:
            self.mode_of_the_next_turn()
        if WRAPPER.is_file() or os.environ.get("HA_TEST_REQUIRE_CODEX") == "1":
            self.sandbox_of_a_command()
        else:
            print("codex-bwrap: [not seen] (it is only in the built image).")
        self.message_during_a_turn()
        self.unload_and_load(opened)

    def messages_both_ways(self) -> None:
        for way, sender, receiver in (("A to B", self.a, self.b), ("B to A", self.b, self.a)):
            name = way.replace(" ", "-")
            turn = self.start(sender, name, {"final": f"Reply {name}"})
            self.assertEqual(sender.ended(turn), "completed")
            message = receiver.saw_item(turn, lambda item: item["type"] == "userMessage"
                                        and f"[script:{name}]" in json.dumps(item["content"]))
            answer = receiver.saw_item(turn, lambda item: item["type"] == "agentMessage"
                                       and item["text"] == f"Reply {name}")
            print(f"Shared chat, {way}: the other client gets the message: {said(message)}; "
                  f"the answer: {said(answer)}.")

    def permission_question(self) -> None:
        from approvals import COMMAND_APPROVAL, decision_result

        a, b = self.a, self.b
        turn = self.start(a, "permission", {"shell": "printf approved", "sandbox_permissions": "require_escalated",
                                            "justification": "Print one word"}, {"final": "Allowed"})

        def question(message: dict[str, Any]) -> bool:
            return message.get("method") == COMMAND_APPROVAL and message["params"].get("turnId") == turn

        asked_a, asked_b = a.saw(question, WAIT), b.saw(question)
        self.assertIsNotNone(asked_a, "the client that started the turn got no question")
        a.send({"id": asked_a["id"], "result": decision_result("command", "allow")})
        self.assertEqual(a.ended(turn), "completed")

        def command(item: dict[str, Any]) -> bool:
            return item["id"] == asked_a["params"]["itemId"]

        self.assertEqual(a.saw_item(turn, command, WAIT)["exitCode"], 0)
        settled = b.saw(lambda m: m.get("method") == "serverRequest/resolved"
                        and m["params"].get("threadId") == self.chat
                        and m["params"].get("requestId") == (asked_b or asked_a)["id"])
        print(f"Permission: A gets the question: yes; B gets it too: {said(asked_b)}. After A's answer, B learns that "
              f"it is settled: {said(settled)}; B sees the command end: {said(b.saw_item(turn, command))}.")

    def mode_of_the_next_turn(self) -> None:
        wrote = []
        for client, name, settings in (
            (self.a, "default", {}),
            (self.a, "read-only", {"sandboxPolicy": {"type": "readOnly", "networkAccess": False}}),
            (self.b, "next", {}),
        ):
            target = self.root / "workspace" / f"{name}.txt"
            turn = self.start(client, name, {"shell": f"echo x > {target}"}, {"final": name}, **settings)
            self.assertEqual(client.ended(turn), "completed")
            self.assertIsNotNone(client.saw_item(turn, lambda item: item["type"] == "commandExecution"), name)
            wrote.append(target.exists())
        self.assertEqual(wrote[:2], [True, False], "A's own turns did not have the mode they were sent with")
        print("Mode: the chat may write, then A sends one Read only turn. B's next turn, sent with no mode, "
              + ("may write: it has the chat's first mode." if wrote[2] else "cannot write: it keeps A's mode."))

    def sandbox_of_a_command(self) -> None:
        """Find each chat command in the arguments of a bwrap.real that has the options only codex-bwrap puts first."""
        real = str(WRAPPER.with_name("bwrap.real"))
        for label, client in (("A", self.a), ("B", self.b)):
            marker = f"wrapper-probe-{label}"
            turn = self.start(client, f"sandbox-{label}", {"shell": f"sleep 2; echo {marker}"}, {"final": label})
            wrapped = False
            deadline = time.monotonic() + WAIT
            while (done := client.saw_item(turn, lambda item: item["type"] == "commandExecution", 0.05)) is None:
                self.assertLess(time.monotonic(), deadline, "the command did not end")
                for pid, _started in process_tree(self.host.proc.pid):
                    with contextlib.suppress(OSError):
                        words = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
                        wrapped |= (os.readlink(f"/proc/{pid}/exe") == real and words[1:3] == ["--cap-drop", "ALL"]
                                    and marker in " ".join(words))
            self.assertEqual(client.ended(turn), "completed")
            self.assertEqual(done["exitCode"], 0, done)
            self.assertTrue(wrapped, f"client {label}'s command was not seen inside codex-bwrap")
        print("codex-bwrap: a chat command of A and one of B each ran inside the app's sandbox wrapper.")

    def message_during_a_turn(self) -> None:
        a, b, release = self.a, self.b, threading.Event()
        self.model.scripts["during"] = [{"final": "Second"}]
        first = self.start(a, "held", {"hold": release}, {"final": "First"})
        with ThreadPoolExecutor(1) as pool:
            try:
                self.until(lambda: self.model.requests_for("held"), "A's turn did not reach the model")
                sent = pool.submit(b.call, "turn/start", {"threadId": self.chat,
                                                          "input": [{"type": "text", "text": "[script:during]"}]})
                time.sleep(2)  # A's turn is still at the model; give B's message time to be taken or to run
                answered, ran = sent.done(), bool(self.model.requests_for("during"))
            finally:
                release.set()
            answer = sent.result()
        status = a.ended(first)
        if "error" in answer:
            outcome = f"is refused: {answer['error'].get('message')}"
        else:
            second = answer["result"]["turn"]["id"]
            self.assertEqual(b.ended(second), "completed")
            self.assertTrue(self.model.requests_for("during"), "B's message never reached the model")
            outcome = ("joins A's turn" if second == first else
                       "runs at once in its own turn" if ran else "waits, then runs in its own turn")
        print(f"Message during the other side's turn: B's message {outcome}. The host answers B while A's turn runs: "
              f"{'yes' if answered else 'no (not within 2 s)'}. A's turn ends as {status}.")

    def unload_and_load(self, opened: dict[str, Any]) -> None:
        a, chat = self.a, {"threadId": self.chat}
        programs = tool_processes(self.root, self.names)
        pids = [pid for started in programs.values() for pid in started]
        self.assertTrue(all(programs[name] for name in self.required_names()), programs)
        self.b.request("thread/unsubscribe", chat)
        self.assertTrue(all(pid_alive(programs[name][-1]) for name in self.required_names()),
                        "the chat was unloaded while A still had it open")
        begin = time.monotonic()
        a.request("thread/unsubscribe", chat)
        a.wait_for(lambda m: m.get("method") == "thread/closed" and m["params"]["threadId"] == self.chat)
        self.until(lambda: not any(pid_alive(pid) for pid in pids), "a tool program outlived the unload")
        unloaded = time.monotonic()
        mark = a.mark()
        self.assertEqual(a.request("thread/resume", {**opened, **chat})["thread"]["id"], self.chat)
        wait_ready(a, self.required_names(), mark)
        print(f"Times: unload {unloaded - begin:.2f} s, until the tool programs have ended; load "
              f"{time.monotonic() - unloaded:.2f} s, until {', '.join(self.required_names())} are ready.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
