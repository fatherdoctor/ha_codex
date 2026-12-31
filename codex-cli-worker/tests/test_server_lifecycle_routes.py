"""Regression tests for worker exchange lifecycle and HTTP route handling."""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import test_live_exchange as live
from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer
from chat_stores import own_runners
from test_server import server

PNG_BASE64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
AUTH_HEADERS = {"Authorization": "Bearer test-token"}


class ServerLifecycleAndRouteTests(unittest.TestCase):
    """Targeted regression tests for worker exchange lifecycle, queue, and HTTP routes."""

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))
        self.stack.enter_context(patch.dict(server.state.default_options, {"simultaneous_chats": 1}))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name, value in (
            ("running_processes", {}),
            ("approval_sessions", {}),
            ("task_activity", {}),
            ("message_queue", []),
        ):
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        (self.root / "codex").mkdir(parents=True, exist_ok=True)
        (self.root / "codex" / "auth.json").write_text("{}", encoding="utf-8")
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "fire_ha_event", return_value=(True, "")))
        for name in ("notify", "notify_permission_async", "refresh_usage_status_async"):
            self.stack.enter_context(patch.object(server, name))
        self.options = {
            **server.state.default_options,
            "local_docs": False,
            "task_timeout_seconds": 30,
            "config_check": False,
            "auto_save_lovelace": False,
        }
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.client = server.app.test_client()

    def test_live_turn_start_failure_on_new_chat_records_fallback_session_id(self) -> None:
        """If live session.start() fails on turn/start for a new chat, fallback records its own session_id."""
        class BrokenTurnLiveCodex(live.LiveCodex):
            def write(self, line: str) -> int:
                message = json.loads(line)
                if message.get("method") == "turn/start":
                    raise BrokenPipeError("live process exited before turn/start")
                return super().write(line)

        host = server.make_live_codex(**live.LIMITS)
        self.addCleanup(host.close)
        fallback_session = "019fc242-910a-7c92-a17d-54c014e19fc4"
        fallback_proc = StubAppServer(
            fallback_session,
            {"status": "completed", "summary": "Answered on fallback process"},
        )
        task_id = "20261229T000000Z-livefail"
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "queued",
            "current_turn_id": "a" * 32,
            "turns": [{"turn_id": "a" * 32, "message": "Check status"}],
            "cancellation_requested": False,
        }
        with (
            patch.object(server.state, "live_codex", host),
            patch.object(server, "spawn_live_process", return_value=BrokenTurnLiveCodex()),
            patch.object(server.subprocess, "Popen", return_value=fallback_proc),
        ):
            server.run_task(task_id, "Check status", None)

        task = server.state.tasks[task_id]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["session_id"], fallback_session)

    def test_run_process_exchange_closes_stdout_and_stderr_pipes(self) -> None:
        """run_process_exchange closes stdout and stderr after reader threads exit."""
        class SeparateStreamServer(StubAppServer):
            def __init__(self) -> None:
                super().__init__(
                    "019fc242-910a-7c92-a17d-54c014e19fc4",
                    {"status": "completed", "summary": "Done"},
                    stderr="diagnostic line\n",
                )
                self.stdout_closed = False
                self.stdin = _CloseTrackingStdin(self)
                self.stdout = _CloseTrackingStdout(self)

        class _CloseTrackingStdin:
            def __init__(self, owner: SeparateStreamServer) -> None:
                self._owner = owner
                self.closed = False

            def write(self, data: str) -> int:
                return self._owner.write(data)

            def flush(self) -> None:
                self._owner.flush()

            def close(self) -> None:
                self.closed = True
                self._owner.close()

        class _CloseTrackingStdout:
            def __init__(self, owner: SeparateStreamServer) -> None:
                self._owner = owner

            def readline(self) -> str:
                return self._owner.readline()

            def close(self) -> None:
                self._owner.stdout_closed = True

        proc = SeparateStreamServer()
        task_id = "20261229T000000Z-pipes"
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "running",
            "current_turn_id": "b" * 32,
            "turns": [{"turn_id": "b" * 32, "message": "Check pipes"}],
        }
        server.state.running_processes[task_id] = proc
        session = server.create_approval_session(
            task_id, proc, "Check pipes", self.root / "final.json", None, {}, self.options,
        )
        ended = server.run_process_exchange(task_id, proc, session, 10, 10)
        self.assertEqual(ended.returncode, 0)
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.stdout_closed)
        self.assertTrue(proc.stderr.closed)

    def test_create_task_failed_upload_cleans_files_avoids_phantom_task_and_advances_queue(self) -> None:
        """A failed upload in create_task removes partial files, creates no task, and advances the queue."""
        attachments = [
            {"name": "shot.png", "data": PNG_BASE64},
            {"name": "notes.txt", "kind": "file", "data": base64.b64encode(b"Some notes").decode()},
        ]
        with patch.object(server, "start_background_task") as runner:
            first = self.client.post("/tasks", json={"prompt": "Busy"}, headers=AUTH_HEADERS)
            self.assertEqual(first.status_code, 200)
            busy_id = first.get_json()["task_id"]
            queued = self.client.post("/tasks", json={"prompt": "Queued next", "queue": True}, headers=AUTH_HEADERS)
            self.assertEqual(queued.status_code, 202)
            queued_id = queued.get_json()["task_id"]
            # Busy task finished and released its slot, while queued_id waits.
            server.update_task(busy_id, status="completed", summary="Done", completed_at=server.utc_now())
            server.state.active_task_runners.discard(busy_id)
            runner.reset_mock()

            with patch.object(server.uploads_engine, "_write_uploaded_document", side_effect=OSError("disk full")):
                failed = self.client.post(
                    "/tasks",
                    json={"prompt": "With upload", "attachments": attachments},
                    headers=AUTH_HEADERS,
                )

            self.assertEqual(failed.status_code, 500)
            failed_id = failed.get_json()["task_id"]
            self.assertNotIn(failed_id, server.state.tasks)
            self.assertNotIn(failed_id, server.state.active_task_runners)
            self.assertFalse((server.paths.attachments_root / failed_id).exists())
            runner.assert_called_once_with(queued_id, "Queued next")

    def test_create_task_start_failure_advances_queue(self) -> None:
        """If start_background_task fails in create_task while another message is queued, the queue advances."""
        with patch.object(server, "start_background_task") as runner:
            first = self.client.post("/tasks", json={"prompt": "Busy"}, headers=AUTH_HEADERS)
            self.assertEqual(first.status_code, 200)
            busy_id = first.get_json()["task_id"]
            queued = self.client.post("/tasks", json={"prompt": "Queued next", "queue": True}, headers=AUTH_HEADERS)
            self.assertEqual(queued.status_code, 202)
            queued_id = queued.get_json()["task_id"]
            server.update_task(busy_id, status="completed", summary="Done", completed_at=server.utc_now())
            server.state.active_task_runners.discard(busy_id)

        calls = []

        def fail_first_then_succeed(task_id, prompt, *args, **kwargs):
            calls.append((task_id, prompt))
            if len(calls) == 1:
                raise RuntimeError("thread unavailable")

        with patch.object(server, "start_background_task", side_effect=fail_first_then_succeed):
            failed = self.client.post("/tasks", json={"prompt": "Fails at start"}, headers=AUTH_HEADERS)

        self.assertEqual(failed.status_code, 500)
        failed_id = failed.get_json()["task_id"]
        self.assertEqual(server.state.tasks[failed_id]["status"], "failed")
        self.assertIn((queued_id, "Queued next"), calls)

    def test_delete_chat_unloads_live_thread(self) -> None:
        """Deleting a chat that is live in live_codex unloads its thread from the live process."""
        host = server.make_live_codex(**live.LIMITS)
        self.addCleanup(host.close)
        spawned: list[live.LiveCodex] = []

        def spawn_live(_args, _env):
            proc = live.LiveCodex()
            spawned.append(proc)
            return proc

        task_id = "20261229T000000Z-dellive"
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "queued",
            "current_turn_id": "c" * 32,
            "turns": [{"turn_id": "c" * 32, "message": "Hello"}],
            "cancellation_requested": False,
        }
        call_order: list[str] = []
        original_pause = host.pause
        original_remove_session_files = server.remove_session_files

        def record_pause(chat_id: str) -> None:
            call_order.append("pause")
            original_pause(chat_id)

        def record_remove_session_files(sid: str) -> None:
            call_order.append("remove_session_files")
            original_remove_session_files(sid)

        with (
            patch.object(server.state, "live_codex", host),
            patch.object(server, "spawn_live_process", side_effect=spawn_live),
            patch.object(host, "pause", side_effect=record_pause),
            patch.object(server, "remove_session_files", side_effect=record_remove_session_files),
        ):
            server.run_task(task_id, "Hello", None)
            self.assertEqual(host.live_chats(), [task_id])
            session_id = server.state.tasks[task_id]["session_id"]
            outcome, error = server.delete_chat(task_id)

        self.assertEqual((outcome, error), ("deleted", ""))
        self.assertEqual(call_order, ["pause", "remove_session_files"])
        self.assertEqual(host.live_chats(), [])
        self.assertEqual(
            [call["params"]["threadId"] for call in spawned[0].methods("thread/unsubscribe")],
            [session_id],
        )

    def test_archive_task_rejects_active_runner_and_creates_missing_dir(self) -> None:
        """archive_task rejects a task with an active runner and creates a missing task dir on save."""
        active_id = "20261229T000000Z-archact"
        server.state.tasks[active_id] = {"task_id": active_id, "status": "cancelled", "title": "Stopping"}
        server.state.active_task_runners.add(active_id)
        blocked = self.client.post(f"/tasks/{active_id}/archive", json={"archived": True}, headers=AUTH_HEADERS)
        self.assertEqual(blocked.status_code, 409)

        server.state.active_task_runners.discard(active_id)
        saved = self.client.post(f"/tasks/{active_id}/archive", json={"archived": True}, headers=AUTH_HEADERS)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(server.state.tasks[active_id]["archived"])
        self.assertTrue((server.get_task_dir(active_id) / "task.json").is_file())

    def test_save_agents_and_start_auth_handle_non_dict_json(self) -> None:
        """save_agents and start_auth do not crash with 500 when given non-dict JSON payloads."""
        agents_reply = self.client.post("/agents", json="content", headers=AUTH_HEADERS)
        self.assertEqual(agents_reply.status_code, 400)
        self.assertEqual(agents_reply.get_json()["error"], "content is required")

        with patch.object(server, "start_codex_login_flow", return_value={"status": "idle"}) as start_login:
            auth_reply = self.client.post("/auth/start", json=["not-a-dict"], headers=AUTH_HEADERS)
        self.assertEqual(auth_reply.status_code, 200)
        start_login.assert_called_once_with(False)

    def test_return_full_access_chats_to_default_saves_queue_even_if_index_save_fails(self) -> None:
        """A failed save_task_index() must not prevent resetting queued Full access entries on disk."""
        task_id = "20261229T000000Z-fullacc"
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "completed",
            "permission_mode": "full-access",
        }
        server.state.message_queue.append({
            "queue_id": "q1",
            "task_id": task_id,
            "turn_id": "d" * 32,
            "message": "Queued work",
            "permission_mode": "full-access",
        })
        server.save_message_queue()

        with patch.object(server, "save_task_index", side_effect=OSError("index disk error")):
            server.return_full_access_chats_to_default()

        stored_queue = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        self.assertEqual(stored_queue[0]["permission_mode"], "default")

    def test_status_reads_active_counts_from_single_locked_snapshot(self) -> None:
        """/status derives active_task_count and task_count from the same locked snapshot as active_task_ids."""
        calls = 0

        def changing_active_ids():
            nonlocal calls
            calls += 1
            return {"task-1"} if calls <= 2 else set()

        with (
            patch.object(server.task_records_engine, "_active_task_ids_locked", side_effect=changing_active_ids),
            patch.object(server, "_active_task_ids_locked", side_effect=changing_active_ids),
            patch.object(server, "codex_login_status", return_value={"status_ok": False}),
            patch.object(server, "usage_status_payload", return_value={"status": "unavailable"}),
            patch.object(server, "integration_status", return_value={"state": "not_installed"}),
            patch.object(server, "remote_control_summary", return_value={"enabled": False, "state": "off"}),
        ):
            reply = self.client.get("/status", headers=AUTH_HEADERS)

        self.assertEqual(reply.status_code, 200)
        body = reply.get_json()
        self.assertEqual(body["active_task_ids"], ["task-1"])
        self.assertEqual(body["active_task_count"], 1)
        self.assertEqual(body["task_count"], 1)
