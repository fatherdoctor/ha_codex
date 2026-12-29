"""run_task on the live Codex process: option on, option off, crash, restart, cancel.

The live process is a fake app-server that answers many exchanges on one connection, as `codex app-server` does.
The host is the worker's own (server.make_live_codex) with short time limits, so a failure ends in seconds.
"""

import json
import os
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
from test_server import server  # It loads server.py, which puts the worker folder on sys.path.
import helper_activity
from helper_activity import DONE, ENDED, RUNNING, STOPPED, STOPPING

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
    """

    def __init__(self, *, tool_status: str = "ready", hold: bool = False, crash_on_turn: bool = False,
                 deaf: bool = False, tool_statuses: tuple[str, ...] = (), error_lines: tuple[str, ...] = (),
                 interrupt_delay: float = 0.0, refuse_unload: bool = False, spawn_on_turn: bool = False,
                 refuse_interrupt: bool = False, interrupt_ends: bool = True) -> None:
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
        else:
            self.emit(id=request_id, result={})
        return len(line)

    def start_turn(self, request_id, thread_id: str) -> None:
        self.turns += 1
        turn = {"id": f"live-turn-{self.turns}"}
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


class LiveExchangeTests(unittest.TestCase):
    """Run the real run_task with the worker's host on a fake live process."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.tasks, clear=True))
        for name in ["running_processes", "approval_sessions", "task_activity", "admin_cache"]:
            self.stack.enter_context(patch.object(server, name, {}))
        self.options = {**server.DEFAULT_OPTIONS, "local_docs": False, "task_timeout_seconds": 30,
                        "config_check": False, "auto_save_lovelace": False}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.stack.enter_context(patch.object(server.store, "task_dir", return_value=self.root / "tasks" / "task"))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server, "CODEX_HOME", self.root / "codex"))
        self.agents = self.root / "AGENTS.md"
        self.agents.write_text("House rules, version 1.\n", encoding="utf-8")
        self.stack.enter_context(patch.object(server, "LEGACY_AGENTS_PATH", self.agents))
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
        self.stack.enter_context(patch.object(server, "live_codex", self.host))
        self.spawned: list[LiveCodex] = []
        self.next_live = LiveCodex
        self.stack.enter_context(patch.object(server, "spawn_live_process", side_effect=self.spawn))
        self.started_alone: list[StubAppServer] = []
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
        task = server.tasks.setdefault(task_id, {"task_id": task_id, "turns": []})
        task.update(status="queued", current_turn_id=turn_id, cancellation_requested=False)
        turn = {"turn_id": turn_id, "message": f"Message {self.turn}"}
        if model:
            turn["execution_settings"] = {"model": model, "reasoning_effort": "medium"}
            if fast is not None:
                turn["execution_settings"]["fast"] = fast
        task["turns"].append(turn)
        server.run_task(task_id, f"Message {self.turn}", session_id)
        return dict(server.tasks[task_id])

    def get(self, path: str) -> dict:
        """One authenticated GET of the page, as its json."""
        response = server.app.test_client().get(path, headers={"Authorization": f"Bearer {server.api_token()}"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return json.loads(response.get_data())

    def helper_rows(self, chat_id: str) -> dict:
        """The runtime helper snapshot of one chat: revision and rows keyed by originating worker turn id."""
        return server.helper_tracker.snapshot(chat_id)

    def log(self) -> str:
        path = server.get_task_dir("task") / "codex.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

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
        self.assertNotIn("task", server.running_processes)

    def test_remote_control_releases_threads(self):
        cases = (
            ("off", "0.6.0-beta.1", False, False, False, False),
            ("Gate, full version", "0.6.0", True, False, False, False),
            ("Gate, beta version", "0.6.0-beta.1", True, True, False, False),
            ("unload refused", "0.6.0-beta.1", True, True, True, False),
            ("turned on with two loaded chats", "0.6.0-beta.1", False, False, False, True),
        )
        for label, version, saved, enabled, refuse_unload, turn_on in cases:
            remote = server.make_remote_host()
            remote.state_path = self.root / "remote_control.json"
            remote.state_path.write_text(json.dumps({"enabled": saved}), encoding="utf-8")
            with self.subTest(label=label), patch.dict(server.tasks, clear=True), \
                    patch.dict(os.environ, {"ADDON_VERSION": version}), \
                    patch.object(server, "remote_control_supervisor", remote), \
                    patch.object(server, "begin_shared_handoff"):  # No host listens here; the page stays as it is.
                self.host.close()
                self.host = server.make_live_codex(**LIMITS)
                server.live_codex = self.host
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
                        with server.lock:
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
                        with server.lock:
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

        with patch.object(server, "helper_tracker", tracker), patch.object(server, "live_codex", FakeHost()):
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

    def wait_for(self, condition, seconds: float = 5.0) -> None:
        stop = threading.Event()
        for _ in range(int(seconds / 0.02)):
            if condition():
                return
            stop.wait(0.02)
        self.fail("the condition did not come true in time")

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
        self.assertEqual(server.tasks["task"]["status"], "cancelled")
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
        self.assertEqual(server.tasks["task"]["status"], "cancelled")
        self.assertFalse(self.host.restart_due)
        self.assertEqual(len(self.spawned), 1, "the process stays up for the other chats")

    def stop(self):
        """Press Stop on the chat."""
        return server.app.test_client().post(
            "/tasks/task/cancel", headers={"Authorization": f"Bearer {server.api_token()}"})

    def test_stop_ends_the_turn_when_nothing_can_be_saved(self):
        self.next_live = lambda: LiveCodex(hold=True)
        for label, stopped_before in (("the first Stop", False), ("a repeated Stop on a turn that still runs", True)):
            with self.subTest(label):
                runner = threading.Thread(target=self.message, daemon=True)
                runner.start()
                self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
                with server.lock:
                    server.tasks["task"]["cancellation_requested"] = stopped_before
                with patch.object(server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
                    response = self.stop()
                    runner.join(10)
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                self.assertFalse(runner.is_alive(), "the exchange ended")
                self.assertEqual(self.spawned[0].open_turns, {}, "Codex stopped the turn")

    def test_a_stopped_chat_keeps_its_place_until_its_turn_is_over(self):
        self.next_live = lambda: LiveCodex(hold=True, deaf=True)
        self.stack.enter_context(patch.object(self.host, "cancel", partial(self.host.cancel, timeout=0.2)))
        for number, ending in enumerate(("the turn completes", "the process is gone")):
            with self.subTest(ending):
                runner = threading.Thread(target=self.message, daemon=True)
                runner.start()
                self.wait_for(lambda: self.spawned and len(self.spawned[-1].open_turns) == 1)
                live = self.spawned[-1]
                [(stopped_turn, stopped_thread)] = live.open_turns.items()
                other_id = f"other-turn-{number}"
                server.tasks["other"] = {"task_id": "other", "status": "queued", "current_turn_id": other_id,
                                         "turns": [{"turn_id": other_id, "message": "Check the porch light"}]}
                other = threading.Thread(target=server.run_task, args=("other", "Check the porch light"), daemon=True)
                other.start()
                self.wait_for(lambda: len(live.open_turns) == 2)
                [(other_turn, other_thread)] = [turn for turn in live.open_turns.items() if turn[0] != stopped_turn]
                copy = server.get_run_dir("task") / server.BACKUP_DIR / "secrets.yaml"
                copy.parent.mkdir(parents=True, exist_ok=True)

                self.assertEqual(self.stop().status_code, 200)
                self.wait_for(lambda: self.host.restart_due)  # The wait for the interrupted turn is over.
                copy.write_text("invented: value\n", encoding="utf-8")  # The old turn still writes.
                runner.join(0.5)
                self.assertTrue(runner.is_alive(), "the chat keeps its place, so no next message can start")
                self.assertTrue(self.host.chat("task").working)
                self.assertIsNone(live.returncode, "the other chat goes on")

                if ending == "the turn completes":
                    live.answer(stopped_thread, stopped_turn)
                    runner.join(5)
                    self.assertFalse(runner.is_alive())
                    self.assertIsNone(live.returncode, "the other chat goes on")
                live.answer(other_thread, other_turn)
                other.join(5)
                runner.join(5)
                self.assertFalse(runner.is_alive() or other.is_alive())
                self.assertIsNotNone(live.returncode, "the process was replaced once no other chat worked")
                self.assertFalse(copy.exists(), "the secret copy is removed after the turn")
                self.assertEqual(server.tasks["task"]["status"], "cancelled")
                self.assertEqual(server.tasks["other"]["status"], "completed", server.tasks["other"].get("error"))

    def test_an_old_sign_in_refusal_in_the_log_is_not_about_a_new_sign_in(self):
        self.stack.enter_context(patch.dict(
            server.sign_in_check, {"result": "", "auth_signature": None, "checked_at": ""}))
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
        with patch.object(server, "codex_default_model", return_value="invented-default-model"), \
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

    def test_the_default_names_no_model_before_the_cli_named_its_pick(self):
        with patch.object(server, "codex_default_model", return_value=""):
            self.assertEqual(self.message(model="default")["status"], "completed")
        self.assertNotIn("model", self.spawned[0].methods("turn/start")[0]["params"])

    def test_the_default_names_no_service_tier_before_the_cli_named_its_pick(self):
        # A chat that chose nothing resolves to fast None here (turn_fast): Codex runs its own pick, which may run on
        # Fast by default, so the turn must not name the standard tier.
        with patch.object(server, "codex_default_model", return_value=""):
            self.assertEqual(self.message(model="default")["status"], "completed")
        turn = self.spawned[0].methods("turn/start")[0]["params"]
        self.assertNotIn("model", turn)
        self.assertNotIn("serviceTier", turn)

    def test_the_owners_fast_choice_reaches_a_turn_that_names_no_model(self):
        # The owner pressed the lightning button: the choice holds even before Codex named its pick.
        with patch.object(server, "codex_default_model", return_value=""):
            session_id = self.message(model="default", fast=True)["session_id"]
            self.message(session_id, model="default", fast=False)
        turns = [turn["params"] for turn in self.spawned[0].methods("turn/start")]
        self.assertNotIn("model", turns[0])
        self.assertEqual(turns[0]["serviceTier"], "priority")
        self.assertIn("serviceTier", turns[1])
        self.assertIsNone(turns[1]["serviceTier"])

    def test_the_default_names_no_model_when_the_worker_does_not_know_the_cli_pick(self):
        # A pick that is not a model id either model list has.
        with patch.object(server, "codex_default_model", return_value="Invented Display Name"), \
                patch.object(server, "live_models", return_value=INVENTED_LIVE_MODELS):
            self.assertEqual(self.message(model="default")["status"], "completed")
        self.assertNotIn("model", self.spawned[0].methods("turn/start")[0]["params"])

    def test_both_reads_carry_the_helpers_of_each_chat(self):
        """Two chats each start a helper: both authenticated task and activity reads carry only that chat's rows,
        mid-run and after detach completion, without changing the activity cursor or parent running flag."""
        self.next_live = lambda: LiveCodex(hold=True, spawn_on_turn=True)
        first = threading.Thread(target=self.message)
        first.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("task")["turns"].values() for c in rows))
        second = threading.Thread(target=self.message, kwargs={"task_id": "other"})
        second.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("other")["turns"].values() for c in rows))
        # Reload mid-run: both reads isolate each chat and report its running, addressable helper.
        for chat_id, turn_id, idx in (("task", "worker-turn-1", 0), ("other", "worker-turn-2", 1)):
            with self.subTest(phase="mid-run", chat=chat_id):
                task_helpers = self.get(f"/tasks/{chat_id}")["task"]["helpers"]
                activity = self.get(f"/tasks/{chat_id}/activity")
                for helpers in (task_helpers, activity["helpers"]):
                    self.assertEqual(list(helpers["turns"]), [turn_id])
                    (child,) = helpers["turns"][turn_id]
                    self.assertEqual((child["child_id"], child["label"], child["status"], child["addressable"]),
                                     (self.spawned[0].children[idx][0], "Check the porch light", RUNNING, True))
        live = self.spawned[0]
        parents = [(turn, thread) for turn, thread in list(live.open_turns.items())
                   if not thread.startswith("live-child-")]
        self.assertEqual(len(parents), 2)
        for turn, thread in parents:
            live.answer(thread, turn)  # Both messages end; their helpers keep running after detach.
        first.join(10)
        second.join(10)
        self.assertFalse(first.is_alive() or second.is_alive())
        server.finish_activity("task")
        server.finish_activity("other")
        self.assertEqual(self.host.live_chats(), ["other", "task"])
        before = self.get("/tasks/task/activity")
        self.assertFalse(before["running"])
        for turn, thread in list(live.open_turns.items()):
            live.emit(method="turn/completed", params={"threadId": thread, "turn": {"id": turn, "status": "completed"}})
        self.wait_for(lambda: all(
            child["status"] == DONE for cid in ("task", "other")
            for rows in self.helper_rows(cid)["turns"].values() for child in rows))
        # Post-detach completion reaches both task and saved-step activity reads and advances helper revision alone.
        for chat_id, turn_id, idx in (("task", "worker-turn-1", 0), ("other", "worker-turn-2", 1)):
            with self.subTest(phase="post-detach", chat=chat_id):
                task_helpers = self.get(f"/tasks/{chat_id}")["task"]["helpers"]
                activity = self.get(f"/tasks/{chat_id}/activity")
                self.assertFalse(activity["running"])
                if chat_id == "task":
                    self.assertEqual(activity["seq"], before["seq"])
                    self.assertGreater(activity["helpers"]["revision"], before["helpers"]["revision"])
                for helpers in (task_helpers, activity["helpers"]):
                    self.assertEqual(list(helpers["turns"]), [turn_id])
                    (child,) = helpers["turns"][turn_id]
                    self.assertEqual((child["child_id"], child["status"], child["addressable"]),
                                     (live.children[idx][0], DONE, False))
                    self.assertGreaterEqual(child["elapsed_ms"], 0)
        # Deleting one chat clears its runtime helper rows and spares the other chat.
        deleted = server.app.test_client().delete("/tasks/other", headers={"Authorization": f"Bearer {server.api_token()}"})
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.helper_rows("other"), {"revision": 0, "turns": {}})
        self.assertIn("worker-turn-1", self.helper_rows("task")["turns"])

    def test_a_restarted_worker_shows_no_helpers_for_a_finished_message(self):
        """The rows are runtime-only: a restarted worker yields empty helper rows on both task and activity reads."""
        self.next_live = lambda: LiveCodex(spawn_on_turn=True)
        self.assertEqual(self.message()["status"], "completed")
        server.finish_activity("task")
        self.assertIn("worker-turn-1", self.get("/tasks/task")["task"]["helpers"]["turns"])
        self.assertIn("worker-turn-1", self.get("/tasks/task/activity")["helpers"]["turns"])
        with patch.object(server, "helper_tracker", helper_activity.HelperTracker()):
            self.assertEqual(self.get("/tasks/task")["task"]["helpers"], {"revision": 0, "turns": {}})
            self.assertEqual(self.get("/tasks/task/activity")["helpers"], {"revision": 0, "turns": {}})

    def test_the_helpers_of_an_earlier_message_survive_a_later_one(self):
        """Both reads carry the helpers of earlier originating turns even when the chat ran a later message."""
        self.next_live = lambda: LiveCodex(spawn_on_turn=True)
        self.assertEqual(self.message()["status"], "completed")
        child = self.spawned[0].children[0][0]
        self.assertEqual(self.message()["status"], "completed")
        for helpers in (self.get("/tasks/task")["task"]["helpers"], self.get("/tasks/task/activity")["helpers"]):
            self.assertEqual(sorted(helpers["turns"]), ["worker-turn-1", "worker-turn-2"])
            self.assertEqual([entry["child_id"] for entry in helpers["turns"]["worker-turn-1"]], [child])
        self.assertEqual(self.helper_rows("other"), {"revision": 0, "turns": {}})

    def start_one_helper(self, task_id: str, *, fresh: bool = True, refuse_interrupt: bool = False) -> LiveCodex:
        """Run one message of `task_id` on a process that holds its turn open and spawns one helper, and return it."""
        if fresh:
            self.host.close()
            for runner in self.runners:
                runner.join(10)
            self.spawned.clear()
            self.next_live = lambda: LiveCodex(hold=True, spawn_on_turn=True, refuse_interrupt=refuse_interrupt,
                                               interrupt_ends=False)
            server.live_codex = self.host = server.make_live_codex(**LIMITS)
            self.addCleanup(self.host.close)
        runner = threading.Thread(target=self.message, kwargs={"task_id": task_id}, daemon=True)
        self.runners.append(runner)
        runner.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows(task_id)["turns"].values() for c in rows))
        return self.spawned[-1]
    def helper_row(self, task_id: str) -> dict:
        """The one row of the one helper of one chat, as the API sends it."""
        (row,) = [child for rows in self.helper_rows(task_id)["turns"].values() for child in rows]
        return row
    def press(self, task_id: str, child_id: str, revision: object = 0, *, credentials: bool = True) -> tuple[int, dict]:
        """One press of the page on one helper, as (status, body). With no credentials the route refuses it."""
        headers = {"Authorization": f"Bearer {server.api_token()}"} if credentials else {}
        response = server.app.test_client().post(f"/tasks/{task_id}/helpers/{child_id}/stop",
                                                json={"revision": revision}, headers=headers)
        return response.status_code, json.loads(response.get_data())
    def stop_with_no_credentials(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("unauthorized")
        status, _body = self.press("unauthorized", live.children[0][0], self.helper_row("unauthorized")["revision"],
                                   credentials=False)
        return (status,), live.interrupts()
    def stop_a_helper_of_another_chat(self) -> tuple[tuple, tuple]:
        """A helper of one chat named on another: this chat started no such helper, so nothing of either stops."""
        live = self.start_one_helper("chat-a")
        self.start_one_helper("chat-b", fresh=False)  # One process, so chat-b's helper has an id of its own.
        status, body = self.press("chat-a", self.helper_row("chat-b")["child_id"], self.helper_row("chat-a")["revision"])
        self.assertFalse(body["ok"], "the press named a helper of another chat")
        self.assertEqual([self.helper_row(chat)["status"] for chat in ("chat-a", "chat-b")], [RUNNING, RUNNING])
        return (status,), live.interrupts()
    def stop_the_same_run_twice(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("twice")
        child, revision = live.children[0][0], self.helper_row("twice")["revision"]
        # The row before the helper's turn started, then the run itself, then that run again while the stop waits.
        return tuple(self.press("twice", child, at)[0] for at in (revision - 1, revision, revision)), live.interrupts()
    def stop_a_helper_whose_run_ended(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("ended")
        child, turn = live.children[0]
        live.answer(child, turn)  # Its turn ended on its own before the press arrived.
        self.wait_for(lambda: self.helper_row("ended")["status"] == DONE)
        status, body = self.press("ended", child, self.helper_row("ended")["revision"])
        self.assertFalse(body["ok"], "the press named a run that had ended")
        return (status,), live.interrupts()
    def stop_one_helper_while_its_chat_runs(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("running")
        self.start_one_helper("beside", fresh=False)  # Another chat on the same process, with a helper of its own.
        child, turn = live.children[0]
        self.assertEqual(server.child_turn_now(self.host, "running", child), turn, "the child map names the turn")
        status, body = self.press("running", child, self.helper_row("running")["revision"])
        self.assertEqual([row["status"] for rows in body["helpers"]["turns"].values() for row in rows], [STOPPING])
        self.assertEqual(self.helper_row("running")["status"], STOPPING)
        self.assertEqual(server.tasks["running"]["status"], "running", "the chat's own run goes on")
        self.assertFalse(server.approval_sessions["running"].finished.is_set(), "its permission requests stay open")
        self.assertEqual(sorted(live.open_turns), ["live-child-turn-2", "live-turn-1", "live-turn-2"], "the others run")
        # The dispatch is not a result: the helper stays Stopping until Codex ends that turn as interrupted.
        live.open_turns.pop(turn, None)
        live.emit(method="turn/completed", params={"threadId": child, "turn": {"id": turn, "status": "interrupted"}})
        self.wait_for(lambda: self.helper_row("running")["status"] == STOPPED)
        self.assertEqual(server.tasks["running"]["status"], "running")
        self.assertEqual((server.tasks["beside"]["status"], self.helper_row("beside")["status"]), ("running", RUNNING))
        return (status,), live.interrupts()
    def start_detached_helper(self, task_id: str) -> LiveCodex:
        """As start_one_helper, and then the message ends: its helper still runs, with no session on the chat."""
        live = self.start_one_helper(task_id)
        live.answer(*next((th, t) for t, th in live.open_turns.items() if not th.startswith("live-child-")))
        self.wait_for(lambda: self.host.chat(task_id).session is None)
        return live
    def stop_one_helper_after_the_message_detached(self) -> tuple[tuple, tuple]:
        live = self.start_detached_helper("detached")
        child, revision = live.children[0][0], self.helper_row("detached")["revision"]
        status, body = self.press("detached", child, revision)
        # The page gets the id that went out on the wire, which belongs to this press and not to the exchange.
        self.assertEqual((status, body["status"], body["child_id"], body["request_id"],
                          self.helper_row("detached")["status"]),
                         (200, STOPPING, child, live.methods("turn/interrupt")[0]["id"], STOPPING))
        return (status,), live.interrupts()
    def stop_one_helper_when_codex_rejects_it(self) -> tuple[tuple, tuple]:
        """Codex answers the interrupt with an error after the message detached: the page may press again."""
        live = self.start_detached_helper("rejected")
        live.deaf = True  # The test answers the interrupt itself.
        child, revision = live.children[0][0], self.helper_row("rejected")["revision"]
        first, body = self.press("rejected", child, revision)
        live.emit(id=body["request_id"], error={"code": -32600, "message": "Interrupt refused"})
        self.wait_for(lambda: self.helper_row("rejected").get("stop_error", {}).get("retryable"))
        self.assertEqual(self.helper_row("rejected")["status"], RUNNING)
        second = self.press("rejected", child, revision)[0]
        self.assertNotIn("stop_error", self.helper_row("rejected"), "the new press replaces the error")
        self.assertFalse(self.host.restart_due)
        return (first, second), live.interrupts()

    def stop_one_helper_when_the_interrupt_did_not_go_out(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("retry", refuse_interrupt=True)
        child, revision = live.children[0][0], self.helper_row("retry")["revision"]
        failed, body = self.press("retry", child, revision)
        self.assertEqual((failed, body["retryable"]), (502, True))
        self.assertEqual(self.helper_row("retry")["status"], RUNNING, "nothing went out, so the press may be made again")
        live.refuse_interrupt = False
        return (failed, self.press("retry", child, revision)[0]), live.interrupts()

    def stop_a_helper_whose_connection_is_gone(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("gone")
        child = live.children[0][0]
        server.helper_tracker.run("gone", child).connection = None  # Its connection is gone: it writes to none.
        status, body = self.press("gone", child, self.helper_row("gone")["revision"])
        self.assertEqual((status, body["error"]), (409, server.HELPER_STOP_GONE))
        return (status,), live.interrupts()

    def stop_a_helper_absent_from_the_current_map(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("unmapped")
        child = live.children[0][0]
        with server.lock:
            self.host.chat("unmapped").child_turns.pop(child)
        status, _ = self.press("unmapped", child, self.helper_row("unmapped")["revision"])
        return (status,), live.interrupts()

    def test_the_stop_of_one_helper(self):
        """One table over the real route and the writes the process got: every press one makes on one helper."""
        self.addCleanup(lambda: [runner.join(10) for runner in self.runners])  # None outlives the patches of it.
        one = (("live-child-1", "live-child-turn-1"),)  # The one helper of each case's own process.
        cases = (
            # The route reads the revision before anything else, so no chat or helper is needed to refuse one.
            ("a press with a revision that is not a number", lambda: (tuple(
                self.press("any-chat", "any-child", bad)[0] for bad in (None, -1, "2")), ()), (400, 400, 400), ()),
            ("a press with no credentials", self.stop_with_no_credentials, (401,), ()),
            ("a helper of another chat", self.stop_a_helper_of_another_chat, (404,), ()),
            ("a chat that does not exist", lambda: ((self.press("no-chat", "any-child", 1)[0],), ()), (404,), ()),
            ("a stale press, then two of the same run", self.stop_the_same_run_twice, (409, 200, 409), one),
            ("a helper whose run ended", self.stop_a_helper_whose_run_ended, (409,), ()),
            ("a helper whose connection is gone", self.stop_a_helper_whose_connection_is_gone, (409,), ()),
            ("a helper absent from the current map", self.stop_a_helper_absent_from_the_current_map, (409,), ()),
            ("one helper while the chat runs", self.stop_one_helper_while_its_chat_runs, (200,), one),
            ("one helper after the message detached", self.stop_one_helper_after_the_message_detached, (200,), one),
            ("not sent, then a retry", self.stop_one_helper_when_the_interrupt_did_not_go_out, (502, 200), one),
            ("rejected, then a retry", self.stop_one_helper_when_codex_rejects_it, (200, 200), one * 2),
        )
        for label, action, statuses, interrupts in cases:
            with self.subTest(case=label):
                self.assertEqual(action(), (statuses, interrupts))

    def test_the_whole_chat_stop_names_each_turn_it_interrupts(self):
        """The Stop of the whole chat interrupts the chat's own turn and each helper turn, one request id per turn."""
        self.addCleanup(lambda: [runner.join(10) for runner in self.runners])  # None outlives the patches of it.
        self.next_live = lambda: LiveCodex(hold=True, spawn_on_turn=True)
        runner = threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("task")["turns"].values() for c in rows))
        live = self.spawned[0]
        self.assertEqual(self.stop().status_code, 200)
        runner.join(10)
        written = live.methods("turn/interrupt")
        self.assertEqual([(call["params"]["threadId"], call["params"]["turnId"]) for call in written],
                         [(live.methods("turn/start")[0]["params"]["threadId"], "live-turn-1"), *live.children])
        self.assertEqual([call["id"].split("-stop", 1)[1] for call in written], ["", "-1"])

    def test_dedicated_process_settles_helpers_on_exit_and_cancel(self):
        """On the dedicated-process fallback, confirmed exit in run_process_exchange and cancel_task settles rows."""
        self.options["warm_start"] = False
        sid = "019fc242-910a-7c92-a17d-54c014e19fc4"

        def spawn_with_helper(*_args, **_kwargs):
            proc = StubAppServer(sid, {"status": "completed", "summary": "Done"})

            def emit_helper():
                proc.emit(method="item/completed", params={"threadId": sid, "turnId": proc.turn_id, "item": {
                    "id": "ded-spawn", "type": "collabAgentToolCall", "tool": "spawnAgent",
                    "senderThreadId": sid, "receiverThreadIds": ["ded-child"], "prompt": "Check porch"}})
                proc.emit(method="turn/started", params={"threadId": "ded-child", "turn": {"id": "ded-ct"}})

            proc.on_turn = emit_helper
            return proc

        with patch.object(server.subprocess, "Popen", side_effect=spawn_with_helper):
            self.assertEqual(self.message()["status"], "completed")
        for helpers in (self.get("/tasks/task")["task"]["helpers"], self.get("/tasks/task/activity")["helpers"]):
            (row,) = helpers["turns"]["worker-turn-1"]
            self.assertEqual((row["child_id"], row["status"], row["addressable"]), ("ded-child", ENDED, False))
        # Cancellation reap path settles remaining running rows once process exit is confirmed.
        server.tasks["ded-cancel"] = {"task_id": "ded-cancel", "status": "running", "current_turn_id": "w-cancel"}
        server.helper_tracker.begin("ded-cancel", "w-cancel", sid)
        server.helper_tracker.note("item/completed", {"threadId": sid, "turnId": "p-c", "item": {
            "id": "s-c", "type": "collabAgentToolCall", "tool": "spawnAgent",
            "senderThreadId": sid, "receiverThreadIds": ["cancel-child"]}})
        server.running_processes["ded-cancel"] = LiveCodex(hold=True)
        resp = server.app.test_client().post("/tasks/ded-cancel/cancel",
                                             headers={"Authorization": f"Bearer {server.api_token()}"})
        self.assertEqual(resp.status_code, 200)
        (cancelled_row,) = self.helper_rows("ded-cancel")["turns"]["w-cancel"]
        self.assertEqual((cancelled_row["status"], cancelled_row["addressable"]), (ENDED, False))


if __name__ == "__main__":
    unittest.main()
