"""Proof: can two clients of one Codex host share one chat?

One `codex app-server` listens on a Unix socket, with the page's tool programs and a stand-in model, and two
clients connect to it. No account and no network. The run prints one line for each answer, with [not seen] for what
it could not see. It fails only when a step could not be made or a command left the app's sandbox; the other answers
are recorded, not required.

By hand: HA_TEST_CODEX=<pinned codex> pytest -s <this file>. That is the pinned app-server without the image, so the
answer about codex-bwrap is [not seen] there. The Verification checks container job runs this file in the built
image, through load_tests of test_live_proofs.py.

A stand-in client is not the phone: how the ChatGPT app behaves stays [not seen] until the owner's test.

The second test is the table of gaps cards 2 and 3 depend on: the page's tool programs on a chat of the app, joining a
loaded thread, a mode choice with thread/settings/update, listing every loaded thread, paginated thread/turns/list,
and a late start that meets a stop. Each row prints the working requests and the returned fields; a row fails only when
a step could not be made, or when a call did not reach a tool program, and a method the host does not know fails the
row so the promise that needs it does not ship on it. The readers of those answers have their own test, which needs no
host, so a wrong assumption about a key fails there and not in the image.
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
    QuietHTTPServer,
    needs_cli,
    pid_alive,
    process_tree,
    ready_servers,
    tool_calls,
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


def missing_capability(answer: dict[str, Any], method: str) -> str | None:
    """Return the host's words for "this method is not here" when its answer says so; else None.

    A method the pinned host does not know is a missing protocol capability: the row that needs it fails, so the
    promise that depends on the method does not ship on it.
    """
    error = answer.get("error") or {}
    text = str(error.get("message") or "")
    if error.get("code") == -32601 or any(word in text.lower() for word in
                                          ("not found", "unknown method", "unsupported method", "no such method")):
        return text or "the host gave no words"
    return None


def listed_items(answer: dict[str, Any], *names: str) -> list[Any]:
    """Return the list one answer holds, from the first of `names` that holds one, and from `data` last.

    The pinned host puts the entries of a list answer in `data` (the first row of the table prints it beside the
    cursors); the other names are read too, so a row finds the entries whichever name the host gives them.
    """
    result = answer.get("result")
    for name in (*names, "data"):
        value = (result or {}).get(name)
        if isinstance(value, list):
            return value
    return []


# The fields of a turn entry that can hold the id a client was given: `id` is the host's own, and the resume answer of
# the first row names `clientTurnId` and `rootTurnId` beside it, so which one carries that id the answer decides.
TURN_ID_FIELDS = ("id", "clientTurnId", "rootTurnId")


def turn_ids(entries: list[Any]) -> list[Any]:
    """Return the host's own id of each entry, in order."""
    return [item.get("id") for item in entries if isinstance(item, dict)]


def turn_entry(entries: list[Any], turn_id: str) -> dict[str, Any] | None:
    """Return the entry of one turn by the id a client was given, from any field that holds it; None when there is none.

    A history read must find the turn of a turn that a client started, so it compares with every field that can carry
    that id instead of assuming the host echoes it in `id` alone.
    """
    for item in entries:
        if isinstance(item, dict) and any(item.get(key) == turn_id for key in TURN_ID_FIELDS):
            return item
    return None


class AnswerReaders(unittest.TestCase):
    """Read the answers of the table by their real shape, so a row prints what the host returned.

    These readers need no host: they hold the shape a run of the pinned host showed, so a row keeps working when the
    host names its keys differently than the reader assumed, and a wrong assumption fails here and not in the image.
    """

    def test_the_entries_are_read_from_the_key_that_holds_them(self) -> None:
        entries = [{"id": "first"}, {"id": "second"}]
        self.assertEqual(listed_items({"result": {"data": entries, "nextCursor": "c"}}, "turns", "items"), entries)
        self.assertEqual(listed_items({"result": {"turns": entries}}, "turns", "items"), entries)
        self.assertEqual(listed_items({"result": {"items": entries}, "data": []}, "turns", "items"), entries)
        for answer in ({}, {"result": None}, {"result": {"data": "not a list"}}, {"result": {"nextCursor": "c"}}):
            self.assertEqual(listed_items(answer, "turns", "items"), [], f"{answer} holds no entries")

    def test_a_turn_is_found_by_the_id_a_client_was_given(self) -> None:
        first, second, third = ({"id": "host-1", "clientTurnId": "given-1"},
                                {"id": "host-2", "rootTurnId": "given-2"},
                                {"id": "host-3"})
        entries = [first, second, third, "not an entry"]
        for wanted, expected in (("host-1", first), ("given-1", first), ("host-2", second),
                                 ("given-2", second), ("host-3", third), ("unknown", None)):
            self.assertIs(turn_entry(entries, wanted), expected, f"the id {wanted} found the wrong entry")
        self.assertEqual(turn_ids(entries), ["host-1", "host-2", "host-3"])


@unittest.skipUnless(importlib.util.find_spec("websocket"), "websocket-client is required")
@needs_cli
class TwoClientsOneHost(unittest.TestCase):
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

    def test_the_gaps_the_later_cards_depend_on(self) -> None:
        """The table of questions cards 2 and 3 answer: each row asks the pinned host one question and records what it answers.

        The working requests and the returned fields print here, so the next cards can use them. A row fails only when
        a step could not be made; an answer the cards did not expect is recorded, not refused. The last row ends the
        host, so it runs last. The ChatGPT app's own behaviour stays [not seen] until the owner's test.
        """
        opened = {"cwd": str(self.root / "workspace")}
        self.chat = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        # Codex saves a chat at its first turn, and only a saved chat can be opened by the other client.
        self.assertEqual(self.a.ended(self.start(self.a, "opened", {"final": "Chat opened"})), "completed")
        self.b.request("thread/resume", {**opened, "threadId": self.chat})
        rows = (  # the gap, and the row that asks about it
            ("the page's tools on a chat of the app", self.page_tools_of_an_app_chat),
            ("join an already-loaded thread", self.join_a_loaded_thread),
            ("one chat, one mode", self.one_mode_for_the_chat),
            ("every loaded thread", self.list_every_loaded_thread),
            ("paginated turn history", self.paginated_turn_history),
            ("a graceful stop and a late start", self.a_late_start_meets_a_stop),
        )
        for name, probe in rows:
            print(f"\nGap for the later cards: {name}.")
            probe(opened)

    def page_tools_of_an_app_chat(self, opened: dict[str, Any]) -> None:
        """Card 3: one call of each server the host's file registers, from a chat of the ChatGPT app.

        The worker binds a thread only for a chat of the page (server.bind_chat_thread), so every thread of the host
        is one the worker has never bound, and foreign to it besides. What this row proves is the other half: each
        call carries the chat's own thread id, which is what lets the worker's check refuse it. What each program
        answers prints here. This proof runs no worker; the worker's refusals of an unbound thread, of a page chat
        with no running exchange and of another chat's thread are test_tool_requests.py, ModulesFindTheChat.
        """
        steps: list[dict[str, Any]] = [
            {"tool": ("home_assistant_data", "exchange_info"), "arguments": {}},
            {"tool": ("home_assistant_data", "ask_owner"), "arguments": {"question": "Shall I go ahead?"}},
            {"tool": ("codex_github", "github_git"), "arguments": {}},
        ]
        if "codex_scheduling" in self.names:
            steps.append({"tool": ("codex_scheduling", "list_schedules"), "arguments": {}})

        def until_found(read: Callable[[], list[Any]], want: int) -> list[Any]:
            """Read until `read` holds `want` items or its time is out; a slow runner gives what it had."""
            deadline = time.monotonic() + 20.0
            found = read()
            while len(found) < want and time.monotonic() < deadline:
                time.sleep(0.1)
                found = read()
            return found

        name = "app-chat-tools"
        self.model.scripts[name] = [*steps, {"final": "called"}]
        mark = self.a.mark()
        before = len(tool_calls(self.root, self.names))
        turn = self.a.turn(self.chat, f"[script:{name}] call each tool", wait=False)
        # Each relay writes its lines as they arrive and Codex reports each answer while the turn runs.
        answers = until_found(lambda: [item for item in (notice["params"]["item"]
                                                          for notice in self.a.notices("item/completed", mark))
                                       if item.get("type") == "mcpToolCall"], len(steps))
        status = self.a.ended(turn["id"])
        calls = until_found(lambda: tool_calls(self.root, self.names)[before:], len(steps))
        self.assertEqual(len(calls), len(steps),
                         f"the host did not call every server: {[server for server, _ in calls]}")
        for server, params in calls:
            self.assertEqual((params.get("_meta") or {}).get("threadId"), self.chat,
                             f"{server}'s call did not name the chat's thread")
        print(f"One call of each server the host registers, from a chat of the app: {[server for server, _ in calls]} "
              f"(the turn ended as {status}); each named the chat's thread: yes. What the programs answered: "
              f"{[json.dumps(item) for item in answers]}.")

    # Helpers for the rows ------------------------------------------------------------------------------------
    def ask(self, client: SocketClient, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request to the host; fail the row when the host does not know the method."""
        answer = client.call(method, params)
        missing = missing_capability(answer, method)
        self.assertIsNone(missing, f"the host has no {method}: {answer.get('error')}")
        return answer

    def collected(self, client: SocketClient, after: int, seconds: float = 3.0) -> list[dict[str, Any]]:
        """Return the notifications `client` receives in `seconds`; a quiet host gives an empty list."""
        deadline = time.monotonic() + seconds
        found: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            with client.changed:
                found = list(client.messages[after:])
            time.sleep(0.1)
        return found

    @staticmethod
    def fields(value: Any) -> str:
        """Name the keys of one answer, so the next cards can see the shape the host returned."""
        return ", ".join(value.keys()) if isinstance(value, dict) else type(value).__name__

    def can_write(self, client: SocketClient, chat: str, name: str) -> bool:
        """Run one turn on `chat` with no mode of its own that writes a file; return whether the file is there."""
        target = self.root / "workspace" / f"{name}.txt"
        turn = self.start_on(client, chat, name, {"shell": f"echo x > {target}"}, {"final": name})
        self.assertEqual(client.ended(turn), "completed", name)
        return target.exists()

    def tools_running(self) -> bool:
        """Return True while the last relay of every required tool program of the host is alive.

        One app-server process holds the tool programs of every thread it loads, so the programs of one loaded chat
        are the programs of the host, and this is what they are.
        """
        programs = tool_processes(self.root, self.required_names())
        return all(programs[name] and pid_alive(programs[name][-1]) for name in self.required_names())

    def load_chat(self, client: SocketClient, chat: str, opened: dict[str, Any]) -> None:
        """Load one chat on one client, and wait for the tool programs only while the host has none running yet.

        A client that joins a loaded chat is told no startup status: the table's first row prints what the joiner is
        told, and it is none. So a wait for those notices would run to its timeout while a loaded chat keeps the
        programs running. With no program running, the resume starts them again and each one answers (P1 and P3 of
        test_live_proofs_more.py).
        """
        mark = client.mark()
        running = self.tools_running()
        self.assertEqual(client.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        if not running:
            wait_ready(client, self.required_names(), mark)

    def fresh_chat(self, opened: dict[str, Any], name: str) -> str:
        """Start and save one chat on A, and open it on B; return its id."""
        chat = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.a.ended(self.start_on(self.a, chat, name, {"final": name})), "completed")
        self.b.request("thread/resume", {**opened, "threadId": chat})
        return chat

    def restart_host(self) -> None:
        """End the host and start a new one on the same socket; reconnect two clients, as a host restart does."""
        for client in (self.a, self.b):
            client.close()
        self.host.close()
        self.socket_path.unlink(missing_ok=True)
        self.host = AppServer(self.root, self.model, ["--listen", f"unix://{self.socket_path}",
                                                      "-c", "thread_unload_delay_secs=0"], self.tool_args)
        self.apps.append(self.host)
        self.until(lambda: self.socket_path.exists() or self.host.proc.poll() is not None, "the new host made no socket")
        for _number in range(2):
            self.apps.insert(0, SocketClient(self.socket_path))
            self.apps[0].initialize()
        self.b, self.a = self.apps[:2]

    # The rows -------------------------------------------------------------------------------------------------
    def join_a_loaded_thread(self, opened: dict[str, Any]) -> None:
        """Card 2 joins a thread the host already loaded: what does the join tell the joiner about the running turn and the tools?"""
        release = threading.Event()
        self.addCleanup(release.set)
        self.model.scripts["join"] = [{"hold": release}, {"final": "joined"}]
        turn = self.start(self.a, "join", {"hold": release}, {"final": "joined"})
        self.until(lambda: self.model.requests_for("join"), "A's turn did not reach the model")
        mark = self.b.mark()
        joined = self.ask(self.b, "thread/resume", {**opened, "threadId": self.chat})
        thread = (joined.get("result") or {}).get("thread") or {}
        turns = thread.get("turns")
        print(f"thread/resume of the loaded thread answers with the keys: {self.fields(thread)}; its turns field: "
              f"{self.fields(turns[-1]) if isinstance(turns, list) and turns else turns}.")
        seen = self.collected(self.b, mark)
        named = [m.get("method") for m in seen if turn in json.dumps(m.get("params") or {})]
        ready = ready_servers(self.b, mark)
        print(f"Join notices that name the running turn: {named or 'none'}. Tool readiness the joiner is told: "
              f"{ready or 'none'}. Every notice the joiner gets: {sorted({m['method'] for m in seen if 'method' in m}) or 'none'}.")
        # When the join notices name neither, a query is the way; this row records whether the query answers.
        listed = self.b.call("thread/turns/list", {"threadId": self.chat, "limit": 50})
        print(f"thread/turns/list from the joiner: "
              f"{'error: ' + str((listed.get('error') or {}).get('message')) if 'error' in listed else self.fields(listed.get('result') or {})}")
        release.set()
        self.assertEqual(self.a.ended(turn), "completed")

    def one_mode_for_the_chat(self, opened: dict[str, Any]) -> None:
        """Card 4: one chat has one permission mode; the page's choice reaches the next turn on either side, a chat
        the page never opens keeps the mode the other side chose on it, and what Codex retains on its own is recorded."""
        if NO_NETWORK_NAMESPACE:
            # The row reads each choice through a sandboxed command, which cannot run without a network namespace.
            print(f"Mode of the next turn: [not seen] ({NO_NETWORK_NAMESPACE}).")
            return
        read_only = {"sandboxPolicy": {"type": "readOnly", "networkAccess": False}}

        def choose(chat: str, label: str, client: SocketClient | None = None) -> None:
            """Apply the page's Read only choice to one chat; record whether the host took it."""
            answer = self.ask(client or self.a, "thread/settings/update", {"threadId": chat, **read_only})
            verdict = f"refused: {answer['error']}" if "error" in answer else "accepted"
            print(f"thread/settings/update ({label}): {verdict}.")

        def kept(chat: str, name: str, client: SocketClient, when: str) -> None:
            """Run one turn with no mode on the chat and record whether it kept the Read only choice."""
            wrote = self.can_write(client, chat, name)
            print(f"{when}, the next turn with no mode: {'may write: the choice was dropped' if wrote else 'keeps the Read only choice'}.")

        # One chat has one permission mode: the page's idle choice reaches the other side's next turn.
        chat = self.fresh_chat(opened, "mode-idle")
        choose(chat, "the chat is idle")
        kept(chat, "mode-idle-turn", self.b, "After the page's choice while the chat is idle")
        # A choice made during a running turn reaches the next turn too, after that turn ends normally.
        chat = self.fresh_chat(opened, "mode-during")
        release = threading.Event()
        self.model.scripts["mode-held"] = [{"hold": release}, {"final": "held done"}]
        held = self.start_on(self.a, chat, "mode-held", {"hold": release}, {"final": "held done"})
        self.until(lambda: self.model.requests_for("mode-held"), "the held turn did not reach the model")
        choose(chat, "a turn of the chat is running")
        release.set()
        self.assertEqual(self.a.ended(held), "completed")
        kept(chat, "mode-during-turn", self.b, "After a choice made during a running turn ended normally")
        # An errored turn: the stand-in model is down when the turn starts, so Codex cannot answer it.
        chat = self.fresh_chat(opened, "mode-error")
        choose(chat, "before an errored turn")
        handler = self.model.http.RequestHandlerClass
        port = self.model.http.server_address[1]
        self.model.http.shutdown()
        self.model.http.server_close()
        done = None
        try:
            errored = self.start_on(self.a, chat, "mode-error-turn", {"final": "never answered"})
            done = self.a.saw(lambda m: m.get("method") == "turn/completed" and m["params"]["turn"]["id"] == errored,
                              WAIT)
            if done is None:
                with contextlib.suppress(Exception):
                    self.a.request("turn/interrupt", {"threadId": chat, "turnId": errored})
        finally:
            # The model is back on the same port for the next turn, whichever way the errored one ended.
            self.model.http = QuietHTTPServer(("127.0.0.1", port), handler)
            threading.Thread(target=self.model.http.serve_forever, daemon=True).start()
        if done is None:
            print("An errored turn: the turn did not end within the wait; it was interrupted instead.")
        else:
            kept(chat, "mode-after-error", self.a, f"An errored turn (status {done['params']['turn'].get('status')})")
        # What Codex retains on its own: after an interrupted turn, after an unload, and after a host restart.
        chat = self.fresh_chat(opened, "mode-interrupt")
        choose(chat, "before an interrupted turn")
        release = threading.Event()
        self.model.scripts["mode-held-i"] = [{"hold": release}, {"final": "interrupted"}]
        held = self.start_on(self.b, chat, "mode-held-i", {"hold": release}, {"final": "interrupted"})
        self.until(lambda: self.model.requests_for("mode-held-i"), "the held turn did not reach the model")
        self.b.request("turn/interrupt", {"threadId": chat, "turnId": held})
        self.assertEqual(self.b.ended(held), "interrupted")
        kept(chat, "mode-after-interrupt", self.b, "After an interrupted turn")
        chat = self.fresh_chat(opened, "mode-unload")
        choose(chat, "before an unload")
        mark = self.a.mark()
        self.a.request("thread/unsubscribe", {"threadId": chat})
        self.b.request("thread/unsubscribe", {"threadId": chat})
        self.a.wait_for(lambda m: m.get("method") == "thread/closed" and m["params"]["threadId"] == chat, mark)
        self.assertEqual(self.a.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        wait_ready(self.a, self.required_names(), mark)
        kept(chat, "mode-after-unload", self.a, "After an unload")
        # A chat the page never opens keeps the mode the other side chose on it: its Remote Control mode.
        never = self.b.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.b.ended(self.start_on(self.b, never, "never-open", {"final": "opened by the other side"})), "completed")
        choose(never, "a chat the page never opens", self.b)
        kept(never, "never-open-turn", self.b, "On a chat the page never opened")
        # A host restart: whether a new host honours the saved choice before a phone turn, the page never contacting it.
        chat = self.fresh_chat(opened, "mode-restart")
        choose(chat, "before a host restart")
        self.restart_host()
        mark = self.b.mark()
        self.assertEqual(self.b.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        wait_ready(self.b, self.required_names(), mark)
        kept(chat, "mode-after-restart", self.b, "After a host restart, before any page contact")
        unknown = self.a.call("thread/settings/update",
                              {"threadId": "00000000-0000-0000-0000-000000000000", **read_only})
        print(f"A choice for a thread the host does not hold: {unknown.get('error', 'no error')}.")

    def list_every_loaded_thread(self, opened: dict[str, Any]) -> None:
        """Cards 5 and 6: what an observing client sees of every loaded thread, and of a thread it never subscribed to."""
        # Whatever the mode row left behind, the shared chat is loaded again here; the second chat starts below.
        self.load_chat(self.a, self.chat, opened)
        other = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.a.ended(self.start_on(self.a, other, "listed", {"final": "the other chat"})), "completed")
        self.b.request("thread/resume", {**opened, "threadId": other})
        release = threading.Event()
        self.addCleanup(release.set)
        self.model.scripts["listed-held"] = [{"hold": release}, {"final": "listed done"}]
        held = self.start_on(self.b, other, "listed-held", {"hold": release}, {"final": "listed done"})
        self.until(lambda: self.model.requests_for("listed-held"), "the held turn did not reach the model")
        observer = SocketClient(self.socket_path)  # A third client: it never subscribes to either chat.
        self.apps.insert(0, observer)
        observer.initialize()
        # The listing across pages: the card asks for it, and a host that pages the list would show one page only.
        pages, threads, counts, cursor = [], [], [], None
        for _page in range(5):
            params = {} if cursor is None else {"cursor": cursor}
            listed = self.ask(observer, "thread/list", params)
            result = listed.get("result") or {}
            part = listed_items(listed, "threads", "items")
            pages.append(result)
            counts.append(len(part))
            threads += [item for item in part if isinstance(item, dict)]
            cursor = result.get("nextCursor") or result.get("next_cursor")
            if not part or cursor is None:
                break
        print(f"thread/list from the observing client answers with: {self.fields(pages[0])}; the pages hold: {counts}; "
              f"each thread holds: {[self.fields(item) for item in threads]}.")
        found = json.dumps(threads)
        print(f"The listing names the shared chat: {self.chat in found}; the other chat: {other in found}; "
              f"the running turn of the other chat: {held in found}.")
        # The active status of a thread the observing client never subscribed to: the running thread against the idle one.
        running_entry = next((item for item in threads if other in json.dumps(item)), None)
        idle_entry = next((item for item in threads if self.chat in json.dumps(item)), None)
        print(f"Active status the host reports: the running thread's entry {json.dumps(running_entry)}; "
              f"the idle shared chat's entry {json.dumps(idle_entry)}.")
        mark = observer.mark()
        seen = self.collected(observer, mark, 1.0)
        print(f"Notices the observing client gets while a thread it never joined runs: "
              f"{sorted({m['method'] for m in seen if 'method' in m}) or 'none'}; the host omits that thread's work from them: "
              f"{'yes' if not any(json.dumps(m.get('params') or {}).count(self.chat) or json.dumps(m.get('params') or {}).count(other) for m in seen) else 'no'}.")
        release.set()
        self.assertEqual(self.b.ended(held), "completed")

    def paginated_turn_history(self, opened: dict[str, Any]) -> None:
        """Card 7: a reload or reconnect fills missed history by turn ID, from a paginated thread/turns/list."""
        chat = self.chat
        step_turn = self.start_on(self.a, chat, "hist-step", {"shell": "echo step"},
                                  {"final": "the history keeps its steps"})
        self.assertEqual(self.a.ended(step_turn), "completed")
        self.assertEqual(self.a.ended(self.start_on(self.a, chat, "hist-last", {"final": "the history ends"})), "completed")

        def one_page(cursor: Any = None) -> dict[str, Any]:
            params: dict[str, Any] = {"threadId": chat, "limit": 1}
            if cursor is not None:
                params["cursor"] = cursor
            return self.ask(self.a, "thread/turns/list", params)

        pages, ids, cursor = [], [], None
        for _ in range(12):  # The chat holds far fewer turns than this; the loop ends at the last page.
            answer = one_page(cursor)
            result = answer.get("result") or {}
            turns = listed_items(answer, "turns", "items")
            pages.append(result)
            ids += turn_ids(turns)
            cursor = result.get("nextCursor") or result.get("next_cursor")
            if not turns or cursor is None:
                break
        print(f"Paged reads of the history: {len(pages)} page(s), each holding: {self.fields(pages[0]) if pages else 'none'}; "
              f"the turn ids in order: {ids}.")
        # This chat holds the two turns just finished, so a read that finds no id means the reader looks in a key the
        # host does not use; the row must fail here and not print an empty history for the next cards to build on.
        self.assertGreaterEqual(len(ids), 2, f"a paged read of the history found no turn: {self.fields(result)}")
        whole = self.ask(self.a, "thread/turns/list", {"threadId": chat, "limit": 50})
        all_turns = listed_items(whole, "turns", "items")
        print(f"One read of every turn holds the ids: {turn_ids(all_turns)}; the same as the pages: "
              f"{turn_ids(all_turns) == ids}; one entry holds: {self.fields(all_turns[-1]) if all_turns else 'none'}.")
        self.assertGreaterEqual(len(turn_ids(all_turns)), 2,
                                f"one read of the history found no turn: {self.fields(whole.get('result') or {})}")
        step_entry = turn_entry(all_turns, step_turn)
        matched = next((key for key in TURN_ID_FIELDS if step_entry and step_entry.get(key) == step_turn), None)
        print(f"The turn that ran a step and answered, as the history holds it: {json.dumps(step_entry)} (found in the "
              f"field: {matched or 'none'}).")
        last = all_turns[-1] if all_turns and isinstance(all_turns[-1], dict) else {}
        print(f"Time fields of one entry: {[key for key in last if key.lower().endswith('at')] or 'none'} (a later card "
              f"matches a page turn with a turn of the host, and an old page turn has no id of its own, so the answer "
              f"shows whether an entry holds a reliable start time to match one with).")
        # The running status of a turn that runs while the list is read.
        release = threading.Event()
        self.addCleanup(release.set)
        self.model.scripts["hist-held"] = [{"hold": release}, {"final": "held history"}]
        held = self.start_on(self.a, chat, "hist-held", {"hold": release}, {"final": "held history"})
        during = self.ask(self.a, "thread/turns/list", {"threadId": chat, "limit": 50})
        during_turns = listed_items(during, "turns", "items")
        running_entry = turn_entry(during_turns, held)
        shown = ({key: running_entry.get(key) for key in ("id", "clientTurnId", "status")} if running_entry
                 else "no entry for it")
        print(f"The running turn in a list read during it: {shown}.")
        release.set()
        self.assertEqual(self.a.ended(held), "completed")
        # After a host restart the ids, the answers and the steps must still be there, by turn ID.
        self.restart_host()
        self.load_chat(self.a, chat, opened)
        after = self.ask(self.a, "thread/turns/list", {"threadId": chat, "limit": 50})
        after_turns = listed_items(after, "turns", "items")
        print(f"After a host restart the ids of the turns before it are the same: {turn_ids(after_turns)[:len(ids)] == ids}; "
              f"the held turn is still there: {turn_entry(after_turns, held) is not None}; the answers are still there: "
              f"{'the history keeps its steps' in json.dumps(after_turns)}.")
        self.assertGreaterEqual(len(turn_ids(after_turns)), 3,
                                f"the history after a host restart held no turn: {self.fields(after.get('result') or {})}")

    def a_late_start_meets_a_stop(self, opened: dict[str, Any]) -> None:
        """How a graceful stop meets a thread that starts late; this row ends the host, so it runs last."""
        answers: list[dict[str, Any] | None] = []

        def start_late() -> None:
            try:
                answers.append(self.a.call("thread/start", {**THREAD, **opened}))
            except queue.Empty:
                answers.append(None)

        threading.Thread(target=start_late, daemon=True).start()
        time.sleep(0.2)  # The start is on its way to the host when the stop comes.
        self.host.close()  # The stop the owner's "turn off" gives the host.
        deadline = time.monotonic() + 5  # A late start that the stop took gets no answer.
        while not answers and time.monotonic() < deadline:
            time.sleep(0.05)
        answer = answers[0] if answers else None
        if answer is None:
            outcome = "no answer before the host ended"
        elif "error" in answer:
            outcome = f"error: {(answer.get('error') or {}).get('message')}"
        else:
            outcome = f"accepted, the result holds: {self.fields(answer.get('result'))}"
        print(f"A thread/start that arrives as the host stops: {outcome}.")
        self.until(lambda: self.host.proc.poll() is not None, "the host outlived its stop")


if __name__ == "__main__":
    unittest.main(verbosity=2)
