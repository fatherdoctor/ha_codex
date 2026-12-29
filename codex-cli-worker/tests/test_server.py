"""Model choice, runtime config, health route, background start failure, and task cancellation."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer


SERVER_PATH = Path(__file__).resolve().parents[1] / "server.py"
if importlib.util.find_spec("websocket") is None:
    sys.modules["websocket"] = types.ModuleType("websocket")
SPEC = importlib.util.spec_from_file_location("codex_worker_server", SERVER_PATH)
assert SPEC is not None and SPEC.loader is not None
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)

# When a chat stops waiting, the worker starts a thread that dismisses its notice in Home Assistant. No worker test
# may reach Home Assistant, so every test that imports this module gets a stand-in that starts nothing.
# tests/test_wait_notice.py tests the dismissal itself and the real thread, kept here as dismiss_wait_notice_async.
dismiss_wait_notice_async = server.dismiss_wait_notice_async
server.dismiss_wait_notice_async = lambda task_id: None

# The tests that import this module are about one chat at a time, so the option is 1 for them.
# tests/test_parallel_chats.py has the cases with more chats and puts back the default of the app, kept here.
SHIPPED_SIMULTANEOUS_CHATS = server.DEFAULT_OPTIONS["simultaneous_chats"]
server.DEFAULT_OPTIONS["simultaneous_chats"] = 1


class ModelSelectionTests(unittest.TestCase):
    """Which model reaches app-server for default, legacy, retired and named add-on options."""

    def session_for_model(self, model, session_id=None):
        """Bind an app-server exchange to the given model set in the add-on options."""
        return server.create_approval_session(
            "task", StubAppServer(session_id or "thread"), "Prompt", Path("final"), session_id, {},
            {"codex_model": model, "codex_sandbox": "workspace-write"},
        )

    def test_worker_model_schema_matches_supported_choices(self) -> None:
        """config.yaml and the worker default the model to "default", and the schema takes any text."""
        config = server.yaml.safe_load(
            (SERVER_PATH.parent / "config.yaml").read_text(encoding="utf-8")
        )

        self.assertEqual(config["options"]["codex_model"], "default")
        self.assertEqual(server.DEFAULT_OPTIONS["codex_model"], "default")
        # Free text: no list to keep current when Codex adds a model.
        self.assertEqual(config["schema"]["codex_model"], "str?")

    def test_home_assistant_api_url_defaults_to_core(self) -> None:
        """An empty override must not invent a Core port before Supervisor discovery."""
        config = server.yaml.safe_load(
            (SERVER_PATH.parent / "config.yaml").read_text(encoding="utf-8")
        )

        self.assertEqual(config["options"]["ha_url"], "")
        self.assertEqual(server.DEFAULT_OPTIONS["ha_url"], "")
        with patch.object(server, "core_address", server.CoreAddress()):
            self.assertIsNone(server.codex_ha_url(config["options"]))
        translations = server.yaml.safe_load(
            (SERVER_PATH.parent / "translations" / "en.yaml").read_text(encoding="utf-8")
        )
        self.assertIn("HA_URL", translations["configuration"]["ha_url"]["description"])

    def test_default_model_omits_model_argument(self) -> None:
        """The default option lets Codex pick the model, and the model the chat names meanwhile is one on offer."""
        session = self.session_for_model("default")

        self.assertNotIn("model", session.thread_params)
        # The chat names the bundled CLI's pick until the CLI reports its own; it must be a model on offer.
        self.assertIn(server.CLI_DEFAULT_MODEL, server.CHAT_MODEL_EFFORTS)

    def test_legacy_default_model_omits_model_argument(self) -> None:
        """The old default gpt-5.3-codex is treated like the default model option."""
        session = self.session_for_model("gpt-5.3-codex")

        self.assertNotIn("model", session.thread_params)

    def test_retired_option_model_runs_on_the_next_model_up(self) -> None:
        """A retired model saved in the add-on options runs on the model that replaces it."""
        session = self.session_for_model("gpt-5.5")

        self.assertEqual(session.thread_params["model"], "gpt-6.2-sol")

    def test_retired_models_are_not_offered_and_lead_to_an_offered_model(self) -> None:
        """Every retired model is not offered in chats, and leads to a model that is."""
        for model in server.RETIRED_MODELS:
            with self.subTest(model=model):
                self.assertNotIn(model, server.CHAT_MODEL_EFFORTS)
                self.assertIn(server.current_model(model), server.CHAT_MODEL_EFFORTS)

    def test_every_value_of_the_old_option_list_still_resolves(self) -> None:
        """Each value the dropdown once offered keeps working as the free-text option."""
        old_list = ("default", "gpt-6-astra", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-sol", "gpt-6-luna",
                    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5")
        for model in old_list:
            with self.subTest(model=model):
                execution = server.resolve_chat_settings(
                    server.DEFAULT_CHAT_SETTINGS, {"codex_model": model})
                expected = "default" if model == "default" else server.current_model(model)
                self.assertEqual(execution["model"], expected)

    def test_free_text_model_is_trimmed_and_passed_through(self) -> None:
        """A model name the app does not know is passed to Codex as typed, minus stray spaces; empty means default."""
        execution = server.resolve_chat_settings(
            server.DEFAULT_CHAT_SETTINGS, {"codex_model": "  gpt-9-new  "})
        self.assertEqual(execution["model"], "gpt-9-new")
        self.assertEqual(execution["reasoning_effort"], "medium")
        for empty in ("", "   ", None):
            with self.subTest(empty=empty):
                execution = server.resolve_chat_settings(
                    server.DEFAULT_CHAT_SETTINGS, {"codex_model": empty})
                self.assertEqual(execution["model"], "default")

    def test_explicit_model_is_passed_to_codex(self) -> None:
        """A model named in the options is passed to app-server on new and resumed sessions."""
        for model in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-sol", "gpt-6-luna", "gpt-6.3-astra"):
            for session_id in (None, "019fc242-910a-7c92-a17d-54c014e19fc4"):
                with self.subTest(model=model, session_id=session_id):
                    session = self.session_for_model(model, session_id)

                    self.assertEqual(session.thread_params["model"], model)
                    self.assertEqual(session.turn_params["effort"], "medium")
                    self.assertEqual(session.thread_params.get("threadId"), session_id)


class RuntimeConfigTests(unittest.TestCase):
    """The Codex configuration the worker writes when it starts."""

    def test_runtime_config_disables_startup_update_check(self) -> None:
        """The config.toml the worker writes turns off the CLI's update check on startup."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                patch.object(server, "CODEX_HOME", root / "codex-home"),
                patch.object(server, "DATA_ROOT", root),
                patch.object(server, "OLD_AUTH_QR_DIR", root / "auth-qr"),
                patch.object(server, "CODEX_CONFIG_PATH", root / "codex-home" / "config.toml"),
                patch.object(server, "task_root", return_value=root / "tasks"),
                patch.object(server, "api_token", return_value="configured"),
            ):
                server.ensure_runtime_files()
                config = (root / "codex-home" / "config.toml").read_text(encoding="utf-8")

        self.assertIn("check_for_update_on_startup = false", config)


class HealthRouteTests(unittest.TestCase):
    """The worker's /health route."""

    def test_health_keeps_legacy_fields_and_adds_runtime_diagnostics(self) -> None:
        """/health keeps its original fields and adds the Codex version and the sandbox readiness."""
        sandbox = {
            "mode": "workspace-write",
            "required": True,
            "ready": False,
            "message": "probe failed",
        }
        with (
            patch.object(server, "api_token", return_value="test-token"),
            patch.object(server, "codex_binary_path", return_value=server.CODEX_BINARY),
            patch.object(
                server,
                "codex_version_status",
                return_value={"version": "codex-cli 0.146.0", "error": ""},
            ),
            patch.object(server, "sandbox_readiness", return_value=sandbox),
            patch.object(
                server,
                "codex_login_status",
                return_value={"status_ok": True, "message": "logged in"},
            ),
            patch.object(server, "auth_status_payload", return_value={"status": "authenticated"}),
            patch.object(server, "task_root", return_value=Path("/homeassistant/codex_tasks")),
        ):
            response = server.app.test_client().get(
                "/health",
                headers={"Authorization": "Bearer test-token"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        for key in (
            "ok",
            "api_token_configured",
            "codex_binary",
            "codex_login",
            "auth_flow",
            "task_root",
        ):
            self.assertIn(key, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["codex_version"], "codex-cli 0.146.0")
        self.assertEqual(payload["sandbox_readiness"], sandbox)


class BackgroundStartFailureTests(unittest.TestCase):
    """A task whose background thread cannot start ends as failed and frees the worker."""

    def setUp(self) -> None:
        """Start with no tasks, running processes or task runners, and keep the existing ones to restore."""
        self.saved_tasks = dict(server.tasks)
        self.saved_processes = dict(server.running_processes)
        self.saved_runners = set(server.active_task_runners)
        server.tasks.clear()
        server.running_processes.clear()
        server.active_task_runners.clear()

    def tearDown(self) -> None:
        """Put back the tasks, running processes and task runners from before the test."""
        server.tasks.clear()
        server.tasks.update(self.saved_tasks)
        server.running_processes.clear()
        server.running_processes.update(self.saved_processes)
        server.active_task_runners.clear()
        server.active_task_runners.update(self.saved_runners)

    @staticmethod
    def capture_event(events: list[dict[str, object]]):
        """Return a stand-in for fire_ha_event that adds each event's data to the given list."""
        def _capture(_event_type: str, data: dict[str, object]) -> tuple[bool, str]:
            """Keep the event data and report the event as sent."""
            events.append(data)
            return True, ""

        return _capture

    def test_create_thread_start_failure_is_terminal_and_releases_slot(self) -> None:
        """A new task whose thread cannot start gets a 500, is failed with one event, and no longer counts as active."""
        events: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                patch.object(server.store, "task_dir", side_effect=lambda task_id: root / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value="test-token"),
                patch.object(server.threading.Thread, "start", side_effect=RuntimeError("thread unavailable")),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
            ):
                response = server.app.test_client().post(
                    "/tasks",
                    headers={"Authorization": "Bearer test-token"},
                    json={"prompt": "inspect only"},
                )

        payload = response.get_json()
        task_id = payload["task_id"]
        self.assertEqual(response.status_code, 500)
        self.assertFalse(payload["ok"])
        self.assertEqual(server.tasks[task_id]["status"], "failed")
        self.assertIn("thread unavailable", server.tasks[task_id]["details"])
        self.assertNotIn(task_id, server.active_task_runners)
        self.assertIsNone(server.active_task_id())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "failed")

    def test_reply_thread_start_failure_is_terminal_and_releases_slot(self) -> None:
        """A reply whose thread cannot start gets a 500, fails the task, keeps its session id, and frees the worker."""
        task_id = "reply-start-failure"
        session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        events: list[dict[str, object]] = []
        server.tasks[task_id] = {
            "task_id": task_id,
            "status": "waiting_for_input",
            "session_id": session_id,
            "prompt": "inspect only",
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                patch.object(server.store, "task_dir", side_effect=lambda value: root / value),
                patch.object(server, "session_available", return_value=True),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value="test-token"),
                patch.object(server.threading.Thread, "start", side_effect=RuntimeError("thread unavailable")),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
            ):
                response = server.app.test_client().post(
                    f"/tasks/{task_id}/reply",
                    headers={"Authorization": "Bearer test-token"},
                    json={"reply": "continue"},
                )

        payload = response.get_json()
        self.assertEqual(response.status_code, 500)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["task_id"], task_id)
        self.assertEqual(server.tasks[task_id]["status"], "failed")
        self.assertEqual(server.tasks[task_id]["session_id"], session_id)
        self.assertNotIn(task_id, server.active_task_runners)
        self.assertIsNone(server.active_task_id())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "failed")
        self.assertEqual(events[0]["session_id"], session_id)


class TaskCancellationTests(unittest.TestCase):
    """Cancelling a task while queued, during preflight or while Codex runs, and stopping a process that resists."""

    def setUp(self) -> None:
        """Start with no tasks, running processes or task runners, and keep the existing ones to restore."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # A run writes the interaction log under DATA_ROOT; here it goes to a temporary folder.
        self.addCleanup(isolated_app_folders(server, Path(temporary.name)).close)
        self.saved_tasks = dict(server.tasks)
        self.saved_processes = dict(server.running_processes)
        self.saved_runners = set(server.active_task_runners)
        server.tasks.clear()
        server.running_processes.clear()
        server.active_task_runners.clear()

    def tearDown(self) -> None:
        """Put back the tasks, running processes and task runners from before the test."""
        server.tasks.clear()
        server.tasks.update(self.saved_tasks)
        server.running_processes.clear()
        server.running_processes.update(self.saved_processes)
        server.active_task_runners.clear()
        server.active_task_runners.update(self.saved_runners)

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
        server.tasks[task_id] = {"task_id": task_id, "status": "queued"}

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value="test-token"),
                patch.object(server, "fire_ha_event", side_effect=self.capture_event(events)),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
                patch.object(server.subprocess, "Popen") as popen,
            ):
                client = server.app.test_client()
                headers = {"Authorization": "Bearer test-token"}
                first = client.post(f"/tasks/{task_id}/cancel", headers=headers)
                server.run_task(task_id, "must not start")
                second = client.post(f"/tasks/{task_id}/cancel", headers=headers)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(server.tasks[task_id]["status"], "cancelled")
        self.assertTrue(server.tasks[task_id]["cancellation_requested"])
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
        server.tasks[task_id] = {"task_id": task_id, "status": "queued"}

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server.store, "task_dir", return_value=Path(temp_dir) / task_id),
                patch.object(server.store, "save_index"),
                patch.object(server, "api_token", return_value="test-token"),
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
                    response = client.post(
                        f"/tasks/{task_id}/cancel",
                        headers={"Authorization": "Bearer test-token"},
                    )
                    cancel_statuses.append(response.status_code)
                    overlap = client.post(
                        "/tasks",
                        headers={"Authorization": "Bearer test-token"},
                        json={"prompt": "must remain blocked"},
                    )
                    overlap_statuses.append(overlap.status_code)
                    return {"required": True, "ready": False, "message": "preflight failed"}

                with patch.object(server, "sandbox_readiness", side_effect=cancel_during_preflight):
                    thread = server.start_background_task(task_id, "cancel during preflight")
                    thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertEqual(cancel_statuses, [200])
        self.assertEqual(overlap_statuses, [409])
        self.assertEqual(server.tasks[task_id]["status"], "cancelled")
        self.assertEqual(server.tasks[task_id]["summary"], server.CANCELLED_TASK_SUMMARY)
        self.assertIsNone(server.active_task_id())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "cancelled")
        popen.assert_not_called()

    def test_running_cancellation_reaps_process_and_wins_final_state(self) -> None:
        """Cancelling a running task terminates and reaps Codex, blocks new tasks meanwhile, and ends as cancelled."""
        task_id = "running-task"
        events: list[dict[str, object]] = []
        server.tasks[task_id] = {"task_id": task_id, "status": "queued"}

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
                patch.object(server, "api_token", return_value="test-token"),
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
                headers = {"Authorization": "Bearer test-token"}
                thread = server.start_background_task(task_id, "cancel while running")
                self.assertTrue(proc.started.wait(5))
                cancelled = []
                cancel_thread = Thread(target=lambda: cancelled.append(
                    server.app.test_client().post(f"/tasks/{task_id}/cancel", headers=headers).status_code))
                cancel_thread.start()
                try:
                    self.assertTrue(proc.reaping.wait(5))
                    overlap = server.app.test_client().post("/tasks", headers=headers, json={"prompt": "must remain blocked"})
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
        self.assertNotIn(task_id, server.running_processes)
        self.assertNotIn(task_id, server.active_task_runners)
        self.assertEqual(server.tasks[task_id]["status"], "cancelled")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "cancelled")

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
        server.tasks[task_id] = {
            "task_id": task_id,
            "status": "cancelled",
            "cancellation_requested": True,
        }
        server.running_processes[task_id] = proc
        server.active_task_runners.add(task_id)

        with patch.object(server, "run_task"):
            server._run_background_task(task_id, "cancelled", None, None)

        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertEqual(proc.wait_calls, 2)
        self.assertNotIn(task_id, server.active_task_runners)
        self.assertIs(server.running_processes[task_id], proc)
        self.assertEqual(server.active_task_id(), task_id)
        self.assertEqual(server.active_task_count(), 1)


if __name__ == "__main__":
    unittest.main()
