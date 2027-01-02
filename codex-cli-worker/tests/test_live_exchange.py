"""run_task on the live Codex process: option on, option off, crash, restart, cancel.

The live process is a fake app-server that answers many exchanges on one connection, as `codex app-server` does.
The host is the worker's own (server.make_live_codex) with short time limits, so a failure ends in seconds.

LiveExchangeCase holds the setup both parts share. The Stop of a chat and the helpers of its turns are in
test_live_exchange_more.py, which takes them from here, so that no test runs twice.
"""

import json
import queue
import tempfile
import threading
import unittest
import uuid
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from unittest.mock import patch

from app_server_fixture import StubAppServer
from chat_stores import own_runners
from test_server import server  # It loads server.py, which puts the worker folder on sys.path.
import approvals
import helper_activity
import task_store

LIMITS = {"reply_timeout": 3.0, "ready_timeout": 3.0}


class LiveCodex:
    """A fake `codex app-server` that keeps its threads between exchanges.

    tool_status is what each tool program reports after a thread loads; tool_statuses, when given, is used up
    first, one per load. hold keeps each turn open until the worker interrupts it. crash_on_turn ends the output
    when a turn starts, as a process that dies would, after it writes error_lines to its error output. deaf ignores
    turn/interrupt. interrupt_delay ends an interrupted turn that many seconds late. interrupt_ends False takes the
    turn/interrupt and answers it without ending the turn, so the test ends it itself and says how. spawn_on_turn
    names one helper of the thread that starts a turn, and starts the turn that helper runs, as Codex does when a
    message spawns one. refuse_interrupt refuses the write of turn/interrupt, as a connection that is gone would.
    steer_delay answers each turn/steer that many seconds late; steer_error ends the wait with that RPC error; each
    answer names the turn the text joined, as Codex does. steers records the turn/steer requests the process got,
    in order. start_delay sends the reply to turn/start and turn/started that many seconds late while the turn is
    already open, so the worker has no turn id yet; use it with hold, and end the turn by hand.
    """

    def __init__(self, *, tool_status: str = "ready", hold: bool = False, crash_on_turn: bool = False,
                 deaf: bool = False, tool_statuses: tuple[str, ...] = (), error_lines: tuple[str, ...] = (),
                 interrupt_delay: float = 0.0, refuse_unload: bool = False, spawn_on_turn: bool = False,
                 refuse_interrupt: bool = False, interrupt_ends: bool = True, steer_delay: float = 0.0,
                 steer_error: dict | None = None, start_delay: float = 0.0) -> None:
        self.tool_status = tool_status
        self.tool_statuses = list(tool_statuses)
        self.hold = hold
        self.crash_on_turn = crash_on_turn
        self.deaf = deaf  # Ignore turn/interrupt, as a turn that hangs would.
        self.refuse_interrupt = refuse_interrupt  # Refuse the write of turn/interrupt, as a lost connection would.
        self.interrupt_ends = interrupt_ends  # End the turn an interrupt named, or leave that to the test.
        self.interrupt_delay = interrupt_delay
        self.refuse_unload = refuse_unload
        self.error_lines = error_lines
        self.spawn_on_turn = spawn_on_turn
        self.steer_delay = steer_delay
        self.start_delay = start_delay
        self.timers: list[threading.Timer] = []  # The late answers that are still on their way.
        self.steer_error = steer_error
        self.steers: list[dict] = []  # The turn/steer requests the process got, in order.
        self.children: list[tuple[str, str]] = []  # The thread of each helper it named, and the turn it runs.
        self.sent: list[dict] = []
        self.lines: queue.Queue[str] = queue.Queue()
        self.stdin = self
        self.stdout = self
        self.stderr = _Errors()
        self.returncode: int | None = None
        self.turns = 0
        self.open_turns: dict[str, str] = {}  # turn id -> thread id

    def methods(self, name: str) -> list[dict]:
        return [message for message in self.sent if message.get("method") == name]

    def interrupts(self) -> tuple[tuple[str, str], ...]:
        """The turns the process was asked to stop, as (thread, turn), in the order it got them."""
        return tuple((call["params"]["threadId"], call["params"]["turnId"]) for call in self.methods("turn/interrupt"))

    def emit(self, **message) -> None:
        self.lines.put(json.dumps(message) + "\n")

    def write(self, line: str) -> int:
        message = json.loads(line)
        if self.refuse_interrupt and message.get("method") == "turn/interrupt":
            # Nothing is recorded: a write that did not go out never reached the process.
            raise OSError("the write did not go out")
        self.sent.append(message)
        method, params, request_id = message.get("method"), message.get("params") or {}, message.get("id")
        if request_id is None:
            return len(line)
        if method in ("thread/start", "thread/resume"):
            thread_id = params.get("threadId") or str(uuid.uuid4())
            self.emit(id=request_id, result={"thread": {"id": thread_id}})
            status = self.tool_statuses.pop(0) if self.tool_statuses else self.tool_status
            for name in server.live_tool_programs():
                self.emit(method="mcpServer/startupStatus/updated",
                          params={"name": name, "status": status, "threadId": thread_id})
        elif method == "turn/start":
            self.start_turn(request_id, params["threadId"])
        elif method == "turn/interrupt" and self.deaf:
            pass
        elif method == "turn/interrupt":
            self.emit(id=request_id, result={})
            thread_id = self.open_turns.pop(params["turnId"], params["threadId"])
            if self.interrupt_ends:
                completed = partial(self.emit, method="turn/completed", params={
                    "threadId": thread_id, "turn": {"id": params["turnId"], "status": "interrupted"}})
                if self.interrupt_delay:
                    threading.Timer(self.interrupt_delay, completed).start()
                else:
                    completed()
        elif method == "thread/unsubscribe" and self.refuse_unload:
            self.emit(id=request_id, error={"code": -32000, "message": "Unload refused"})
        elif method == "thread/unsubscribe":
            self.emit(id=request_id, result={})
            self.emit(method="thread/closed", params={"threadId": params["threadId"]})
        elif method == "turn/steer":
            self.steers.append(message)
            # Codex answers a steer by naming the turn the text joined; an empty result would read as no answer.
            accepted = {"result": {"turn": {"id": params.get("expectedTurnId")}}}
            answer = partial(self.emit, id=request_id,
                             **({"error": self.steer_error} if self.steer_error else accepted))
            if self.steer_delay:
                self.timers.append(threading.Timer(self.steer_delay, answer))
                self.timers[-1].start()
            else:
                answer()
        else:
            self.emit(id=request_id, result={})
        return len(line)

    def answer_steer_now(self) -> None:
        """Give the late answer to turn/steer now, so a test can look at the state before it, however slow it runs."""
        timer = self.timers[-1]
        timer.cancel()
        timer.function()

    def start_turn(self, request_id, thread_id: str) -> None:
        self.turns += 1
        turn = {"id": f"live-turn-{self.turns}"}
        if self.start_delay:
            named = partial(self.emit, id=request_id, result={"turn": turn})
            started = partial(self.emit, method="turn/started", params={"threadId": thread_id, "turn": turn})
            self.timers.append(threading.Timer(self.start_delay, lambda: (named(), started())))
            self.timers[-1].start()
        else:
            self.emit(id=request_id, result={"turn": turn})
            self.emit(method="turn/started", params={"threadId": thread_id, "turn": turn})
        if self.spawn_on_turn:
            self.spawn_helper(thread_id, turn["id"])
        if self.crash_on_turn:
            threading.Thread(target=self.crash, daemon=True).start()
            return
        if self.hold:
            self.open_turns[turn["id"]] = thread_id
            return
        self.answer(thread_id, turn["id"])

    def spawn_helper(self, thread_id: str, turn_id: str) -> str:
        """Name one helper of this thread with a completed spawn item, then start the turn it runs. Return its thread.

        The helper's turn stays open until the test ends it: a message can detach while its helper still runs.
        """
        count = len(self.children) + 1
        child = f"live-child-{count}"
        self.emit(method="item/completed", params={"threadId": thread_id, "turnId": turn_id, "item": {
            "id": f"live-spawn-{count}", "type": "collabAgentToolCall", "tool": "spawnAgent",
            "senderThreadId": thread_id, "receiverThreadIds": [child], "prompt": "Check the porch light"}})
        helper_turn = {"id": f"live-child-turn-{count}"}
        self.open_turns[helper_turn["id"]] = child
        self.emit(method="turn/started", params={"threadId": child, "turn": helper_turn})
        self.children.append((child, helper_turn["id"]))
        return child

    def answer(self, thread_id: str, turn_id: str) -> None:
        """End a turn with an answer."""
        self.open_turns.pop(turn_id, None)
        self.emit(method="item/completed", params={"threadId": thread_id, "turnId": turn_id, "item": {
            "id": f"answer-{self.turns}", "type": "agentMessage", "phase": "final_answer",
            "text": json.dumps({"status": "completed", "summary": f"Answer {self.turns}"})}})
        self.emit(method="turn/completed", params={
            "threadId": thread_id, "turn": {"id": turn_id, "status": "completed"}})

    def crash(self) -> None:
        """Write error_lines to the error output, then end the output once the host has read them.

        On a thread of its own: the worker writes turn/start under the lock that the host's error reader takes.
        """
        for line in self.error_lines:
            self.stderr.lines.put(line + "\n")
        self.stderr.lines.join()
        self.lines.put("")

    def readline(self) -> str:
        return self.lines.get(timeout=10)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15
        self.lines.put("")
        self.stderr.lines.put("")

    kill = terminate


class _Errors:
    """The error output of the fake: the lines put in it, then an end when the process stops."""

    def __init__(self) -> None:
        self.lines: queue.Queue[str] = queue.Queue()
        self.taken = False

    def readline(self) -> str:
        # A line counts as read (lines.join) when the reader comes back for the next one: it has stored it then.
        if self.taken:
            self.taken = False
            self.lines.task_done()
        try:
            line = self.lines.get(timeout=10)
        except queue.Empty:
            return ""
        self.taken = True
        return line


# An invented live model list: (model id, display name, reasoning levels).
INVENTED_LIVE_MODELS = (server.ChatModel("invented-default-model", "Invented Default", ("low", "medium", "high")),)


class LiveExchangeCase:
    """The setup both parts share: the patched worker, the fake live process, and the ways to run a chat.

    It holds no test of its own, so no test runs from it, and none runs twice.
    """

    def wait_for_late_answers(self) -> None:
        """No test may leave a thread behind, also one that ends before its late answer."""
        for process in [*self.spawned, *self.started_alone]:
            for timer in getattr(process, "timers", []):
                timer.join(10)

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name in ["running_processes", "approval_sessions", "task_activity", "admin_cache"]:
            self.stack.enter_context(patch.object(server.state, name, {}))
        self.options = {**server.state.default_options, "local_docs": False, "task_timeout_seconds": 30,
                        "config_check": False, "auto_save_lovelace": False}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.stack.enter_context(patch.object(server.store, "task_dir", return_value=self.root / "tasks" / "task"))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.agents = self.root / "AGENTS.md"
        self.agents.write_text("House rules, version 1.\n", encoding="utf-8")
        self.stack.enter_context(patch.object(server.paths, "legacy_agents_path", self.agents))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server.store, "save_index"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "fire_ha_event", return_value=(True, "")))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "notify_permission_async"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        # A worker of its own: the runtime rows of the helpers start empty here, as after a restart.
        self.stack.enter_context(patch.object(server, "helper_tracker", helper_activity.HelperTracker()))
        (self.root / "codex").mkdir()
        (self.root / "codex" / "auth.json").write_text("{}", encoding="utf-8")  # Signed in: invented content.
        self.host = server.make_live_codex(**LIMITS)
        self.addCleanup(self.host.close)
        self.stack.enter_context(patch.object(server.state, "live_codex", self.host))
        self.spawned: list[LiveCodex] = []
        self.next_live = LiveCodex
        self.stack.enter_context(patch.object(server, "spawn_live_process", side_effect=self.spawn))
        self.started_alone: list[StubAppServer] = []
        self.addCleanup(self.wait_for_late_answers)
        self.stack.enter_context(patch.object(server.subprocess, "Popen", side_effect=self.start_alone))
        self.turn = 0
        self.runners: list[threading.Thread] = []  # The message threads the cases started, so a case can wait them out.

    def spawn(self, args, env):
        process = self.next_live()
        self.spawned.append(process)
        return process

    def start_alone(self, *args, **kwargs):
        """The start path of today: a process for one exchange."""
        process = StubAppServer("019fc242-910a-7c92-a17d-54c014e19fc4",
                                {"status": "completed", "summary": "Answer on its own process"})
        self.started_alone.append(process)
        return process

    def message(self, session_id=None, model=None, fast=None, task_id: str = "task") -> dict:
        """Queue one message in the chat and run it, as start_background_task does; model and fast as the turn
        resolved them (fast left out of the settings when None, as in a turn saved before Fast mode existed), and
        task_id for a chat other than the first one this class runs."""
        self.turn += 1
        turn_id = f"worker-turn-{self.turn}"
        task = server.state.tasks.setdefault(task_id, {"task_id": task_id, "turns": []})
        task.update(status="queued", current_turn_id=turn_id, cancellation_requested=False)
        turn = {"turn_id": turn_id, "message": f"Message {self.turn}"}
        if model:
            turn["execution_settings"] = {"model": model, "reasoning_effort": "medium"}
            if fast is not None:
                turn["execution_settings"]["fast"] = fast
        task["turns"].append(turn)
        server.run_task(task_id, f"Message {self.turn}", session_id)
        return dict(server.state.tasks[task_id])

    def log(self) -> str:
        path = server.get_task_dir("task") / "codex.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def wait_for(self, condition, seconds: float = 5.0) -> None:
        stop = threading.Event()
        for _ in range(int(seconds / 0.02)):
            if condition():
                return
            stop.wait(0.02)
        self.fail("the condition did not come true in time")


class LiveExchangeTests(LiveExchangeCase, unittest.TestCase):
    """Run the real run_task with the worker's host on a fake live process."""

    def test_follow_up_is_one_turn_on_the_same_process(self):
        first = self.message()
        self.assertEqual(first["status"], "completed", first.get("error"))
        session_id = first["session_id"]
        second = self.message(session_id)
        self.assertEqual(second["status"], "completed", second.get("error"))
        self.assertEqual(len(self.spawned), 1)
        live = self.spawned[0]
        self.assertEqual(len(live.methods("initialize")), 1)
        self.assertEqual(len(live.methods("thread/start")), 1)
        self.assertEqual(live.methods("thread/resume"), [])
        self.assertEqual([turn["params"]["threadId"] for turn in live.methods("turn/start")], [session_id] * 2)
        self.assertEqual(self.started_alone, [])
        self.assertIsNone(live.returncode, "the live process stays up after the exchange")
        self.assertEqual(self.host.live_chats(), ["task"])
        self.assertNotIn("task", server.state.running_processes)

    def test_remote_control_releases_threads(self):
        cases = (
            ("off", False, False, False, False),
            ("on", True, True, False, False),
            ("unload refused", True, True, True, False),
            ("turned on with two loaded chats", False, False, False, True),
        )
        for label, saved, enabled, refuse_unload, turn_on in cases:
            remote = server.make_remote_host()
            remote.state_path = self.root / "remote_control.json"
            remote.state_path.write_text(json.dumps({"enabled": saved}), encoding="utf-8")
            with self.subTest(label=label), patch.dict(server.state.tasks, clear=True), \
                    patch.object(server, "remote_control_supervisor", remote), \
                    patch.object(server, "begin_shared_handoff"):  # No host listens here; the page stays as it is.
                self.host.close()
                self.host = server.make_live_codex(**LIMITS)
                server.state.live_codex = self.host
                self.addCleanup(self.host.close)
                self.spawned.clear()
                self.next_live = lambda: LiveCodex(refuse_unload=refuse_unload)
                first = self.message()
                self.assertEqual(first["status"], "completed")
                live = self.spawned[0]
                session_id = first["session_id"]
                if turn_on:
                    working_id = self.host.wake("working", {}, server.live_tool_programs())
                    try:
                        with server.state.lock:
                            self.host.chat("working").turn_running = True

                        def start():
                            remote.state_path.write_text(json.dumps({"enabled": True}), encoding="utf-8")
                            return {"state": "starting"}

                        with patch.object(server.remote_control_supervisor, "start", side_effect=start), patch.object(
                            server, "ingress_admin", return_value=({"user_id": "fixture-admin"}, "")
                        ):
                            response = server.app.test_client().post(
                                "/remote-control/start",
                                headers={"X-Ingress-Path": "/api/hassio_ingress/test"},
                                environ_overrides={"REMOTE_ADDR": server.INGRESS_PROXY_IP},
                            )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(self.host.live_chats(), ["working"])
                        self.assertNotEqual(working_id, session_id)
                    finally:
                        with server.state.lock:
                            self.host.chat("working").turn_running = False
                self.assertEqual(
                    [call["params"]["threadId"] for call in live.methods("thread/unsubscribe")],
                    [session_id] if enabled or turn_on else [],
                )
                self.assertEqual(self.host.restart_due, refuse_unload)
                second = self.message(session_id)
                self.assertEqual(second["status"], "completed")
                self.assertEqual(second["session_id"], session_id)
                self.assertEqual(self.started_alone, [])
                if (enabled and not refuse_unload) or turn_on:
                    self.assertEqual(
                        [call["params"]["threadId"] for call in live.methods("thread/resume")], [session_id]
                    )

    def test_an_idle_unload_waits_for_a_live_helper(self):
        """Remote Control release keeps a chat loaded while a helper of it still runs, and can release it once the
        helper's row settles; this wait is apart from the admission of the next message, so a follow-up still attaches."""
        tracker = helper_activity.HelperTracker()
        tracker.rows.append(helper_activity.HelperRow(chat_id="task", child_id="child-1", turn_id="w-1",
                                                      label="c", started=0.0))
        paused: list[str] = []

        class IdleChat:
            working = False

        class FakeHost:
            def chat(self, task_id):
                return IdleChat()

            def pause(self, task_id, **_kwargs):
                paused.append(task_id)

            def request_restart(self, reason):
                pass

        with patch.object(server, "helper_tracker", tracker), patch.object(server.state, "live_codex", FakeHost()):
            server.release_live_chat("task")
            self.assertEqual(paused, [])  # The helper is still running: the chat stays loaded.
            tracker.settle("task")
            server.release_live_chat("task")
            self.assertEqual(paused, ["task"])  # The row settled: the idle unload releases the chat.

    def test_option_off_starts_codex_for_each_message(self):
        self.options["warm_start"] = False
        for _ in range(2):
            self.assertEqual(self.message()["status"], "completed")
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.started_alone), 2)
        self.assertFalse(self.host.running())

    def test_signed_out_starts_codex_for_the_message(self):
        (self.root / "codex" / "auth.json").unlink()
        self.assertEqual(self.message()["status"], "completed")
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.started_alone), 1)

    def test_failed_tool_programs_fall_back_to_a_process_for_the_message(self):
        self.next_live = lambda: LiveCodex(tool_status="failed")
        task = self.message()
        self.assertEqual(task["status"], "completed")
        self.assertEqual(len(self.started_alone), 1)
        self.assertIn("The live Codex process could not take this message (tool programs failed", self.log())
        self.assertEqual(self.spawned[0].methods("turn/start"), [], "no turn ran on the live process")

    def test_changed_agents_file_restarts_the_process_before_the_next_message(self):
        session_id = self.message()["session_id"]
        self.agents.write_text("House rules, version 2.\n", encoding="utf-8")
        with patch("builtins.print") as printed:
            self.assertEqual(self.message(session_id)["status"], "completed")
        self.assertEqual(len(self.spawned), 2)
        old, new = self.spawned
        self.assertIsNotNone(old.returncode, "the old process was stopped")
        self.assertEqual(old.methods("turn/start")[1:], [], "the second message did not run on the old process")
        self.assertEqual(new.methods("thread/resume")[0]["params"]["threadId"], session_id)
        self.assertEqual(len(new.methods("turn/start")), 1)
        lines = " ".join(str(call.args[0]) for call in printed.call_args_list)
        self.assertIn("restart due, changed: rules", lines)
        self.assertNotIn("version 2", lines, "the log names the row, never its value")

    def test_crash_fails_the_running_message_and_the_next_one_gets_a_new_process(self):
        # Only the first process crashes: the host starts the next one at once, before this test goes on.
        self.next_live = lambda: LiveCodex(crash_on_turn=not self.spawned)
        crashed = self.message()
        self.assertEqual(crashed["status"], "failed")
        self.assertEqual(self.started_alone, [], "a turn that started is never run a second time")
        self.assertEqual(self.message()["status"], "completed")
        self.assertEqual(len(self.spawned), 2)

    def test_timeout_interrupts_only_the_turn(self):
        self.options["task_timeout_seconds"] = 1
        self.next_live = lambda: LiveCodex(hold=True)
        task = self.message()
        self.assertEqual(task["status"], "failed")
        self.assertIn("timed out", task["summary"])
        live = self.spawned[0]
        self.assertEqual(len(live.methods("turn/interrupt")), 1)
        self.assertIsNone(live.returncode, "the process stays up for the other chats")
        self.assertFalse(self.host.restart_due)
        self.assertEqual(self.host.live_chats(), ["task"])

    def test_a_turn_that_does_not_stop_gets_a_new_process(self):
        self.options["task_timeout_seconds"] = 1
        self.next_live = lambda: LiveCodex(hold=True, deaf=True)
        # codex_host.cancel waits 10 seconds for the interrupted turn; the test waits half a second.
        self.stack.enter_context(patch.object(self.host, "cancel", partial(self.host.cancel, timeout=0.5)))
        self.assertEqual(self.message()["status"], "failed")
        self.assertEqual(len(self.spawned[0].methods("turn/interrupt")), 1)
        # The restart was due when the exchange ended, and no other chat worked: it ran at once.
        self.assertIsNotNone(self.spawned[0].returncode, "the process with the hung turn was stopped")
        self.assertEqual(len(self.spawned), 2)

    def test_cancel_interrupts_only_the_turn_and_tidies_after_it_ends(self):
        self.next_live = lambda: LiveCodex(hold=True, interrupt_delay=0.5)
        tidied: list[bool] = []  # For each tidy of secret copies: whether the chat's turn was still running.
        drop = server.drop_credential_backups
        self.stack.enter_context(patch.object(server, "drop_credential_backups", side_effect=lambda path: (
            tidied.append(self.host.chat("task").turn_running), drop(path))[1]))
        runner = threading.Thread(target=self.message)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        response = server.app.test_client().post("/tasks/task/cancel", headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(tidied, [], "the cancel route leaves the tidy to the end of the turn")
        runner.join(10)
        self.assertFalse(runner.is_alive())
        live = self.spawned[0]
        self.assertEqual([call["params"]["threadId"] for call in live.methods("turn/interrupt")],
                         [live.methods("turn/start")[0]["params"]["threadId"]])
        self.assertEqual(tidied, [False], "one tidy, after the turn ended")
        self.assertEqual(server.state.tasks["task"]["status"], "cancelled")
        self.assertIsNone(live.returncode, "the process stays up for the other chats")
        self.assertFalse(self.host.restart_due)
        self.assertEqual(self.host.live_chats(), ["task"])
        self.assertEqual(self.started_alone, [])

    def test_cancel_before_codex_answers_turn_start_interrupts_the_turn(self):
        held: list[partial] = []  # The turn/start that Codex has not answered yet.

        def next_live():
            live = LiveCodex(hold=True)
            start_turn = live.start_turn
            live.start_turn = lambda *call: held.append(partial(start_turn, *call))
            return live

        self.next_live = next_live
        # Shorter than the join below, so a turn that gets no interrupt fails this test and leaves no thread behind.
        self.stack.enter_context(patch.object(self.host, "cancel", partial(self.host.cancel, timeout=3)))
        runner = threading.Thread(target=self.message)
        runner.start()
        self.wait_for(lambda: held)
        response = server.app.test_client().post(
            "/tasks/task/cancel", headers={"Authorization": f"Bearer {server.api_token()}"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        live = self.spawned[0]
        self.assertEqual(live.methods("turn/interrupt"), [], "the turn has no id yet")
        held[0]()
        runner.join(10)
        self.assertFalse(runner.is_alive())
        self.assertEqual([call["params"]["turnId"] for call in live.methods("turn/interrupt")], ["live-turn-1"])
        self.assertEqual(server.state.tasks["task"]["status"], "cancelled")
        self.assertFalse(self.host.restart_due)
        self.assertEqual(len(self.spawned), 1, "the process stays up for the other chats")

    def test_an_old_sign_in_refusal_in_the_log_is_not_about_a_new_sign_in(self):
        self.stack.enter_context(patch.dict(
            server.state.sign_in_check, {"result": "", "auth_signature": None, "checked_at": ""}))
        refusal = "workspace routing discovery unauthorized (401)"
        self.next_live = lambda: LiveCodex(
            crash_on_turn=True, error_lines=("invented failure: model gone" if self.spawned else refusal,))
        self.assertEqual(self.message()["status"], "failed")
        self.assertEqual(server.sign_in_server_state()["result"], "rejected")
        self.wait_for(lambda: len(self.spawned) == 2)  # The host starts a new process after the crash.
        (self.root / "codex" / "auth.json").write_text('{"invented": "a new sign-in"}', encoding="utf-8")
        self.assertEqual(self.message()["status"], "failed")
        self.assertIn(refusal, self.log())
        self.assertEqual(server.sign_in_server_state()["result"], "unchecked")

    def test_stall_interrupts_only_the_turn(self):
        self.options["task_stall_seconds"] = 1
        self.next_live = lambda: LiveCodex(hold=True)
        self.stack.enter_context(patch.object(server, "wait_for_exchange",
                                              partial(server.wait_for_exchange, poll=0.1)))
        task = self.message()
        self.assertEqual(task["status"], "failed")
        self.assertIn("stopped responding", task["summary"])
        live = self.spawned[0]
        self.assertEqual(len(live.methods("turn/interrupt")), 1)
        self.assertIsNone(live.returncode, "the process stays up for the other chats")
        self.assertFalse(self.host.restart_due)
        self.assertEqual(self.host.live_chats(), ["task"])
        self.assertIn("No activity from Codex for 1 seconds", self.log())

    def test_a_failed_message_gets_the_error_output_of_the_live_process(self):
        self.next_live = lambda: LiveCodex(crash_on_turn=True, error_lines=("invented failure: model gone",))
        self.assertEqual(self.message()["status"], "failed")
        lines = [line for line in self.log().splitlines() if "invented failure: model gone" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("stderr", lines[0])

    def test_after_one_failed_start_the_next_message_runs_on_the_live_process(self):
        self.next_live = lambda: LiveCodex(tool_statuses=("failed",))
        first = self.message()
        self.assertEqual(first["status"], "completed")
        self.assertEqual(len(self.started_alone), 1, "the first message took the start path")
        second = self.message(first["session_id"])
        self.assertEqual(second["status"], "completed", second.get("error"))
        self.assertEqual(len(self.started_alone), 1, "the second message ran on the live process")
        live = self.spawned[0]
        self.assertEqual([turn["params"]["threadId"] for turn in live.methods("turn/start")], [first["session_id"]])
        self.assertNotIn("holds another conversation", self.log())

    def test_a_chat_in_another_conversation_never_runs_on_the_loaded_thread(self):
        loaded = self.message()["session_id"]
        other = "019fc242-910a-7c92-a17d-54c014e19fc5"  # Invented: the chat went on in this thread elsewhere.
        self.assertEqual(self.message(other)["status"], "completed")
        live = self.spawned[0]
        self.assertEqual([turn["params"]["threadId"] for turn in live.methods("turn/start")], [loaded, other])
        self.assertIn(loaded, [call["params"]["threadId"] for call in live.methods("thread/unsubscribe")])
        self.assertEqual(live.methods("thread/resume")[-1]["params"]["threadId"], other)
        self.assertEqual(self.started_alone, [])

    def test_a_model_change_reaches_a_chat_that_is_live(self):
        session_id = self.message(model="invented-model-a")["session_id"]
        second = self.message(session_id, model="invented-model-b")
        self.assertEqual(second["status"], "completed", second.get("error"))
        live = self.spawned[0]
        self.assertEqual([turn["params"]["model"] for turn in live.methods("turn/start")],
                         ["invented-model-a", "invented-model-b"])
        self.assertEqual(live.methods("thread/resume"), [], "the chat stays loaded")
        self.assertEqual(self.started_alone, [])

    def test_a_chat_set_back_to_the_default_model_names_it(self):
        session_id = self.message(model="invented-model-a")["session_id"]
        with patch.object(server.model_settings_engine, "codex_default_model", return_value="invented-default-model"), \
                patch.object(server, "live_models", return_value=INVENTED_LIVE_MODELS):
            self.assertEqual(self.message(session_id, model="default")["status"], "completed")
        turns = self.spawned[0].methods("turn/start")
        self.assertEqual([turn["params"]["model"] for turn in turns], ["invented-model-a", "invented-default-model"])

    def test_each_turn_names_its_service_tier_when_the_model_has_fast(self):
        # Codex keeps a turn's tier for the turns after it, so turning Fast off must send null, not nothing.
        session_id = self.message(model="invented-model-a", fast=True)["session_id"]
        self.message(session_id, model="invented-model-a", fast=False)
        self.message(session_id, model="invented-model-a")
        turns = [turn["params"] for turn in self.spawned[0].methods("turn/start")]
        self.assertEqual(turns[0]["serviceTier"], "priority")
        self.assertIn("serviceTier", turns[1])
        self.assertIsNone(turns[1]["serviceTier"])
        # Settings saved before Fast mode existed, or a model without it: the field is left out.
        self.assertNotIn("serviceTier", turns[2])

    def test_the_default_names_no_service_tier_before_the_cli_named_its_pick(self):
        # A chat that chose nothing resolves to fast None here (turn_fast): Codex runs its own pick, which may run on
        # Fast by default, so the turn must not name the standard tier.
        with patch.object(server.model_settings_engine, "codex_default_model", return_value=""):
            self.assertEqual(self.message(model="default")["status"], "completed")
        turn = self.spawned[0].methods("turn/start")[0]["params"]
        self.assertNotIn("model", turn)
        self.assertNotIn("serviceTier", turn)

    def test_the_owners_fast_choice_reaches_a_turn_that_names_no_model(self):
        # The owner pressed the lightning button: the choice holds even before Codex named its pick.
        with patch.object(server.model_settings_engine, "codex_default_model", return_value=""):
            session_id = self.message(model="default", fast=True)["session_id"]
            self.message(session_id, model="default", fast=False)
        turns = [turn["params"] for turn in self.spawned[0].methods("turn/start")]
        self.assertNotIn("model", turns[0])
        self.assertEqual(turns[0]["serviceTier"], "priority")
        self.assertIn("serviceTier", turns[1])
        self.assertIsNone(turns[1]["serviceTier"])

    def test_the_default_names_no_model_when_the_worker_does_not_know_the_cli_pick(self):
        # A pick that is not a model id either model list has.
        with patch.object(server.model_settings_engine, "codex_default_model", return_value="Invented Display Name"), \
                patch.object(server, "live_models", return_value=INVENTED_LIVE_MODELS):
            self.assertEqual(self.message(model="default")["status"], "completed")
        self.assertNotIn("model", self.spawned[0].methods("turn/start")[0]["params"])


class SteerStub(StubAppServer):
    """A stub that answers turn/steer, as the live fake does, with the answer the case gives."""

    def __init__(self, *args, steer_delay: float = 0.0, steer_error: dict | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.steer_delay = steer_delay
        self.timers: list[threading.Timer] = []  # The late answers that are still on their way.
        self.steer_error = steer_error

    def write(self, line: str) -> int:
        message = json.loads(line)
        if message.get("method") == "turn/steer":
            # The parent's write records every other request; this branch answers its own, so it records this one.
            self.requests.append(message)
            def answer():
                # Codex answers a steer by naming the turn the text joined; an empty result would read as no answer.
                expected = (message.get("params") or {}).get("expectedTurnId")
                self.emit(id=message["id"],
                          **({"error": self.steer_error} if self.steer_error else {"result": {"turn": {"id": expected}}}))
            if self.steer_delay:
                self.timers.append(threading.Timer(self.steer_delay, answer))
                self.timers[-1].start()
            else:
                answer()
            return len(line)
        return super().write(line)


class LiveSteerTests(LiveExchangeCase, unittest.TestCase):
    """Steering the running turn through the worker's own route, on the live process and on a process of its own."""

    def setUp(self):
        super().setUp()
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server.state, "message_queue", []))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))

    def steer_post(self, task_id: str, turn_id: str, submission_id: str, **body):
        """Send one steer submission through the worker's own route."""
        return server.app.test_client().post(
            f"/tasks/{task_id}/steer", headers={"Authorization": f"Bearer {server.api_token()}"},
            json={"turn_id": turn_id, "submission_id": submission_id, **body})

    def wait_for_worker_turn(self, task_id: str = "task") -> None:
        """Wait until the worker itself has the id of the chat's Codex turn, not only the fake process.

        The fake opens a turn before the worker's reader thread has read the turn's lines; a send in that gap finds
        no running turn and is refused, which is correct product behavior. Under the session's lock, as the steer
        check reads them, this waits for the turn half of that check: the turn running, with its thread and its
        turn id. The steer check also wants the session open and active; in these cases the fake holds the turn
        open until the test ends it, so the session stays so.
        """
        def has_turn(session) -> bool:
            with session.lock:
                return session.turn_running and session.thread_id and session.turn_id

        self.wait_for(lambda: (session := server.state.approval_sessions.get(task_id)) is not None
                      and has_turn(session))

    def test_a_steer_on_the_live_process_is_recorded_on_the_running_turn(self):
        """The added text goes to the turn that runs now; its delivery record stays on the source turn, in memory
        and in task.json, the outcome and resulting actions reach the ordinary activity history, and the turn finishes."""
        self.next_live = lambda: LiveCodex(hold=True)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        response = self.steer_post("task", task["current_turn_id"], "sub-1", text="Also check the porch light")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "delivered to the running turn")
        steer_call, = live.methods("turn/steer")
        self.assertEqual(steer_call["params"]["input"], [{"type": "text", "text": "Also check the porch light"}])
        self.assertEqual(steer_call["params"]["expectedTurnId"], codex_turn)
        record, = task_store.steer_records(server.state.tasks["task"]["turns"][0])
        self.assertEqual((record["submission_id"], record["state"]), ("sub-1", "delivered to the running turn"))
        saved = json.loads((server.get_task_dir("task") / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(task_store.steer_records(saved["turns"][0])[0]["text"], "Also check the porch light")
        # A resulting action of the steered turn is reported through the ordinary activity history.
        live.emit(method="item/completed", params={"threadId": thread_id, "turnId": codex_turn, "item": {
            "id": "cmd-after-steer", "type": "commandExecution", "command": "ha core check", "exitCode": 0,
            "aggregatedOutput": "ok"}})
        self.wait_for(lambda: any("ha core check" in step["text"]
                                  for step in server.state.task_activity["task"]["steps"]))
        steps = [step["text"] for step in server.state.task_activity["task"]["steps"]]
        self.assertIn("Delivered the added text to the running turn: Also check the porch light", steps)
        # The turn goes on: the test ends it, and the exchange finishes as it would have.
        live.answer(thread_id, codex_turn)
        runner.join(10)
        self.assertEqual(server.state.tasks["task"]["status"], "completed")
        reloaded = server.app.test_client().get(
            "/tasks/task", headers={"Authorization": f"Bearer {server.api_token()}"}).json["task"]
        self.assertEqual(task_store.steer_records(reloaded["turns"][0])[0]["state"], "delivered to the running turn")

    def test_a_send_now_waits_for_the_workers_own_turn_id(self):
        """The fake answers a turn's start late, as a busy Codex would: the turn is open in the fake, but the
        worker's session has no turn id until its reader has taken those lines, and a send in that gap is refused.
        The case waits for the worker's own turn id before it sends; this test holds that wait in place."""
        self.next_live = lambda: LiveCodex(hold=True, start_delay=0.3)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        response = self.steer_post("task", task["current_turn_id"], "sub-1", text="Also check the porch light")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json["state"], "delivered to the running turn")
        steer_call, = live.methods("turn/steer")
        self.assertEqual(steer_call["params"]["expectedTurnId"], codex_turn)
        live.answer(thread_id, codex_turn)
        runner.join(10)
        self.assertEqual(server.state.tasks["task"]["status"], "completed")

    def test_a_steer_on_a_process_of_its_own_is_recorded(self):
        """With the live process off, the exchange runs on a process of its own; the added text reaches its turn
        there, and the delivery record stays on the source turn."""
        self.options["warm_start"] = False
        stubs: list[SteerStub] = []

        def start_alone(*args, **kwargs):
            stub = SteerStub("019fc242-910a-7c92-a17d-54c014e19fc4", hold=True)
            stubs.append(stub)
            return stub

        with patch.object(server.subprocess, "Popen", side_effect=start_alone):
            runner = threading.Thread(target=self.message, daemon=True)
            runner.start()
            self.wait_for(lambda: stubs and stubs[0].started.is_set())
            self.wait_for_worker_turn()
            stub = stubs[0]
            task = server.state.tasks["task"]
            response = self.steer_post("task", task["current_turn_id"], "sub-1", text="Also check the porch light")
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            self.assertEqual(response.json["state"], "delivered to the running turn")
            steer_call, = [message for message in stub.requests if message.get("method") == "turn/steer"]
            self.assertEqual(steer_call["params"]["input"], [{"type": "text", "text": "Also check the porch light"}])
            record, = task_store.steer_records(server.state.tasks["task"]["turns"][0])
            self.assertEqual(record["state"], "delivered to the running turn")
            # End the turn and let the exchange finish.
            context = {"threadId": stub.session_id, "turnId": SteerStub.turn_id}
            stub.emit(method="item/completed", params={**context, "item": {
                "id": "final", "type": "agentMessage", "phase": "final_answer",
                "text": json.dumps({"status": "completed", "summary": "Done"})}})
            stub.emit(method="turn/completed", params={
                "threadId": stub.session_id, "turn": {"id": SteerStub.turn_id, "status": "completed"}})
            runner.join(10)
            self.assertEqual(server.state.tasks["task"]["status"], "completed")

    def test_two_chats_at_once_steer_their_own_turns(self):
        """Two chats running at once on one live process: each added text goes to its own turn, and each delivery
        record stays on its own source turn."""
        self.next_live = lambda: LiveCodex(hold=True)
        first = threading.Thread(target=self.message, daemon=True)
        first.start()
        self.wait_for(lambda: self.spawned and len(self.spawned[0].open_turns) == 1)
        self.wait_for_worker_turn("task")
        second = threading.Thread(target=lambda: self.message(task_id="other"), daemon=True)
        second.start()
        self.wait_for(lambda: len(self.spawned[0].open_turns) == 2)
        self.wait_for_worker_turn("other")
        live = self.spawned[0]
        task_a, task_b = server.state.tasks["task"], server.state.tasks["other"]
        response_a = self.steer_post("task", task_a["current_turn_id"], "sub-1", text="For the first chat")
        response_b = self.steer_post("other", task_b["current_turn_id"], "sub-1", text="For the second chat")
        self.assertEqual((response_a.status_code, response_b.status_code), (200, 200))
        self.assertEqual((response_a.json["state"], response_b.json["state"]),
                         ("delivered to the running turn", "delivered to the running turn"))
        self.assertEqual([call["params"]["input"][0]["text"] for call in live.methods("turn/steer")],
                         ["For the first chat", "For the second chat"])
        self.assertEqual(task_store.steer_records(task_a["turns"][0])[0]["text"], "For the first chat")
        self.assertEqual(task_store.steer_records(task_b["turns"][0])[0]["text"], "For the second chat")
        for turn_id, thread_id in list(live.open_turns.items()):
            live.answer(thread_id, turn_id)
        first.join(10)
        second.join(10)
        self.assertEqual(server.state.tasks["task"]["status"], "completed")
        self.assertEqual(server.state.tasks["other"]["status"], "completed")

    def test_the_turn_finishing_before_the_promotion_reply_holds_the_entry(self):
        """The write reached Codex. A closed turn cannot prove the text was refused."""
        self.next_live = lambda: LiveCodex(hold=True, steer_delay=1.0)
        bg = self.stack.enter_context(patch.object(server, "start_background_task"))
        self.stack.enter_context(patch.object(server, "session_available", return_value=True))
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        queued = server.app.test_client().post(
            "/tasks/task/continue", headers={"Authorization": f"Bearer {server.api_token()}"},
            json={"message": "Promoted message", "queue": True})
        self.assertEqual(queued.status_code, 202, queued.get_data(as_text=True))
        queue_id = queued.json["queue_id"]
        answers: list[dict] = []
        sender = threading.Thread(
            target=lambda: answers.append(self.steer_post(
                "task", task["current_turn_id"], "sub-1", queue_id=queue_id, revision=0).json), daemon=True)
        sender.start()
        self.wait_for(lambda: live.steers)  # Reserved and sent to Codex; its answer is a second away.
        live.answer(thread_id, codex_turn)  # The turn finishes while the promotion waits.
        sender.join(10)
        runner.join(10)
        server.start_next_queued()
        self.assertEqual(answers[0]["state"], "unconfirmed")
        self.assertEqual(task_store.steer_records(task["turns"][0])[0]["state"], "unconfirmed")
        self.assertEqual(server.state.message_queue[0]["steer"]["state"], "unconfirmed")
        bg.assert_not_called()

    def test_write_error_after_delivery_keeps_entry_until_reply(self):
        self.next_live = lambda: LiveCodex(hold=True, steer_delay=60)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        queued = server.app.test_client().post(
            "/tasks/task/continue", headers={"Authorization": f"Bearer {server.api_token()}"},
            json={"message": "Check the gate", "queue": True})
        original = live.write

        def write_then_fail(line):
            result = original(line)
            if json.loads(line).get("method") == "turn/steer":
                raise OSError("write failed")
            return result

        with patch.object(live, "write", side_effect=write_then_fail):
            response = self.steer_post("task", task["current_turn_id"], "sub-write",
                                       queue_id=queued.json["queue_id"], revision=0)
        self.assertEqual(response.json["state"], "unconfirmed")
        self.assertEqual(server.state.message_queue[0]["steer"]["state"], "unconfirmed")
        live.answer_steer_now()
        self.wait_for(lambda: not server.state.message_queue)
        self.assertEqual(task_store.steer_records(task["turns"][0])[0]["state"], "delivered to the running turn")
        live.answer(thread_id, codex_turn)
        runner.join(10)

    def test_failed_turn_save_keeps_the_queued_text(self):
        self.next_live = lambda: LiveCodex(hold=True)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        queued = server.app.test_client().post(
            "/tasks/task/continue", headers={"Authorization": f"Bearer {server.api_token()}"},
            json={"message": "Check the gate", "queue": True})
        original = task_store.atomic_json_write

        def fail_delivery(path, data):
            records = task_store.steer_records(data.get("turns", [{}])[0]) if isinstance(data, dict) else []
            if records and records[0].get("state") == "delivered to the running turn":
                raise OSError("save failed")
            return original(path, data)

        with patch.object(task_store, "atomic_json_write", side_effect=fail_delivery):
            response = self.steer_post("task", task["current_turn_id"], "sub-save",
                                       queue_id=queued.json["queue_id"], revision=0)
        self.assertEqual(response.json["state"], "unconfirmed")
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])
        saved = json.loads(server.paths.steer_queue_file.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["steer"]["state"], "unconfirmed")
        self.assertEqual(saved[0]["message"], "Check the gate")
        live.answer(thread_id, codex_turn)
        runner.join(10)

    def test_a_late_acceptance_after_timeout_is_reconciled(self):
        """A steer wait times out as unconfirmed; when Codex's acceptance arrives later on the running turn, it is
        retained, the source turn and activity update to delivered, and the unconfirmed queue entry is consumed."""
        self.next_live = lambda: LiveCodex(hold=True, steer_delay=60)
        self.stack.enter_context(patch.object(approvals, "STEER_TIMEOUT", 0.05))
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        turn_id = task["current_turn_id"]
        queued = server.app.test_client().post(
            "/tasks/task/continue", headers={"Authorization": f"Bearer {server.api_token()}"},
            json={"message": "Late accepted message", "queue": True})
        self.assertEqual(queued.status_code, 202, queued.get_data(as_text=True))
        queue_id = queued.json["queue_id"]
        session = server.state.approval_sessions["task"]
        response = self.steer_post("task", turn_id, "sub-late", queue_id=queue_id, revision=0)
        self.assertEqual((response.status_code, response.json["state"]), (200, "unconfirmed"))
        self.assertEqual(server.state.message_queue[0]["steer"]["state"], "unconfirmed")
        # The late reply from Codex reconciles the unconfirmed delivery and updates the activity.
        live.answer_steer_now()
        self.wait_for(lambda: (
            task_store.steer_records(server.state.tasks["task"]["turns"][0])[0]["state"]
            == "delivered to the running turn"
            and any(step.get("id") == "steer:sub-late" and step.get("status") == "done"
                    for step in server.state.task_activity["task"]["steps"])
        ))
        self.assertTrue(session.late_steer_replies)
        self.assertEqual(server.state.message_queue, [])
        self.assertEqual(json.loads(server.paths.message_queue_file.read_text(encoding="utf-8")), [])
        saved = json.loads((server.get_task_dir("task") / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(task_store.steer_records(saved["turns"][0])[0]["state"], "delivered to the running turn")
        steps = server.state.task_activity["task"]["steps"]
        steer_step = next(step for step in steps if step.get("id") == "steer:sub-late")
        self.assertEqual(steer_step["status"], "done")
        # Repeating the same submission after reconciliation gives back the delivered outcome.
        again = self.steer_post("task", turn_id, "sub-late", queue_id=queue_id, revision=0)
        self.assertEqual((again.status_code, again.json["state"]), (200, "delivered to the running turn"))
        live.answer(thread_id, codex_turn)
        runner.join(10)
        self.assertEqual(server.state.tasks["task"]["status"], "completed")

    def test_the_shared_transcript_shows_the_added_text_and_redacts_it(self):
        """The shared transcript shows only accepted texts beneath the original message in submission order, and
        redacts credentials in both the transcript and the activity history."""
        self.next_live = lambda: LiveCodex(hold=True)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
        self.wait_for_worker_turn()
        live = self.spawned[0]
        [(codex_turn, thread_id)] = live.open_turns.items()
        task = server.state.tasks["task"]
        # The worker's own value stands in for a credential; share redaction hides every occurrence of it.
        value = server.api_token()
        first = self.steer_post("task", task["current_turn_id"], "sub-1", text=f"Call me at {value}")
        second = self.steer_post("task", task["current_turn_id"], "sub-2", text="And check the gate")
        self.assertEqual((first.json["state"], second.json["state"]),
                         ("delivered to the running turn", "delivered to the running turn"))
        live.steer_error = {"code": -32000, "message": "Refused"}
        refused = self.steer_post("task", task["current_turn_id"], "sub-3", text="Never shown in transcript")
        self.assertEqual(refused.json["state"], "refused")
        live.answer(thread_id, codex_turn)
        runner.join(10)
        shared = server.app.test_client().get(
            "/tasks/task/share", headers={"Authorization": f"Bearer {server.api_token()}"}).get_data(as_text=True)
        self.assertNotIn(value, shared)
        self.assertNotIn("Never shown in transcript", shared)
        self.assertIn("[redacted]", shared)
        # The accepted text shows beneath the original message, in submission order.
        self.assertLess(shared.find("Message 1"), shared.find("Call me at [redacted]"))
        self.assertLess(shared.find("Call me at [redacted]"), shared.find("And check the gate"))



if __name__ == "__main__":
    unittest.main()
