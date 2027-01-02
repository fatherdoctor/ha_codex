"""Tests of codex_host.CodexHost against a fake app-server process.

The fake speaks the few app-server messages the host uses and records every line the host writes. No Codex program
and no network: the proofs that the pinned Codex behaves as the fake does are in test_live_proofs.py (P1 to P10).
The reading, exchange and failure tests stand in test_codex_host_more.py, which takes the base class HostTest and
the shared helpers from here.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import codex_host
from codex_host import AllChatsBusy, CodexHost, HostError

TOOLS = ["home_assistant_data", "home_assistant_verify"]
WAIT = 5.0


class Pipe:
    """A text stream that one side writes lines to and the other reads with readline; close ends it."""

    def __init__(self) -> None:
        self.lines: queue.Queue[str] = queue.Queue()

    def put(self, message: dict | str) -> None:
        self.lines.put(message if isinstance(message, str) else json.dumps(message) + "\n")

    def close(self) -> None:
        self.lines.put("")

    def readline(self) -> str:
        return self.lines.get()


class Input:
    """The process input: each line the host writes goes to the fake Codex."""

    def __init__(self, codex: FakeCodex) -> None:
        self.codex = codex

    def write(self, text: str) -> None:
        for line in text.splitlines():
            message = json.loads(line)
            if message.get("method") in self.codex.broken:
                raise OSError("broken pipe")
            self.codex.handle(message)

    def flush(self) -> None:
        pass


class FakeCodex:
    """One fake app-server process. The flags change how it answers."""

    def __init__(self, number: int) -> None:
        self.number = number
        self.stdin = Input(self)
        self.stdout = Pipe()
        self.stderr = Pipe()
        self.sent: list[dict] = []
        self.silent: set[str] = set()  # Methods that get no reply.
        self.broken: set[str] = set()  # Methods whose write fails, as on a closed pipe.
        self.no_closed = False
        self.tool_status = "ready"
        self.notice_thread = False  # Put the thread id on each tool notice.
        self.after_thread: list[dict] = []  # Lines sent after the tool notices of each thread/start or resume.
        self.crash_after_thread = False  # End the output right after the reply to thread/start or resume.
        self.loaded: set[str] = set()  # Threads that hold their tool programs now.
        self.resume_as = ""  # When set, thread/resume loads and names this thread instead of the one asked for.
        self.threads = 0
        self.reaped = False

    def handle(self, message: dict) -> None:
        self.sent.append(message)
        method, params, request_id = message.get("method"), message.get("params") or {}, message.get("id")
        if request_id is None or method in self.silent:
            return
        if method in ("thread/start", "thread/resume"):
            if method == "thread/start":
                self.threads += 1
                thread_id = f"p{self.number}-thread-{self.threads}"
            else:
                thread_id = self.resume_as or params["threadId"]
            self.loaded.add(thread_id)
            self.stdout.put({"id": request_id, "result": {"thread": {"id": thread_id}}})
            if self.crash_after_thread:
                self.crash()
                return
            where = {"threadId": thread_id} if self.notice_thread else {}
            for name in TOOLS:
                self.stdout.put({"method": "mcpServer/startupStatus/updated",
                                 "params": {"name": name, "status": "starting", **where}})
                if self.tool_status != "starting":
                    self.stdout.put({"method": "mcpServer/startupStatus/updated",
                                     "params": {"name": name, "status": self.tool_status, **where}})
            for line in self.after_thread:
                self.stdout.put(line)
        elif method == "thread/unsubscribe":
            self.loaded.discard(params["threadId"])
            self.stdout.put({"id": request_id, "result": {}})
            if not self.no_closed:
                self.stdout.put({"method": "thread/closed", "params": {"threadId": params["threadId"]}})
        elif method == "initialize" or str(request_id).startswith("host-"):
            self.stdout.put({"id": request_id, "result": {}})

    def methods(self, name: str) -> list[dict]:
        return [message for message in self.sent if message.get("method") == name]

    def emit(self, message: dict) -> None:
        self.stdout.put(message)

    def crash(self) -> None:
        self.stdout.close()
        self.stderr.close()


class FakeSession:
    """Stands in for an AppServerSession on the shared connection: it records what reaches it."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.received: list[dict] = []
        self.failed = ""
        self.closed = False
        self.turn_running = False
        self.raise_on = ""

    def owns_request(self, request_id) -> bool:
        return isinstance(request_id, str) and request_id.startswith(self.prefix + "-")

    def receive(self, message: dict) -> None:
        if self.raise_on and message.get("method") == self.raise_on:
            raise ValueError("permission request does not belong to the active exchange")
        self.received.append(message)

    def fail(self, message: str) -> None:
        self.failed = message

    def close(self) -> None:
        self.closed = True


def wait_until(condition, timeout: float = WAIT) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ReleaseHookLock:
    """A reentrant lock that runs one hook, once, right after its outermost release, on the releasing thread."""

    def __init__(self) -> None:
        self.inner = threading.RLock()
        self.after_release = None

    def acquire(self, *args) -> bool:
        return self.inner.acquire(*args)

    def release(self) -> None:
        self.inner.release()
        hook, self.after_release = self.after_release, None
        if hook is not None and not self.inner._is_owned():
            hook()
        elif hook is not None:
            self.after_release = hook

    __enter__ = acquire

    def __exit__(self, *_exc) -> None:
        self.release()

    def locked(self) -> bool:
        return self.inner.locked()

    # threading.Condition uses these to wait with a reentrant lock held.
    def _is_owned(self) -> bool:
        return self.inner._is_owned()

    def _release_save(self):
        return self.inner._release_save()

    def _acquire_restore(self, state) -> None:
        self.inner._acquire_restore(state)


class HostTest(unittest.TestCase):
    live_max = 3

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.processes: list[FakeCodex] = []
        self.spawned_args: list[list[str]] = []
        self.logs: list[str] = []
        self.rows = {"env": {"HA_URL": "http://supervisor/core", "HA_TOKEN": "token-value-1"},
                     "args": ["app-server"], "sign_in": [10, 20], "versions": ["0.5.0", "0.166.0"],
                     "rules": "hash-of-rule-files"}
        self.on = True
        self.clock = Clock()
        self.on_spawn = lambda process: None
        # Each host ends with its test, with its reader threads (make_host adds the close). This check is added
        # first, so it runs last: the Home Assistant test plugin fails a test that leaves a thread behind.
        self.addCleanup(self.assert_no_host_threads)
        self.host = self.make_host()

    def make_host(self, **overrides) -> CodexHost:
        def spawn(args, env):
            self.spawned_args.append(args)
            process = FakeCodex(len(self.processes) + 1)
            self.processes.append(process)
            self.on_spawn(process)
            return process

        def reap(process):
            process.reaped = True
            process.crash()

        options = {
            "spawn": spawn, "reap": reap, "args": lambda: ["app-server"], "env": dict,
            "fingerprint_rows": lambda: json.loads(json.dumps(self.rows)), "enabled": lambda: self.on,
            "session_file": lambda thread_id: Path(self.tmp.name) / f"{thread_id}.jsonl",
            "redact": lambda text: text.replace("token-value-1", "[hidden]"), "log": self.logs.append,
            "lock": threading.RLock(), "live_max": self.live_max, "clock": self.clock, "reply_timeout": 1.0,
            "ready_timeout": 1.0}
        options.update(overrides)
        host = CodexHost(**options)
        self.addCleanup(host.close)
        return host

    def assert_no_host_threads(self) -> None:
        names = [thread.name for thread in threading.enumerate() if thread.name.startswith("codex-host-")]
        self.assertEqual(names, [])

    @property
    def codex(self) -> FakeCodex:
        return self.processes[-1]

    def start(self) -> None:
        self.assertTrue(self.host.ready_for_message())

    def started(self, number: int) -> bool:
        """Wait until that many processes got ready. One that only runs still counts a crash as a failed start."""
        return wait_until(lambda: self.logs.count("Codex host: the process started.") == number)

    def wake(self, chat_id: str) -> str:
        return self.host.wake(chat_id, {"cwd": "/homeassistant"}, TOOLS)

    def begin(self, chat_id: str) -> FakeSession:
        """Wake a chat and attach a session to it, as an exchange does."""
        self.wake(chat_id)
        session = FakeSession(f"worker-{chat_id}")
        self.host.attach(chat_id, session)
        return session


class ProcessTests(HostTest):
    def test_the_process_starts_once_with_the_unload_setting(self) -> None:
        self.start()
        self.start()
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(self.spawned_args[0][-2:], ["--config", "thread_unload_delay_secs=0"])
        self.assertEqual([m["method"] for m in self.codex.sent[:2]], ["initialize", "initialized"])

    def test_no_process_starts_after_close(self) -> None:
        self.start()
        self.host.close()
        self.assertFalse(self.host.ready_for_message())
        self.host.request_restart("an options save")
        self.assertFalse(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 1)
        self.assertFalse(self.host.running())

    def test_the_owner_switch_off_starts_no_process(self) -> None:
        self.on = False
        self.assertFalse(self.host.ready_for_message())
        self.assertEqual(self.processes, [])

    def test_the_owner_switch_off_stops_a_running_process(self) -> None:
        self.start()
        self.on = False
        self.assertFalse(self.host.ready_for_message())
        self.assertTrue(self.processes[0].reaped)
        self.assertFalse(self.host.running())

    def test_a_sign_out_stops_the_process_and_starts_none(self) -> None:
        self.start()
        self.rows["sign_in"] = None
        self.assertFalse(self.host.ready_for_message())
        self.assertTrue(self.processes[0].reaped)
        self.assertEqual(len(self.processes), 1)

    def test_each_fingerprint_row_restarts_the_process_and_only_its_name_is_logged(self) -> None:
        self.start()
        changes = {"env": {"HA_URL": "http://192.0.2.7:8123", "HA_TOKEN": "token-value-1"},
                   "args": ["app-server", "--config", "model=other"], "sign_in": [11, 21],
                   "versions": ["0.5.1", "0.166.0"], "rules": "edited-agents-md"}
        for number, (name, value) in enumerate(changes.items(), start=2):
            with self.subTest(row=name):
                self.rows[name] = value
                self.assertTrue(self.host.ready_for_message())
                self.assertEqual(len(self.processes), number)
                self.assertTrue(self.processes[number - 2].reaped)
                self.assertTrue(any(line.endswith(f"changed: {name}.") for line in self.logs), self.logs)
        text = "\n".join(self.logs)
        for value in ("192.0.2.7", "token-value-1", "model=other", "edited-agents-md", "0.5.1"):
            self.assertNotIn(value, text)

    def test_an_unchanged_fingerprint_keeps_the_process(self) -> None:
        self.start()
        for _ in range(3):
            self.assertTrue(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 1)

    def test_a_due_restart_waits_for_the_running_exchange(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.rows["rules"] = "edited-agents-md"
        self.assertFalse(self.host.ready_for_message())  # The new message waits in the queue.
        self.assertTrue(self.host.restart_due)
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(session.failed, "")
        self.host.detach("chat-a")  # The exchange ends: now the restart runs.
        self.assertEqual(len(self.processes), 2)
        self.assertFalse(self.host.restart_due)
        self.assertTrue(self.host.ready_for_message())

    def test_after_a_restart_every_chat_is_paused_and_the_selected_one_wakes(self) -> None:
        self.start()
        self.assertTrue(self.host.select("chat-a", {"cwd": "/homeassistant"}, TOOLS))
        self.wake("chat-b")
        thread_a = self.host.chat("chat-a").thread_id
        self.host.request_restart("options saved")
        self.assertTrue(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 2)
        self.assertEqual(self.host.live_chats(), ["chat-a"])
        self.assertEqual([m["params"]["threadId"] for m in self.codex.methods("thread/resume")], [thread_a])
        self.assertIs(self.codex.methods("thread/resume")[0]["params"]["excludeTurns"], True)
        self.assertNotIn("excludeTurns", self.processes[0].methods("thread/start")[0]["params"])

    def test_a_crash_fails_every_running_exchange_and_starts_a_new_process(self) -> None:
        self.start()
        first, second = self.begin("chat-a"), self.begin("chat-b")
        self.codex.crash()
        self.assertTrue(self.started(2))
        self.assertTrue(first.failed and second.failed)
        self.assertEqual(self.host.live_chats(), [])
        self.assertTrue(self.processes[0].reaped)

    def test_the_third_crash_in_ten_minutes_starts_no_process_for_an_hour(self) -> None:
        self.start()
        for number in (2, 3):
            self.codex.crash()
            self.assertTrue(self.started(number))
            self.clock.now += 60
        self.codex.crash()
        self.assertTrue(wait_until(lambda: not self.host.running()))
        time.sleep(0.1)
        self.assertEqual(len(self.processes), 3)
        self.assertFalse(self.host.ready_for_message())
        self.assertIn("3 crashes in 10 minutes", self.logs[-1])
        self.clock.now += codex_host.CRASH_PAUSE
        self.assertTrue(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 4)

    def test_crashes_further_apart_than_ten_minutes_do_not_add_up(self) -> None:
        self.start()
        for number in (2, 3, 4):
            self.codex.crash()
            self.assertTrue(self.started(number))
            self.clock.now += codex_host.CRASH_WINDOW
        self.assertTrue(self.host.ready_for_message())

    def test_a_process_that_answers_nothing_is_a_crash(self) -> None:
        self.start()
        session = self.begin("chat-a")
        self.codex.handle = lambda message: None
        with self.assertRaises(HostError):
            self.wake("chat-b")
        self.assertTrue(session.failed)
        self.assertTrue(wait_until(lambda: len(self.processes) == 2))

    def test_the_error_output_is_redacted_and_keeps_the_last_fifty_lines(self) -> None:
        self.start()
        for number in range(60):
            self.codex.stderr.put(f"line {number} token-value-1\n")
        self.assertTrue(wait_until(lambda: list(self.host.stderr_tail)[-1:] == ["line 59 [hidden]"]))
        self.assertEqual(len(self.host.stderr_tail), 50)
        self.assertEqual(self.host.stderr_tail[0], "line 10 [hidden]")


class WakeAndPauseTests(HostTest):
    def test_a_new_chat_starts_a_thread_and_waits_for_each_tool_program(self) -> None:
        self.start()
        thread_id = self.wake("chat-a")
        self.assertEqual(self.host.chat_for_thread(thread_id), "chat-a")
        self.assertEqual(len(self.codex.methods("thread/start")), 1)
        self.assertEqual(self.host.live_chats(), ["chat-a"])

    def test_a_live_chat_wakes_without_a_request(self) -> None:
        self.start()
        self.wake("chat-a")
        before = len(self.codex.sent)
        self.wake("chat-a")
        self.assertEqual(len(self.codex.sent), before)

    def test_a_paused_chat_wakes_with_its_own_thread(self) -> None:
        self.start()
        thread_id = self.wake("chat-a")
        self.host.pause("chat-a")
        self.assertEqual(self.codex.methods("thread/unsubscribe")[-1]["params"], {"threadId": thread_id})
        self.assertEqual(self.host.live_chats(), [])
        self.assertEqual(self.wake("chat-a"), thread_id)
        self.assertEqual(self.codex.methods("thread/resume")[-1]["params"]["threadId"], thread_id)

    def test_a_tool_program_that_fails_to_start_fails_the_wake(self) -> None:
        self.start()
        self.codex.tool_status = "failed"
        with self.assertRaisesRegex(HostError, "home_assistant_data"):
            self.wake("chat-a")
        self.assertEqual(self.host.live_chats(), [])

    def test_a_pause_with_no_closed_notice_makes_a_restart_due(self) -> None:
        self.start()
        self.wake("chat-a")
        self.codex.no_closed = True
        self.host.pause("chat-a")
        self.assertTrue(self.host.restart_due)

    def test_a_working_chat_is_never_paused(self) -> None:
        self.start()
        self.begin("chat-a")
        with self.assertRaises(HostError):
            self.host.pause("chat-a")
        self.assertEqual(self.host.live_chats(), ["chat-a"])

    def test_an_exchange_that_arrives_during_a_pause_never_gets_the_chat(self) -> None:
        lock = ReleaseHookLock()
        self.host = self.make_host(lock=lock)
        self.start()
        self.wake("chat-a")
        session = FakeSession("worker-a")
        attached: list[str] = []

        def attach_now() -> None:
            # A message for the chat arrives the moment the pause has checked that the chat does not work.
            try:
                self.host.attach("chat-a", session)
                attached.append("attached")
            except HostError as exc:
                attached.append(str(exc))

        lock.after_release = attach_now
        self.host.pause("chat-a")
        # The exchange finds the chat paused and takes the queue or the start path, not the unloaded thread.
        self.assertEqual(attached, ["the chat is not live"])
        self.assertEqual(self.host.live_chats(), [])
        self.assertIsNone(self.host.chat("chat-a").session)
        self.assertEqual(self.codex.loaded, set())

    def test_a_pause_that_codex_refuses_leaves_the_chat_live(self) -> None:
        self.start()
        self.wake("chat-a")
        self.codex.broken.add("thread/unsubscribe")
        with self.assertRaises(HostError):
            self.host.pause("chat-a")
        self.assertEqual(self.host.live_chats(), ["chat-a"])

    def test_a_resume_that_loads_another_thread_makes_a_restart_due(self) -> None:
        self.start()
        self.wake("chat-a")
        self.host.pause("chat-a")
        self.codex.resume_as = "other-thread"
        with self.assertRaisesRegex(HostError, "another thread"):
            self.wake("chat-a")
        self.assertEqual(self.codex.loaded, {"other-thread"})
        self.assertTrue(self.host.restart_due)
        self.assertEqual(self.host.live_chats(), [])

    def test_the_chat_stays_live_after_its_exchange(self) -> None:
        self.start()
        self.begin("chat-a")
        self.host.detach("chat-a")
        self.assertEqual(self.host.live_chats(), ["chat-a"])


class CapTests(HostTest):
    """The cap is read from the host's one value; each test runs with it at 2, 3 and 4."""

    def each_cap(self):
        for cap in (2, 3, 4):
            with self.subTest(cap=cap):
                self.processes.clear()
                self.host = self.make_host(live_max=cap)
                self.start()
                yield cap

    def test_never_more_live_chats_than_the_cap(self) -> None:
        for cap in self.each_cap():
            self.host.select("chat-0", {"cwd": "/homeassistant"}, TOOLS)
            for number in range(cap + 3):
                self.clock.now += 1
                if number % 2:
                    self.begin(f"chat-{number}")  # A message wakes the chat ...
                    self.host.detach(f"chat-{number}")  # ... and its exchange ends.
                else:
                    self.host.select(f"chat-{number}", {"cwd": "/homeassistant"}, TOOLS)
                self.assertLessEqual(len(self.host.live_chats()), cap)
            self.assertEqual(len(self.host.live_chats()), cap)

    def test_the_idle_chat_used_longest_ago_is_paused_first(self) -> None:
        for cap in self.each_cap():
            for number in range(cap):
                self.clock.now += 1
                self.wake(f"chat-{number}")
            self.clock.now += 1
            self.wake("chat-0")  # Used again: chat-1 is now the oldest.
            self.clock.now += 1
            self.wake("chat-new")
            self.assertNotIn("chat-1", self.host.live_chats())
            self.assertIn("chat-0", self.host.live_chats())

    def test_the_selected_chat_is_paused_last(self) -> None:
        for cap in self.each_cap():
            self.clock.now += 1
            self.host.select("chat-selected", {"cwd": "/homeassistant"}, TOOLS)
            for number in range(1, cap):
                self.clock.now += 1
                self.wake(f"chat-{number}")
            self.clock.now += 1
            self.wake("chat-new")
            self.assertIn("chat-selected", self.host.live_chats())
            self.assertNotIn("chat-1", self.host.live_chats())

    def test_the_selected_chat_is_paused_when_it_is_the_only_idle_one(self) -> None:
        for cap in self.each_cap():
            self.host.select("chat-selected", {"cwd": "/homeassistant"}, TOOLS)
            for number in range(1, cap):
                self.begin(f"chat-{number}")
            self.wake("chat-new")
            self.assertNotIn("chat-selected", self.host.live_chats())

    def test_when_every_live_chat_works_a_wake_waits(self) -> None:
        for cap in self.each_cap():
            for number in range(cap):
                self.begin(f"chat-{number}")
            with self.assertRaises(AllChatsBusy):
                self.wake("chat-new")
            self.assertEqual(len(self.host.live_chats()), cap)
            self.host.detach("chat-0")  # One exchange ends: now the new chat can wake.
            self.wake("chat-new")
            self.assertNotIn("chat-0", self.host.live_chats())

    def test_selecting_a_chat_when_every_live_chat_works_leaves_it_paused(self) -> None:
        for cap in self.each_cap():
            for number in range(cap):
                self.begin(f"chat-{number}")
            self.assertFalse(self.host.select("chat-new", {"cwd": "/homeassistant"}, TOOLS))
            self.assertNotIn("chat-new", self.host.live_chats())
            self.assertEqual(self.host.selected, "chat-new")
            self.assertEqual(len(self.host.live_chats()), cap)

    def test_a_scheduled_run_wakes_a_chat_that_is_not_selected(self) -> None:
        for cap in self.each_cap():
            self.host.select("chat-selected", {"cwd": "/homeassistant"}, TOOLS)
            self.begin("chat-scheduled")
            self.host.detach("chat-scheduled")
            self.assertIn("chat-scheduled", self.host.live_chats())
            self.assertEqual(self.host.selected, "chat-selected")

    def test_a_sub_agent_does_not_count_toward_the_cap(self) -> None:
        for cap in self.each_cap():
            threads = [self.wake(f"chat-{number}") for number in range(cap)]
            for number, thread_id in enumerate(threads):
                self.codex.emit(spawn_item(thread_id, f"child-{cap}-{number}"))
            self.assertTrue(wait_until(lambda cap=cap: self.host.chat_for_thread(f"child-{cap}-{cap - 1}")))
            self.assertEqual(len(self.host.live_chats()), cap)


class HelperLifecycleHostTests(HostTest):
    """Host helper validation, idle eviction guard, follow-up admission, pause, and connection teardown."""

    live_max = 2

    def test_non_spawn_collab_items_do_not_register_threads(self) -> None:
        self.start()
        parent = self.wake("chat-a")
        for method, tool in (("item/started", "spawnAgent"), ("item/completed", "sendInput")):
            self.codex.emit({"method": method, "params": {"threadId": parent, "turnId": "turn-1", "item": {
                "type": "collabAgentToolCall", "id": "item-1", "tool": tool,
                "senderThreadId": parent, "receiverThreadIds": [f"bad-{tool}"]}}})
        self.codex.emit(spawn_item(parent, "good-child"))
        self.assertTrue(wait_until(lambda: self.host.chat_for_thread("good-child") == "chat-a"))
        self.assertEqual(self.host.chat_for_thread("bad-spawnAgent"), "")
        self.assertEqual(self.host.chat_for_thread("bad-sendInput"), "")

    def test_live_helper_blocks_idle_eviction_but_allows_follow_up_and_capacity(self) -> None:
        self.start()
        self.clock.now += 1
        self.begin("chat-a")
        parent_a = self.host.chat("chat-a").thread_id
        self.codex.emit(spawn_item(parent_a, "child-a"))
        self.codex.emit({"method": "turn/started", "params": {"threadId": "child-a", "turn": {"id": "ct-a"}}})
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").child_turns.get("child-a") == "ct-a"))
        self.host.detach("chat-a")
        self.clock.now += 1
        self.wake("chat-b")
        # chat-a is oldest, but its helper is live, so idle chat-b is evicted instead.
        self.clock.now += 1
        parent_c = self.wake("chat-c")
        self.assertEqual(self.host.live_chats(), ["chat-a", "chat-c"])
        # Ordinary follow-up still attaches to chat-a while its helper runs.
        self.host.attach("chat-a", FakeSession("worker-follow"))
        self.host.detach("chat-a")
        # When every live chat has a live helper, capacity holds and wake raises AllChatsBusy.
        self.codex.emit(spawn_item(parent_c, "child-c"))
        self.assertTrue(wait_until(lambda: self.host.helpers.live("chat-c")))
        with self.assertRaises(AllChatsBusy):
            self.wake("chat-d")
        # Once chat-a's helper finishes, chat-a can be evicted again.
        self.codex.emit({"method": "turn/completed", "params": {
            "threadId": "child-a", "turn": {"id": "ct-a", "status": "completed"}}})
        self.assertTrue(wait_until(lambda: not self.host.helpers.live("chat-a")))
        self.wake("chat-d")
        self.assertEqual(self.host.live_chats(), ["chat-c", "chat-d"])

    def test_pause_and_restart_settle_helpers_and_discard_unmatched(self) -> None:
        self.start()
        self.begin("chat-a")
        parent_a = self.host.chat("chat-a").thread_id
        self.codex.emit(spawn_item(parent_a, "child-a"))
        self.codex.emit({"method": "turn/started", "params": {"threadId": "child-a", "turn": {"id": "ct-a"}}})
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").child_turns.get("child-a") == "ct-a"))
        self.host.detach("chat-a")
        # Idle pause refuses while a helper is live; explicit pause unloads and settles it as Ended.
        with self.assertRaises(HostError):
            self.host.pause("chat-a", idle_only=True)
        self.host.pause("chat-a")
        self.assertFalse(self.host.helpers.live("chat-a"))
        (row_a,) = next(iter(self.host.helpers.snapshot("chat-a")["turns"].values()))
        self.assertEqual((row_a["status"], row_a["addressable"]), ("Ended", False))
        # Unmatched early notices and live helpers settle cleanly on due restart (no parent working).
        self.begin("chat-b")
        parent_b = self.host.chat("chat-b").thread_id
        self.codex.emit({"method": "turn/started", "params": {"threadId": "orphan-child", "turn": {"id": "ct-o"}}})
        self.codex.emit(spawn_item(parent_b, "child-b"))
        self.assertTrue(wait_until(lambda: self.host.helpers.live("chat-b")))
        self.assertIn("orphan-child", self.host.helpers.pending[self.host])
        self.host.detach("chat-b")
        self.host.request_restart("options saved")
        self.assertTrue(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 2)
        self.assertFalse(self.host.helpers.live("chat-b"))
        self.assertNotIn("orphan-child", self.host.helpers.pending.get(self.host, {}))
        (row_b,) = next(iter(self.host.helpers.snapshot("chat-b")["turns"].values()))
        self.assertEqual((row_b["status"], row_b["addressable"]), ("Ended", False))

    def test_replayed_early_close_clears_child_turns_and_avoids_spurious_interrupt(self) -> None:
        self.start()
        self.begin("chat-a")
        parent_a = self.host.chat("chat-a").thread_id
        with self.host.lock:
            self.host.chat("chat-a").stopping = True
        self.codex.emit({"method": "turn/started", "params": {"threadId": "early-closed", "turn": {"id": "ct-ec"}}})
        self.codex.emit({"method": "thread/closed", "params": {"threadId": "early-closed"}})
        self.codex.emit(spawn_item(parent_a, "early-closed"))
        self.assertTrue(wait_until(lambda: self.host.chat_for_thread("early-closed") == "chat-a"))
        self.assertEqual(self.host.chat("chat-a").child_turns, {})
        self.assertEqual(self.codex.methods("turn/interrupt"), [])
        (row,) = next(iter(self.host.helpers.snapshot("chat-a")["turns"].values()))
        self.assertEqual((row["status"], row["addressable"]), ("Ended", False))

    def test_closing_a_second_host_keeps_the_first_hosts_ownership_checks(self) -> None:
        self.start()
        parent_a = self.wake("chat-a")
        parent_b = self.wake("chat-b")
        self.host.pause("chat-b")  # Only the first host's thread map still holds paused chat-b's thread.
        other_host = self.make_host(helpers=self.host.helpers)
        other_host.close()
        self.codex.emit(spawn_item(parent_a, parent_b))
        self.codex.emit(spawn_item(parent_a, "valid-child"))
        self.assertTrue(wait_until(lambda: self.host.chat_for_thread("valid-child") == "chat-a"))
        self.assertEqual(self.host.chat_for_thread(parent_b), "chat-b")
        self.assertEqual(self.host.helpers.snapshot("chat-a")["turns"][""][0]["child_id"], "valid-child")


def spawn_item(parent: str, child: str) -> dict:
    """The item that reserves one helper: a completed spawnAgent item of the parent thread, as Codex reports it.

    An item that started and is not completed yet reserves nothing, and in any other collab tool the receiver is
    written by the model, so neither names a helper the host may claim.
    """
    return {"method": "item/completed", "params": {"threadId": parent, "turnId": "turn-1", "item": {
        "type": "collabAgentToolCall", "id": "item-1", "tool": "spawnAgent",
        "senderThreadId": parent, "receiverThreadIds": [child]}}}


if __name__ == "__main__":
    unittest.main()
