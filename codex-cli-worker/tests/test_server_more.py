"""Session ids, Codex binary and runtime diagnostics, and task launch failure."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer
from test_server import server


class SessionIdParsingTests(unittest.TestCase):
    """The session id the worker takes from Codex's JSON events, and how a resumed task ends."""

    THREAD_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"
    OTHER_ID = "123e4567-e89b-12d3-a456-426614174000"

    def test_accepts_valid_top_level_thread_started_id(self) -> None:
        """A top-level thread.started event with a valid thread id gives the session id."""
        event = {"type": "thread.started", "thread_id": self.THREAD_ID}

        self.assertEqual(server.extract_session_id(event), self.THREAD_ID)

    def test_nested_ids_and_ids_in_arbitrary_strings_are_ignored(self) -> None:
        """A thread id nested in an item, wrapped in a list, or embedded in text is not taken as the session id."""
        values = [
            {"type": "item.completed", "item": {"thread_id": self.THREAD_ID}},
            {"type": "item.completed", "message": f"exec-{self.THREAD_ID}"},
            [{"type": "thread.started", "thread_id": self.THREAD_ID}],
            f"tool output {self.THREAD_ID}",
        ]

        for value in values:
            with self.subTest(value=value):
                self.assertIsNone(server.extract_session_id(value))

    def run_resumed_task(
        self,
        *,
        final_payload: dict[str, str] | None,
        returned_thread: str | None = None,
        turn_error: str | None = None,
        stale_payload: dict[str, str] | None = None,
    ) -> tuple[dict[str, object], list[dict[str, object]]]:
        """Resume a waiting task with a fake Codex process; return the final task record and the result events."""
        task_id = "resumed-task"
        events: list[dict[str, object]] = []

        proc = StubAppServer(returned_thread or self.THREAD_ID, final_payload, turn_error=turn_error)

        saved_task = server.state.tasks.get(task_id)
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "waiting_for_input",
            "session_id": self.THREAD_ID,
        }
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                task_dir = Path(temp_dir) / task_id
                final_file = task_dir / "final-resume.json"
                if stale_payload is not None:
                    task_dir.mkdir(parents=True)
                    final_file.write_text(json.dumps(stale_payload), encoding="utf-8")

                with (
                    patch.object(server.store, "task_dir", return_value=task_dir),
                    patch.object(server.store, "save_index"),
                    patch.object(
                        server,
                        "read_options",
                        return_value={
                            "codex_sandbox": "workspace-write",
                            "task_timeout_seconds": 30,
                        },
                    ),
                    patch.object(
                        server,
                        "sandbox_readiness",
                        return_value={"required": True, "ready": True},
                    ),
                    patch.object(server, "codex_env", return_value={}),
                    patch.object(server, "write_task_log"),
                    patch.object(
                        server.subprocess,
                        "Popen",
                        return_value=proc,
                    ),
                    patch.object(
                        server,
                        "fire_ha_event",
                        side_effect=lambda _event, data: (events.append(data) or True, ""),
                    ),
                    patch.object(server, "notify"),
                    patch.object(server, "refresh_usage_status_async"),
                ):
                    server.run_task(
                        task_id,
                        "continue",
                        session_id=self.THREAD_ID,
                        reply="more detail",
                    )

            result = dict(server.state.tasks[task_id])
        finally:
            server.state.running_processes.pop(task_id, None)
            if saved_task is None:
                server.state.tasks.pop(task_id, None)
            else:
                server.state.tasks[task_id] = saved_task

        return result, events

    def run_with_saved_checks(self, checks: list[object]) -> tuple[dict[str, object], list[dict[str, object]]]:
        """Run a completed exchange whose record holds the given checks, as a chat of an older version does."""
        real_begin = server.ha_data.begin

        def begin_with_checks(task_id):
            """Open the data tools, then put the checks in the record of the running exchange."""
            capability = real_begin(task_id)
            server.update_task(task_id, verification=copy.deepcopy(checks))
            return capability

        with patch.object(server.ha_data, "begin", side_effect=begin_with_checks):
            return self.run_resumed_task(
                final_payload={"status": "completed", "summary": "Done", "details": "Original details"},
            )

    def test_checks_during_the_turn_add_no_review_note(self) -> None:
        """A check in the record, whatever its result, adds nothing to the answer's text."""
        for check_status in ("disabled", "captured", "passed", "failed", "issues", "unavailable"):
            with self.subTest(check_status=check_status):
                checks = [{"status": check_status}]
                task, _ = self.run_with_saved_checks(checks)
                self.assertEqual(task["status"], "completed")
                self.assertEqual(task["details"], "Original details")
                self.assertEqual(task["verification"], checks)
                self.assertEqual(task["summary"], "Done")

    def test_an_old_check_gives_request_labels_only_outside_the_page(self) -> None:
        """A caller with the API credential and the result event get the label of a blocked request, never the request.
        The page still gets the whole saved check.
        """
        exact = "https://kitchen.example.test/feed?item=private-value"
        label = "Feed of kitchen.example.test"
        request = {"label": label, "url": exact, "method": "GET"}
        shown = {"label": label}
        # name, saved check, the check outside the page
        cases = [
            ("a check with no request", {"status": "passed", "message": "Fine"}, {"status": "passed", "message": "Fine"}),
            ("candidates", {"status": "issues", "permission_candidates": [{"id": "one", "kind": "request", **request}]},
             {"status": "issues", "permission_candidates": [{"id": "one", "kind": "request", **shown}]}),
            ("a review", {"permission_review": {"state": "open", "approved": [request], "carried": [request]}},
             {"permission_review": {"state": "open", "approved": [shown], "carried": [shown]}}),
            ("a decision", {"permission_decision": {"state": "allowed", "approved": [request]}},
             {"permission_decision": {"state": "allowed", "approved": [shown]}}),
            ("scope and grants", {"status": "captured", "permission_scope": exact, "permission_grants": [request]},
             {"status": "captured"}),
            ("a request with no label", {"permission_candidates": [{"id": "one", "url": exact}],
                                         "permission_review": {"approved": [{"url": exact}]}},
             {"permission_candidates": [{"id": "one", "kind": None, "label": ""}],
              "permission_review": {"approved": [{"label": ""}]}}),
            ("lists of another shape", {"permission_candidates": [exact], "permission_review": {"approved": exact},
                                        "permission_decision": {"carried": [exact]}},
             {"permission_candidates": [], "permission_review": {"approved": []}, "permission_decision": {"carried": []}}),
            ("no candidates", {"permission_candidates": None}, {"permission_candidates": []}),
            ("not a check", "text", "text"),
        ]
        for name, saved, expected in cases:
            with self.subTest(name):
                task = {"task_id": "old", "status": "completed", "verification": [saved],
                        "turns": [{"turn_id": "one", "verification": [saved]}]}
                public = server.task_payload(task, private=False)
                page = server.task_payload(task)
                _, events = self.run_with_saved_checks([saved])
                self.assertEqual(public["verification"], [expected])
                self.assertEqual(public["turns"][0]["verification"], [expected])
                self.assertEqual(events[-1]["verification"], [expected])
                self.assertNotIn(exact, json.dumps([public, events]))
                self.assertEqual(page["verification"], [saved])
                self.assertEqual(page["turns"][0]["verification"], [saved])

    def test_resume_rejects_a_different_thread(self) -> None:
        """A resumed task fails, and keeps its own session id, when Codex answers from another conversation."""
        task, events = self.run_resumed_task(returned_thread=self.OTHER_ID, final_payload=None)
        self.assertEqual(task["status"], "failed")
        self.assertIn("Codex resumed a different conversation", task["details"])
        self.assertEqual(task["session_id"], self.THREAD_ID)
        self.assertEqual(events[-1]["session_id"], self.THREAD_ID)

    def test_resume_preserves_the_requested_thread(self) -> None:
        """A resumed task keeps the session id it was resumed with."""
        task, events = self.run_resumed_task(
            final_payload={"status": "completed", "summary": "resumed", "question": "", "details": ""},
        )
        self.assertEqual(task["session_id"], self.THREAD_ID)
        self.assertEqual(events[-1]["session_id"], self.THREAD_ID)

    def test_resume_does_not_reuse_stale_final_response(self) -> None:
        """A final response left by an earlier turn is not reused when the resumed run exits without writing one."""
        old_response = {
            "status": "needs_input",
            "summary": "old summary",
            "question": "old question",
            "details": "old details",
        }
        task, events = self.run_resumed_task(
            final_payload=None,
            stale_payload=old_response,
        )

        self.assertEqual(task["status"], "failed")
        self.assertIn("without a final answer", str(task["error"]))
        self.assertNotEqual(task["summary"], old_response["summary"])
        self.assertNotEqual(task["question"], old_response["question"])
        self.assertEqual(events[-1]["status"], "failed")

    def test_failed_exchange_names_the_reason_in_the_task_error(self) -> None:
        """A task that ends as failed names the reason in its error; any other outcome leaves the error empty."""
        answer = {"status": "completed", "summary": "Edited the automation", "question": "", "details": ""}
        cases = [
            ({**answer, "status": "failed", "summary": "The entity does not exist"}, None, "failed", "The entity does not exist"),
            (answer, "Model connection lost", "failed", "Model connection lost"),
            (None, None, "failed", "Codex finished without a final answer."),
            (answer, None, "completed", ""),
            ({**answer, "status": "needs_input", "question": "Which light?"}, None, "waiting_for_input", ""),
        ]
        for final_payload, turn_error, status, error in cases:
            with self.subTest(status=status, error=error):
                task, _events = self.run_resumed_task(final_payload=final_payload, turn_error=turn_error)
                self.assertEqual(task["status"], status)
                self.assertEqual(task["error"], error)

    def test_a_failure_reason_that_the_answer_holds_is_not_shown_twice(self) -> None:
        """The page rules ask for the reason word for word in the answer, so details has nothing to add."""
        reason = "The log could not be read."
        answer = {"status": "completed", "summary": f"I stopped here. {reason}", "details": ""}
        final, error = server.apply_status_calls(answer, [{"tool": "report_failure", "reason": reason}])
        self.assertEqual((final["status"], final["details"], error), ("failed", "", reason))


class CodexBinaryTests(unittest.TestCase):
    """The fixed path of the Codex executable, and its place on the command line."""

    def test_codex_binary_path_requires_executable_file(self) -> None:
        """The Codex path is returned while an executable file is there, and None once it is gone."""
        with tempfile.TemporaryDirectory() as temp_dir:
            binary = Path(temp_dir) / "codex"
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            binary.chmod(0o755)
            with patch.object(server, "CODEX_BINARY", str(binary)):
                self.assertEqual(server.codex_binary_path(), str(binary))

            binary.unlink()
            with patch.object(server, "CODEX_BINARY", str(binary)):
                self.assertIsNone(server.codex_binary_path())

    def test_app_server_uses_fixed_binary(self) -> None:
        """The Codex command line starts with the fixed path /usr/local/bin/codex and the app-server subcommand."""
        with patch.object(server, "CODEX_BINARY", "/usr/local/bin/codex"):  # conftest.py hides the real path
            self.assertEqual(server.build_app_server_args()[:2], ["/usr/local/bin/codex", "app-server"])


class RuntimeDiagnosticsTests(unittest.TestCase):
    """The Codex version probe and the sandbox readiness report."""

    def test_codex_version_probe_reports_version(self) -> None:
        """A successful codex --version run is reported as the version, with no error."""
        completed = subprocess.CompletedProcess(
            [server.CODEX_BINARY, "--version"],
            0,
            stdout="codex-cli 0.146.0\n",
            stderr="",
        )
        with (
            patch.object(server.codex_checks_engine, "codex_binary_path", return_value=server.CODEX_BINARY),
            patch.object(server.subprocess, "run", return_value=completed),
        ):
            result = server.codex_version_status()

        self.assertEqual(result, {"version": "codex-cli 0.146.0", "error": ""})

    def test_codex_version_probe_handles_timeout(self) -> None:
        """A version probe that times out reports no version and a timeout error."""
        with (
            patch.object(server.codex_checks_engine, "codex_binary_path", return_value=server.CODEX_BINARY),
            patch.object(
                server.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired([server.CODEX_BINARY], 5),
            ),
        ):
            result = server.codex_version_status()

        self.assertEqual(result["version"], "")
        self.assertIn("timed out", result["error"])

    def test_workspace_sandbox_uses_no_proc_fallback(self) -> None:
        """A workspace sandbox is ready if only the fresh /proc probe fails; the message names the no-proc fallback."""
        with (
            patch.object(server, "read_options", return_value={"codex_sandbox": "workspace-write"}),
            patch.object(server.shutil, "which", return_value="/usr/bin/bwrap"),
            patch.object(
                server.codex_checks_engine,
                "_bubblewrap_probe",
                side_effect=[
                    {"ok": True, "error": ""},
                    {"ok": False, "error": "proc mount denied"},
                ],
            ) as probe,
        ):
            result = server.sandbox_readiness()

        self.assertTrue(result["required"])
        self.assertTrue(result["ready"])
        self.assertTrue(result["bubblewrap_ready"])
        self.assertFalse(result["proc_mount_supported"])
        self.assertIn("no-proc fallback", result["message"])
        self.assertEqual(probe.call_count, 2)


class TaskLaunchFailureTests(unittest.TestCase):
    """A task whose Codex process cannot start, or cannot take its prompt, ends as failed."""

    def test_popen_failure_marks_task_failed(self) -> None:
        """When Codex cannot be started, the task and its result event are failed and keep the session id."""
        session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        updates: list[dict[str, object]] = []
        events: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            task_dir = Path(temp_dir) / "task"
            with (
                # Beginning an exchange saves the chat through the store: its folders and chats are the test's own.
                isolated_app_folders(server, Path(temp_dir)),
                patch.dict(server.state.tasks, {}, clear=True),
                patch.object(server.store, "task_dir", return_value=task_dir),
                patch.object(server, "update_task", side_effect=lambda _task_id, **values: updates.append(values)),
                patch.object(server, "read_options", return_value={"task_timeout_seconds": 30}),
                patch.object(
                    server,
                    "sandbox_readiness",
                    return_value={"required": True, "ready": True},
                ),
                patch.object(server, "write_task_log"),
                patch.object(
                    server.subprocess,
                    "Popen",
                    side_effect=FileNotFoundError(2, os.strerror(2)),
                ),
                patch.object(
                    server,
                    "fire_ha_event",
                    side_effect=lambda _event, data: (events.append(data) or True, ""),
                ),
                patch.object(server, "notify"),
                patch.object(server, "refresh_usage_status_async"),
            ):
                server.run_task("task", "inspect only", session_id=session_id)

        self.assertEqual(updates[-1]["status"], "failed")
        self.assertIn("Could not start", str(updates[-1]["details"]))
        self.assertEqual(updates[-1]["session_id"], session_id)
        self.assertEqual(events[-1]["status"], "failed")
        self.assertEqual(events[-1]["session_id"], session_id)

    def test_stdin_write_and_flush_failures_are_cleaned_up(self) -> None:
        """A broken pipe on the first request fails the task and reaps the process."""
        class FakeProcess(StubAppServer):
            """An app-server stand-in whose stdin breaks on write or flush and which records how it was stopped."""

            def __init__(self, fail_at):
                super().__init__(session_id)
                self.fail_at = fail_at
                self.terminated = False
                self.wait_calls = 0

            def write(self, _value):
                if self.fail_at == "write":
                    raise BrokenPipeError(32, "broken pipe")

            def flush(self):
                if self.fail_at == "flush":
                    raise BrokenPipeError(32, "broken pipe")

            def terminate(self):
                self.terminated = True
                super().terminate()

            def wait(self, timeout=None):
                self.wait_calls += 1
                return super().wait(timeout)

        session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        for fail_at in ("write", "flush"):
            with self.subTest(fail_at=fail_at), tempfile.TemporaryDirectory() as temp_dir:
                task_id = f"task-{fail_at}"
                task_dir = Path(temp_dir) / task_id
                proc = FakeProcess(fail_at)
                updates: list[dict[str, object]] = []
                events: list[dict[str, object]] = []
                server.state.running_processes.pop(task_id, None)
                task = {"task_id": task_id, "status": "queued"}

                def record_update(_task_id, **values):
                    task.update(values)
                    updates.append(values)
                    return True

                with (
                    isolated_app_folders(server, Path(temp_dir)),
                    patch.dict(server.state.tasks, {task_id: task}, clear=True),
                    patch.object(server.store, "task_dir", return_value=task_dir),
                    patch.object(
                        server,
                        "update_task",
                        side_effect=record_update,
                    ),
                    patch.object(
                        server,
                        "read_options",
                        return_value={
                            "task_timeout_seconds": 30,
                            "codex_sandbox": "workspace-write",
                        },
                    ),
                    patch.object(
                        server,
                        "sandbox_readiness",
                        return_value={"required": True, "ready": True},
                    ),
                    patch.object(server, "write_task_log"),
                    patch.object(server.subprocess, "Popen", return_value=proc),
                    patch.object(
                        server,
                        "fire_ha_event",
                        side_effect=lambda _event, data: (events.append(data) or True, ""),
                    ),
                    patch.object(server, "notify"),
                    patch.object(server, "refresh_usage_status_async"),
                ):
                    server.run_task(task_id, "inspect only", session_id=session_id)

                self.assertTrue(proc.terminated)
                self.assertGreaterEqual(proc.wait_calls, 1)
                self.assertNotIn(task_id, server.state.running_processes)
                self.assertEqual(updates[-1]["status"], "failed")
                self.assertEqual(updates[-1]["session_id"], session_id)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["session_id"], session_id)


if __name__ == "__main__":
    unittest.main()
