"""Regression tests for worker server option defaults, storage atomicity, redaction, and notifications."""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server
import task_records


class ExchangeInfoCacheGithubTests(unittest.TestCase):
    """cached_exchange_info invalidates when github_service.can_work() changes under access_changed."""

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.dict(server.state.exchange_info_cache, clear=True))

    def test_can_work_change_under_access_changed_invalidates_cache(self) -> None:
        task_id = "20261201T000000Z-3c4d5e6f"
        server.state.tasks[task_id] = {"task_id": task_id, "created_at": "2026-12-01T00:00:00+00:00"}
        usable = False
        with (
            patch.object(server.ha_docs, "enabled", return_value=False),
            patch.object(server.github_service, "current_state", return_value="access_changed"),
            patch.object(server.github_service, "can_work", side_effect=lambda: usable),
        ):
            first = server.cached_exchange_info(task_id, None)
            self.assertNotIn("github", first.info)
            usable = True
            second = server.cached_exchange_info(task_id, None)

        self.assertIn("github", second.info)
        self.assertNotEqual(first.revision, second.revision)


class NotifyQuestionRedactionTests(unittest.TestCase):
    """notify_question redacts known secret values in question and choices before calling HA."""

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))

    def test_notify_question_redacts_question_and_choices(self) -> None:
        task_id = "20261201T000000Z-4d5e6f7a"
        turn_id = "2" * 32
        value = uuid.uuid4().hex
        server.state.tasks[task_id] = {
            "task_id": task_id,
            "status": "waiting_for_input",
            "current_turn_id": turn_id,
        }
        calls: list[tuple[str, dict]] = []
        with (
            patch.dict(os.environ, {"SUPERVISOR_TOKEN": value}),
            patch.object(server, "read_options", return_value={"notify_service": "notify.mobile_app_phone"}),
            patch.object(server, "call_ha_service", side_effect=lambda svc, data: calls.append((svc, data)) or (True, "")),
        ):
            server.notify_question(task_id, turn_id, f"Use {value}?", [f"Yes {value}", "No"])

        self.assertEqual(len(calls), 1)
        payload = calls[0][1]
        self.assertNotIn(value, payload["message"])
        self.assertIn("[redacted]", payload["message"])
        self.assertNotIn(value, payload["data"]["actions"][0]["title"])
        self.assertIn("[redacted]", payload["data"]["actions"][0]["title"])


class ActivityFileChangeRedactionTests(unittest.TestCase):
    """file_change activity steps redact secrets from both text and structured file paths."""

    def test_file_change_step_redacts_files_list_paths(self) -> None:
        value = uuid.uuid4().hex
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN": value}):
            step = server.activity_step_from_item({
                "id": "fc-1",
                "type": "file_change",
                "status": "completed",
                "changes": [{"path": f"/homeassistant/token-{value}.yaml", "kind": "add"}],
            })

        self.assertIsNotNone(step)
        self.assertNotIn(value, step["text"])
        self.assertNotIn(value, step["files"][0]["path"])
        self.assertIn("[redacted]", step["files"][0]["path"])


class SetApiTokenAtomicityTests(unittest.TestCase):
    """set_api_token writes atomically with mode 0600 and replaces symlinks without touching targets."""

    def test_replaces_symlink_with_0600_file_and_cleans_up_on_error(self) -> None:
        first_value = "example-first-value-" + "a" * 16
        second_value = "example-second-value-" + "b" * 16
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            token_path = root / "worker_api_token"
            outside = root / "outside.txt"
            outside.write_text("keep-me", encoding="utf-8")
            token_path.symlink_to(outside)

            with patch.object(server.paths, "worker_token_path", token_path):
                self.assertTrue(server.set_api_token(first_value))
                self.assertFalse(token_path.is_symlink())
                self.assertEqual(outside.read_text(encoding="utf-8"), "keep-me")
                self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
                self.assertEqual(token_path.read_text(encoding="utf-8"), first_value)

                with patch.object(server.os, "replace", side_effect=OSError("replace failed")):
                    with self.assertRaises(OSError):
                        server.set_api_token(second_value)

                self.assertEqual(token_path.read_text(encoding="utf-8"), first_value)
                self.assertEqual(sorted(p.name for p in root.iterdir()), ["outside.txt", "worker_api_token"])


class CreateSnapshotAtomicityTests(unittest.TestCase):
    """create_snapshot writes atomically with mode 0600 and leaves no partial file on error."""

    def test_failed_snapshot_leaves_no_partial_archive_or_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_root = root / "config"
            tasks_root = root / "tasks"
            run_dir = tasks_root / "chat-1" / "turns" / ("0" * 32)
            config_root.mkdir(parents=True)
            run_dir.mkdir(parents=True)
            (config_root / "automations.yaml").write_text("[]\n", encoding="utf-8")

            with (
                patch.object(server.paths, "config_root", config_root),
                patch.object(server, "task_root", return_value=tasks_root),
                patch.object(server, "get_run_dir", return_value=run_dir),
                patch.object(server.tarfile.TarFile, "add", side_effect=OSError("disk full")),
            ):
                with self.assertRaises(OSError):
                    server.create_snapshot("chat-1")

            self.assertEqual(list(run_dir.iterdir()), [])


class ConfiguredModelFallbackTests(unittest.TestCase):
    """configured_model falls back to Account default when model_choice is blank or None."""

    def test_empty_or_none_model_choice_falls_back_to_default(self) -> None:
        for choice in ("", "   ", None):
            with self.subTest(choice=choice):
                options = {"model_choice": choice}
                self.assertEqual(server.configured_model(options), "default")
                self.assertEqual(server.resolve_chat_settings({}, options)["model"], "default")


class FallbackReasoningEffortTests(unittest.TestCase):
    """resolve_chat_settings and default_effort choose a supported level when a live model lacks medium."""

    def test_live_model_without_medium_falls_back_to_first_supported_effort(self) -> None:
        live = (server.ChatModel("gpt-9-custom", "GPT-9 Custom", ("high", "max")),)
        now = server.time.monotonic()
        saved = dict(server.state.model_list_state)
        self.addCleanup(lambda: (server.state.model_list_state.clear(), server.state.model_list_state.update(saved)))
        server.state.model_list_state.update(models=live, default=None, read_at=now, tried_at=now, reading=False)

        resolved_default = server.resolve_chat_settings({"model": None, "reasoning_effort": None}, {"model_choice": "gpt-9-custom"})
        self.assertEqual(resolved_default["reasoning_effort"], "high")

        resolved_stale = server.resolve_chat_settings({"model": None, "reasoning_effort": "low"}, {"model_choice": "gpt-9-custom"})
        self.assertEqual(resolved_stale["reasoning_effort"], "high")


class FinishActivityFailureTests(unittest.TestCase):
    """finish_activity updates seq and duration_ms on open steps and redacts outcome on failure."""

    def test_failed_finish_activity_updates_running_step_and_redacts_outcome(self) -> None:
        task_id = "20261201T000000Z-5e6f7a8b"
        turn_id = "3" * 32
        value = uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "status": "running", "current_turn_id": turn_id}}, clear=True),
                patch.object(server.state, "task_activity", {}),
                patch.object(server, "task_root", return_value=Path(folder)),
                patch.dict(os.environ, {"SUPERVISOR_TOKEN": value}),
                patch.object(task_records, "write_task_log"),
            ):
                server.start_activity(task_id, turn_id)
                server.record_activity_event(task_id, {
                    "type": "item.started",
                    "item": {"id": "cmd-1", "type": "command_execution", "command": "ls", "status": "in_progress"},
                })
                before_seq = server.state.task_activity[task_id]["seq"]
                server.state.tasks[task_id].update(status="failed", summary=f"Stopped on {value}")
                server.finish_activity(task_id)
                stored = server.load_stored_activity(task_id, turn_id)

        self.assertIsNotNone(stored)
        cmd_step = next(step for step in stored["steps"] if step.get("id") == "cmd-1")
        outcome_step = stored["steps"][-1]
        self.assertEqual(cmd_step["status"], "failed")
        self.assertIsInstance(cmd_step["duration_ms"], int)
        self.assertGreater(cmd_step["seq"], before_seq)
        self.assertNotIn(value, outcome_step["text"])
        self.assertIn("[redacted]", outcome_step["text"])


class TaskPayloadNullFieldsTests(unittest.TestCase):
    """task_payload tolerates None in optional summary and chat_settings fields."""

    def test_none_summary_and_chat_settings_do_not_crash_or_stringify_none(self) -> None:
        task = {"task_id": "20261201T000000Z-6f7a8b9c", "status": "completed", "summary": None, "chat_settings": None}
        brief = server.task_payload(task, summary=True)
        full = server.task_payload(task)
        self.assertEqual(brief["summary"], "")
        self.assertEqual(full["chat_settings"], server.DEFAULT_CHAT_SETTINGS)


class StdinReaderResilienceTests(unittest.TestCase):
    """stdin_reader continues processing messages when set_api_token raises OSError."""

    def test_stdin_reader_survives_oserror_during_set_api_token(self) -> None:
        import io
        import json

        first_value = "example-first-stdin-" + "a" * 16
        second_value = "example-second-stdin-" + "b" * 16
        lines = io.StringIO(
            json.dumps({"command": "set_api_token", "token": first_value}) + "\n"
            + json.dumps({"command": "set_api_token", "token": second_value}) + "\n"
        )
        seen: list[str] = []

        def fake_set(value: str) -> bool:
            seen.append(value)
            if len(seen) == 1:
                raise OSError("disk full")
            return True

        with (
            patch.object(server.sys, "stdin", lines),
            patch.object(server, "set_api_token", side_effect=fake_set),
        ):
            server.stdin_reader()

        self.assertEqual(seen, [first_value, second_value])


if __name__ == "__main__":
    unittest.main()
