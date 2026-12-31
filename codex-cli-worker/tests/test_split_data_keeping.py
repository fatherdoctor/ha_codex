"""The split of retention and cleanup helpers: data_keeping.py and ha_docs.py never import server,
every name a test replaces on server reaches the moved code at the moment of the call,
and retention limits, removal order, and old folder cleanup stay intact.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.
from chat_stores import own_runners  # noqa: E402
import task_records  # noqa: E402
import uploads as uploads_module  # noqa: E402
import worker_constants  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]
PICTURE = b"\x89PNG\r\n\x1a\n" + b"0123456789"

MOVED_NAMES = (
    "remove_run_artifacts", "timestamp_seconds", "ended_before", "cleanup_backups",
    "chat_retention_days", "scheduled_chat_activity", "retention_times",
    "attachment_cleanup_loop", "backup_cleanup_loop",
)


def ago(**delta: float) -> str:
    """Return an ISO 8601 UTC timestamp offset from now."""
    return (datetime.now(timezone.utc) - timedelta(**delta)).replace(microsecond=0).isoformat()


class ImportTests(unittest.TestCase):
    """The data keeping and docs modules stand on their own without importing server."""

    def test_importing_the_modules_does_not_load_server(self):
        """In fresh processes, importing data_keeping and ha_docs leaves server out of sys.modules."""
        for module_name in ("data_keeping", "ha_docs"):
            with self.subTest(module=module_name):
                code = ("import sys; sys.path.insert(0, %r); "
                        "import %s; "
                        "raise SystemExit(1 if 'server' in sys.modules else 0)") % (str(WORKER), module_name)
                result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """Replaced folders, retention days, grace seconds, and helper functions reach moved code."""

    def test_replaced_folders_days_and_helpers_reach_data_keeping(self):
        """DATA_ROOT, read_options, backup_retention_days, task_root, store.task_dir, and helpers take effect."""
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / server.RETENTION_TIMES_NAME).write_text(
                json.dumps({"last_pass": 100.0, "not_before": 200.0}), encoding="utf-8"
            )
            stack.enter_context(patch.object(server.paths, "data_root", data_dir))
            self.assertEqual(server.retention_times(), (100.0, 200.0))

            stack.enter_context(patch.object(server, "read_options", return_value={"chat_retention_days": "400"}))
            self.assertEqual(server.chat_retention_days(), 365)

            fake_store = SimpleNamespace(
                schedules=lambda: [{"id": "s1", "chat_id": "chat-1", "approved": True, "enabled": True}],
                runs=lambda: [],
            )
            stack.enter_context(patch.object(server, "schedule_service",
                                             SimpleNamespace(engine=lambda: SimpleNamespace(store=fake_store))))
            self.assertEqual(server.scheduled_chat_activity(), {"chat-1": float("inf")})

            tasks_dir = root / "tasks"
            alt_dir = root / "alt_task_dir"
            turn_id = uuid.uuid4().hex
            task_id = "20261002T000000Z-abcdef12"
            run_dir = tasks_dir / task_id / "turns" / turn_id
            run_dir.mkdir(parents=True)
            alt_dir.mkdir(parents=True)
            stack.enter_context(patch.dict(server.state.tasks, {
                task_id: {
                    "task_id": task_id, "status": "completed", "current_turn_id": turn_id,
                    "turns": [{"turn_id": turn_id, "status": "completed", "completed_at": ago(days=8)}],
                },
            }, clear=True))
            stack.enter_context(own_runners(server))
            stack.enter_context(patch.object(server.state, "running_processes", {}))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server.store, "task_dir", return_value=alt_dir))
            stack.enter_context(patch.object(server, "backup_retention_days", return_value=5))

            calls: list[tuple[str, Path, tuple[str, ...] | None]] = []
            stack.enter_context(patch.object(server.data_keeping_engine, "remove_run_artifacts",
                                             side_effect=lambda rd, names: calls.append(("remove", rd, names))))
            stack.enter_context(patch.object(task_records, "drop_credential_backups",
                                             side_effect=lambda rd: calls.append(("drop", rd, None))))

            server.cleanup_backups()
            self.assertEqual(calls, [
                ("remove", run_dir, server.WORKING_FILES),
                ("drop", run_dir, None),
                ("remove", run_dir, server.BACKUP_ARTIFACTS),
            ])
            self.assertTrue((alt_dir / "task.json").is_file())

    def test_replaced_grace_seconds_controls_empty_folder_removal(self):
        """ATTACHMENT_FOLDER_GRACE_SECONDS and ATTACHMENTS_ROOT control cleanup of empty folders."""
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            uploads = Path(temporary).resolve() / "uploads"
            file_dir = uploads / "chat-files" / "turn-0"
            stale_dir = uploads / "chat-old" / "turn-1"
            fresh_dir = uploads / "chat-new" / "turn-2"
            for folder in (file_dir, stale_dir, fresh_dir):
                folder.mkdir(parents=True)
            old_file = file_dir / "old.png"
            old_file.write_bytes(PICTURE)
            now = 1_000_000_000.0
            os.utime(old_file, (now - 10 * 86400, now - 10 * 86400))
            os.utime(stale_dir, (now - 500, now - 500))
            os.utime(fresh_dir, (now - 30, now - 30))

            stack.enter_context(patch.object(server.paths, "attachments_root", uploads))
            stack.enter_context(patch.object(worker_constants, "ATTACHMENT_KEEP_DAYS", 7))
            stack.enter_context(patch.object(worker_constants, "ATTACHMENT_FOLDER_GRACE_SECONDS", 120))

            removed = server.cleanup_attachments(now=now)
            self.assertEqual(removed, 1)
            self.assertFalse(old_file.exists())
            self.assertFalse(stale_dir.exists())
            self.assertTrue(fresh_dir.is_dir())


class RetentionAndCleanupBehaviourTests(unittest.TestCase):
    """Retention limits, removal order, and old folder cleanup stay intact."""

    def test_the_retention_context_reads_the_schedules_only_after_a_good_start(self):
        """The context holds the time, the days, the schedule facts and the wait; it is None without the schedules."""
        chat_store = SimpleNamespace(
            schedules=lambda: [{"id": "s1", "chat_id": "chat-1", "approved": True, "enabled": True}], runs=lambda: [])

        def broken():
            raise OSError("unreadable")

        cases = (
            # label, the startup notice, the schedule engine, the expected context, how often the engine is opened
            ("a good start", "", lambda: SimpleNamespace(store=chat_store), (1000.0, 9, {"chat-1": float("inf")}, 200.0), 1),
            ("unreadable schedules", "", broken, None, 1),
            ("a failed start", "The disk is full.", lambda: SimpleNamespace(store=chat_store), None, 0),
        )
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary).resolve()
            (data_dir / server.RETENTION_TIMES_NAME).write_text(
                json.dumps({"last_pass": 100.0, "not_before": 200.0}), encoding="utf-8")
            for label, notice, open_engine, expected, opened in cases:
                with self.subTest(case=label), ExitStack() as stack:
                    engine = Mock(side_effect=open_engine)
                    stack.enter_context(patch.object(server.paths, "data_root", data_dir))
                    stack.enter_context(patch.object(server, "read_options", return_value={"chat_retention_days": 9}))
                    stack.enter_context(patch.object(server, "startup_notice", notice))
                    stack.enter_context(patch.object(server, "schedule_service", SimpleNamespace(engine=engine)))
                    stack.enter_context(patch.object(server.time, "time", return_value=1000.0))
                    self.assertEqual(server.retention_context(), expected)
                    self.assertEqual(engine.call_count, opened)

    def test_retention_limits_and_cleanup_loops_use_server_helpers(self):
        """chat_retention_days clamps to [1, 365], ended_before honors cutoff, and loops call their cleanup."""
        for raw, expected in ((None, 14), ("bad", 14), (0, 1), ("7", 7), (999, 365)):
            with self.subTest(raw=raw):
                self.assertEqual(server.chat_retention_days({"chat_retention_days": raw}), expected)
        cutoff = 1_700_000_000.0
        self.assertTrue(server.ended_before({"completed_at": "2023-01-01T00:00:00+00:00"}, cutoff))
        self.assertFalse(server.ended_before({"completed_at": ""}, cutoff))

        class StopLoop(BaseException):
            pass

        value = uuid.uuid4().hex
        for loop_fn, target, target_name, interval_name in (
            (server.attachment_cleanup_loop, uploads_module, "cleanup_attachments", "ATTACHMENT_CLEANUP_INTERVAL_SECONDS"),
            (server.backup_cleanup_loop, server.data_keeping_engine, "cleanup_backups", "BACKUP_CLEANUP_INTERVAL_SECONDS"),
        ):
            with self.subTest(loop=target_name), ExitStack() as stack:
                stack.enter_context(patch.object(worker_constants, interval_name, 42))
                stack.enter_context(patch.object(target, target_name, side_effect=RuntimeError(value)))
                masked = stack.enter_context(patch.object(server, "redact", return_value="[masked]"))
                sleeps = stack.enter_context(patch.object(server.time, "sleep", side_effect=StopLoop))
                with self.assertRaises(StopLoop):
                    loop_fn()
                masked.assert_called_once_with(value)
                sleeps.assert_called_once_with(42)

    def test_old_folder_cleanup_preserves_symlink_targets_and_skips_active_runs(self):
        """remove_run_artifacts unlinks symlinks without deleting targets, and cleanup_backups respects retention."""
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            outside = root / "outside"
            outside.mkdir()
            kept = outside / "kept.yaml"
            kept.write_text("keep: true\n", encoding="utf-8")

            tasks_dir = root / "tasks"
            task_id = "20261002T000000Z-abcdef12"
            old_turn = uuid.uuid4().hex
            recent_turn = uuid.uuid4().hex
            active_turn = uuid.uuid4().hex

            for turn_id in (old_turn, recent_turn, active_turn):
                run_dir = tasks_dir / task_id / "turns" / turn_id
                (run_dir / "recovery").mkdir(parents=True)
                (run_dir / "recovery" / "automations.yaml").write_text("old", encoding="utf-8")
                (run_dir / server.BASELINE_FILE).write_text("{}", encoding="utf-8")
                (run_dir / server.SNAPSHOT_FILE).write_text("tgz", encoding="utf-8")
                (run_dir / "prompt.txt").write_text("hi", encoding="utf-8")
            (tasks_dir / task_id / "turns" / old_turn / server.BACKUP_DIR).symlink_to(outside, target_is_directory=True)

            stack.enter_context(patch.dict(server.state.tasks, {
                task_id: {
                    "task_id": task_id, "status": "running", "current_turn_id": active_turn,
                    "turns": [
                        {"turn_id": old_turn, "status": "completed", "completed_at": ago(days=20)},
                        {"turn_id": recent_turn, "status": "completed", "completed_at": ago(days=2)},
                        {"turn_id": active_turn, "status": "running", "created_at": ago(days=20)},
                    ],
                },
            }, clear=True))
            stack.enter_context(own_runners(server))
            stack.enter_context(patch.object(server.state, "running_processes", {}))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server, "backup_retention_days", return_value=7))

            server.cleanup_backups()

            self.assertTrue(kept.is_file())
            self.assertFalse((tasks_dir / task_id / "turns" / old_turn / server.BACKUP_DIR).exists())
            self.assertFalse((tasks_dir / task_id / "turns" / old_turn / server.SNAPSHOT_FILE).exists())
            self.assertTrue((tasks_dir / task_id / "turns" / old_turn / "prompt.txt").is_file())
            self.assertFalse((tasks_dir / task_id / "turns" / recent_turn / server.BASELINE_FILE).exists())
            self.assertTrue((tasks_dir / task_id / "turns" / recent_turn / server.SNAPSHOT_FILE).is_file())
            self.assertTrue((tasks_dir / task_id / "turns" / active_turn / server.BASELINE_FILE).is_file())


if __name__ == "__main__":
    unittest.main()
