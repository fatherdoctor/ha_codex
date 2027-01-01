"""Cancelling a task in each stage of its run, and stopping a Codex process that resists."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

import test_parallel_chats as parallel
from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer
from test_server import server

VALUE = "x" * 40
HEADERS = {"Authorization": f"Bearer {VALUE}"}


class TaskCancellationTests(unittest.TestCase):
    """Cancelling a task while queued, during preflight or while Codex runs, and stopping a process that resists."""

    def setUp(self) -> None:
        """Start with no tasks, running processes or task runners, and keep the existing ones to restore."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # A run writes the interaction log under DATA_ROOT; here it goes to a temporary folder.
        self.addCleanup(isolated_app_folders(server, Path(temporary.name)).close)
        self.saved_tasks = dict(server.state.tasks)
        self.saved_processes = dict(server.state.running_processes)
        self.saved_runners = set(server.state.active_task_runners)
        server.state.tasks.clear()
        server.state.running_processes.clear()
        server.state.active_task_runners.clear()

    def tearDown(self) -> None:
        """Put back the tasks, running processes and task runners from before the test."""
        server.state.tasks.clear()
        server.state.tasks.update(self.saved_tasks)
        server.state.running_processes.clear()
        server.state.running_processes.update(self.saved_processes)
        server.state.active_task_runners.clear()
        server.state.active_task_runners.update(self.saved_runners)

    @staticmethod
    def capture_event(events: list[dict[str, object]]):
        """Return a stand-in for fire_ha_event that adds each event's data to the given list."""
        def _capture(_event_type: str, data: dict[str, object]) -> tuple[bool, str]:
            """Keep the event data and report the event as sent."""
            events.append(data)
            return True, ""

        return _capture

    def test_queued_cancellation_is_terminal_and_event_is_emitted_once(self) -> None:
        """A cancelled queued task never starts Codex and fires one cancelled event, also when cancelled twice."""
        task_id = "queued-task"
        events: list[dict[str, object]] = []
        server.state.tasks[task_id] = {"task_id": task_id, "status": "queued"}

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value=VALUE),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
                patch.object(server.subprocess, "Popen") as popen,
            ):
                client = server.app.test_client()
                first = client.post(f"/tasks/{task_id}/cancel", headers=HEADERS)
                server.run_task(task_id, "must not start")
                second = client.post(f"/tasks/{task_id}/cancel", headers=HEADERS)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(server.state.tasks[task_id]["status"], "cancelled")
        self.assertTrue(server.state.tasks[task_id]["cancellation_requested"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "cancelled")
        self.assertEqual(events[0]["response"]["status"], "cancelled")
        popen.assert_not_called()

    def test_preflight_cancellation_cannot_be_overwritten_by_failure(self) -> None:
        """A task cancelled during the sandbox check stays cancelled when the check then fails; Codex never starts."""
        task_id = "preflight-task"
        events: list[dict[str, object]] = []
        cancel_statuses: list[int] = []
        overlap_statuses: list[int] = []
        server.state.tasks[task_id] = {"task_id": task_id, "status": "queued"}

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value=VALUE),
                patch.object(server, "page_message", return_value="prompt"),
                patch.object(
                    server,
                    "read_options",
                    return_value={"codex_sandbox": "workspace-write", "task_timeout_seconds": 30},
                ),
                patch.object(server, "write_task_log"),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
                patch.object(server.subprocess, "Popen") as popen,
            ):
                client = server.app.test_client()

                def cancel_during_preflight() -> dict[str, object]:
                    """Cancel the task and try to start another one mid-check, then report the sandbox as not ready."""
                    response = client.post(f"/tasks/{task_id}/cancel", headers=HEADERS)
                    cancel_statuses.append(response.status_code)
                    overlap = client.post("/tasks", headers=HEADERS, json={"prompt": "must remain blocked"})
                    overlap_statuses.append(overlap.status_code)
                    return {"required": True, "ready": False, "message": "preflight failed"}

                with patch.object(server, "sandbox_readiness", side_effect=cancel_during_preflight):
                    thread = server.start_background_task(task_id, "cancel during preflight")
                    thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertEqual(cancel_statuses, [200])
        self.assertEqual(overlap_statuses, [409])
        self.assertEqual(server.state.tasks[task_id]["status"], "cancelled")
        self.assertEqual(server.state.tasks[task_id]["summary"], server.CANCELLED_TASK_SUMMARY)
        self.assertIsNone(server.active_task_id())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "cancelled")
        popen.assert_not_called()

    def test_running_cancellation_reaps_process_and_wins_final_state(self) -> None:
        """Cancelling a running task terminates and reaps Codex, blocks new tasks meanwhile, and ends as cancelled."""
        task_id = "running-task"
        events: list[dict[str, object]] = []
        server.state.tasks[task_id] = {"task_id": task_id, "status": "queued"}

        class FakeProcess(StubAppServer):
            """An app-server stand-in that holds its turn and lets the test control when the process exits."""

            def __init__(self):
                super().__init__("019fc242-910a-7c92-a17d-54c014e19fc4", hold=True)
                self.reaping = Event()
                self.release_exit = Event()

            def wait(self, timeout=None):
                self.reaping.set()
                if not self.release_exit.wait(5):
                    raise subprocess.TimeoutExpired("codex", timeout)
                return super().wait(timeout)

        proc = FakeProcess()
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value=VALUE),
                patch.object(server, "page_message", return_value="prompt"),
                patch.object(
                    server,
                    "read_options",
                    return_value={"codex_sandbox": "workspace-write", "task_timeout_seconds": 30},
                ),
                patch.object(
                    server,
                    "sandbox_readiness",
                    return_value={"required": True, "ready": True},
                ),
                patch.object(server, "write_task_log"),
                patch.object(server.subprocess, "Popen", return_value=proc),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
            ):
                thread = server.start_background_task(task_id, "cancel while running")
                self.assertTrue(proc.started.wait(5))
                cancelled = []
                cancel_thread = Thread(target=lambda: cancelled.append(
                    server.app.test_client().post(f"/tasks/{task_id}/cancel", headers=HEADERS).status_code))
                cancel_thread.start()
                try:
                    self.assertTrue(proc.reaping.wait(5))
                    overlap = server.app.test_client().post("/tasks", headers=HEADERS, json={"prompt": "must remain blocked"})
                    self.assertEqual(overlap.status_code, 409)
                finally:
                    proc.release_exit.set()
                    thread.join(timeout=5)
                    cancel_thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertEqual(cancelled, [200])
        # The worker stops an app-server turn by interrupting it and waiting for the process to exit;
        # it terminates only when that wait runs out (reap_approval_process).
        self.assertIn("turn/interrupt", [message.get("method") for message in proc.requests])
        self.assertTrue(proc.reaping.is_set())
        self.assertIsNotNone(proc.poll())
        self.assertNotIn(task_id, server.state.running_processes)
        self.assertNotIn(task_id, server.state.active_task_runners)
        self.assertEqual(server.state.tasks[task_id]["status"], "cancelled")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "cancelled")

    def test_every_end_sends_the_keys_of_a_normal_end(self) -> None:
        """A cancel, a failed launch and a chat that the phone holds: an automation reads the same keys as after an answer."""
        def answer(task_id: str) -> None:
            item = {"id": "final", "type": "agentMessage", "phase": "final_answer", "text": "Done."}
            process = StubAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", items=[item])
            with patch.object(server.subprocess, "Popen", return_value=process):
                server.run_task(task_id, "prompt")

        def cancel(task_id: str) -> None:
            self.assertTrue(server.request_task_cancellation(task_id)[0])
            server.publish_cancelled_task_outcome(task_id)

        ends = (
            ("completed", "completed", answer),
            ("cancel", "cancelled", cancel),
            ("failed launch", "failed", lambda task_id: server.fail_task_launch(task_id, OSError("no such file"))),
            ("held by the phone", "failed", lambda task_id: server.fail_phone_holds_chat(task_id, RuntimeError("held"))),
        )
        normal: dict[str, object] = {}
        for name, status, end in ends:
            events: list[dict[str, object]] = []
            turn_id = f"turn of {name}"
            server.state.tasks[name] = {"task_id": name, "status": "queued", "current_turn_id": turn_id,
                                        "turns": [{"turn_id": turn_id, "status": "queued"}]}
            with (
                self.subTest(name),
                tempfile.TemporaryDirectory() as temp_dir,
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / name),
                patch.object(server.store, "save_index"),
                patch.object(server, "page_message", return_value="prompt"),
                patch.object(server, "read_options",
                             return_value={"codex_sandbox": "workspace-write", "task_timeout_seconds": 30}),
                patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}),
                patch.object(server, "write_task_log"),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
            ):
                end(name)
                [event] = events
                normal = normal or event
                self.assertEqual((event["status"], event["turn_id"], event["choices"]), (status, turn_id, []))
                self.assertEqual(set(normal) - set(event), set())
                self.assertEqual(set(event["response"]), set(normal["response"]))

    def test_terminate_and_reap_escalates_after_timeout(self) -> None:
        """A process that ignores terminate is killed and reaped, and its exit is confirmed."""
        class StubbornProcess:
            """A process that ignores terminate and exits only when killed."""

            def __init__(self) -> None:
                """Start as a running process that has received no signal."""
                self.returncode: int | None = None
                self.terminated = False
                self.killed = False
                self.wait_calls = 0

            def poll(self) -> int | None:
                """Return the exit code, or None while the process runs."""
                return self.returncode

            def terminate(self) -> None:
                """Record the request and keep running."""
                self.terminated = True

            def kill(self) -> None:
                """Record the request and exit as killed."""
                self.killed = True
                self.returncode = -9

            def wait(self, timeout: float | None = None) -> int:
                """Time out on the first call, then return the exit code."""
                self.wait_calls += 1
                if self.wait_calls == 1:
                    raise subprocess.TimeoutExpired("codex", timeout)
                return self.returncode if self.returncode is not None else 0

        proc = StubbornProcess()
        reaped = server.terminate_and_reap_process(
            proc,
            terminate_timeout=0.01,
            kill_timeout=0.01,
        )

        self.assertTrue(reaped)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertEqual(proc.wait_calls, 2)
        self.assertEqual(proc.returncode, -9)

    def test_unkillable_process_remains_registered_and_blocks_new_tasks(self) -> None:
        """A process that survives terminate and kill stays registered, so its task stays active and blocks new ones."""
        class UnkillableProcess:
            """A process that keeps running through terminate and kill."""

            def __init__(self) -> None:
                """Start as a running process that has received no signal."""
                self.returncode: int | None = None
                self.terminated = False
                self.killed = False
                self.wait_calls = 0

            def poll(self) -> int | None:
                """Report the process as still running."""
                return None

            def terminate(self) -> None:
                """Record the request and keep running."""
                self.terminated = True

            def kill(self) -> None:
                """Record the request and keep running."""
                self.killed = True

            def wait(self, timeout: float | None = None) -> int:
                """Count the call and time out."""
                self.wait_calls += 1
                raise subprocess.TimeoutExpired("codex", timeout)

        task_id = "unkillable-task"
        proc = UnkillableProcess()
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "cancelled",
            "cancellation_requested": True,
        }
        server.state.running_processes[task_id] = proc
        server.state.active_task_runners.add(task_id)

        with patch.object(server, "run_task"):
            server._run_background_task(task_id, "cancelled", None, None)

        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertEqual(proc.wait_calls, 2)
        self.assertNotIn(task_id, server.state.active_task_runners)
        self.assertIs(server.state.running_processes[task_id], proc)
        self.assertEqual(server.active_task_id(), task_id)
        self.assertEqual(server.active_task_count(), 1)


class StopThenDeleteTests(unittest.TestCase):
    """Stop a chat beside one that works, then delete it: only a turn that can still write holds the delete back."""

    # The isolated worker and the held turns of the parallel chats, borrowed so that no test runs twice.
    setUp = parallel.ParallelChatTests.setUp
    codex = parallel.ParallelChatTests.codex
    chat = parallel.ParallelChatTests.chat
    post = parallel.ParallelChatTests.post
    join = parallel.ParallelChatTests.join
    wait_for = parallel.ParallelChatTests.wait_for
    get = parallel.ParallelChatTests.get
    working = parallel.ParallelChatTests.working
    open_turns = parallel.ParallelChatTests.open_turns
    send = parallel.ParallelChatTests.send
    emit = parallel.ParallelChatTests.emit
    finish = parallel.ParallelChatTests.finish
    end = parallel.ParallelChatTests.end
    drain = parallel.ParallelChatTests.drain

    def delete(self, task_id: str):
        """Delete a chat as the page does."""
        return self.client.delete(f"/tasks/{task_id}", headers=self.headers)

    def test_delete_waits_only_while_the_stopped_turn_can_write(self) -> None:
        """A queued, a normal and an overdue stop, each beside a chat that goes on working."""
        self.options["warm_start"] = True
        cases = (
            ("queued", False, False),
            ("normal interrupt", True, False),
            ("overdue interrupt", True, True),
        )
        # All made before the first delete: chat() names a chat after the number of chats there are.
        chats = [(self.chat(), self.chat()) for _case in cases]
        for (label, starts, overdue), (stopped, sibling) in zip(cases, chats):
            with self.subTest(label):
                self.send(sibling)
                if starts:
                    self.send(stopped)
                else:
                    server.state.tasks[stopped]["status"] = "queued"
                running_refusal = self.delete(stopped)
                self.assertEqual(running_refusal.status_code, 409)
                if overdue:
                    limit = patch.object(self.host, "cancel", partial(self.host.cancel, timeout=0.2))
                    limit.start()
                    self.addCleanup(limit.stop)
                    [(process, turn_id)] = self.open_turns(stopped)
                    process.deaf = True

                self.assertEqual(self.post(f"/tasks/{stopped}/cancel", {}).status_code, 200)
                if overdue:
                    self.wait_for(lambda: self.host.chat(stopped).overdue, "the interrupt is overdue")
                    for _visit in range(2):  # The chat is opened, and opened again.
                        self.assertEqual(self.get(f"/tasks/{stopped}")["task"]["status"], "cancelled")
                        self.assertIn(stopped, self.get("/tasks?summary=true")["active_task_ids"])
                        refused = self.delete(stopped)
                        self.assertEqual(refused.status_code, 409)
                        self.assertNotEqual(refused.json["error"], running_refusal.json["error"],
                                            "the person is not asked to press Stop again")
                    process.answer(server.state.tasks[stopped]["session_id"], turn_id)

                self.wait_for(lambda: self.working() == [sibling], "only the sibling works")
                self.assertEqual(self.get(f"/tasks/{stopped}")["task"]["status"], "cancelled")
                self.assertEqual(self.delete(stopped).status_code, 200)
                self.assertNotIn(stopped, server.state.tasks)
                self.end(sibling)


if __name__ == "__main__":
    unittest.main()
