"""Characterize retention decisions and the worker's handling of absent chat folders."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import retention  # noqa: E402

NOW = datetime(2027, 3, 15, 12, tzinfo=timezone.utc)


def chat(name, age, **extra):
    return {"task_id": name, "updated_at": (NOW - timedelta(days=age)).isoformat(), **extra}


class RetentionDecisions(unittest.TestCase):
    def test_iso_dates_accept_offsets_and_naive_utc_and_reject_invalid(self):
        instant = datetime(2027, 3, 1, 12, tzinfo=timezone.utc).timestamp()
        for value in ("2027-03-01T12:00:00", "2027-03-01T12:00:00+00:00", "2027-03-01T07:00:00-05:00"):
            with self.subTest(value=value):
                self.assertEqual(retention.seconds_of(value), instant)
        for value in (None, "", "not a date"):
            self.assertIsNone(retention.seconds_of(value))

    def test_schedule_activity_uses_latest_valid_run_and_keeps_enabled_chats(self):
        schedules = [{"id": "s1", "chat_id": "a", "approved": True, "enabled": False},
                     {"id": "s2", "chat_id": "a", "approved": False, "enabled": True},
                     {"id": "s3", "chat_id": "b", "approved": True, "enabled": True},
                     {"id": "s4", "chat_id": "", "approved": True, "enabled": True}]
        runs = [{"schedule_id": "s1", "created": 10}, {"schedule_id": "s2", "created": 20.5},
                {"schedule_id": "s1", "created": True}, {"schedule_id": "s3", "created": 40},
                {"schedule_id": "gone", "created": 100}]
        self.assertEqual(retention.scheduled_activity(schedules, runs), {"a": 20.5, "b": float("inf")})
        self.assertEqual(retention.scheduled_activity([], []), {})


class MissingFolders(unittest.TestCase):
    def test_worker_deletes_due_chats_with_empty_or_missing_folders(self):
        from app_folders import isolated_app_folders
        from chat_stores import own_runners
        from test_server import server

        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(isolated_app_folders(server, root / "app"))
            task_root = root / "tasks"
            for name, value in (("tasks", {}), ("task_activity", {}),
                                ("message_queue", [])):
                stack.enter_context(patch.object(server.state, name, value))
            stack.enter_context(own_runners(server))
            stack.enter_context(patch.object(server, "task_root", return_value=task_root))
            stack.enter_context(patch.object(server.paths, "task_state_file", root / "index.json"))
            stack.enter_context(patch.object(server, "read_options", return_value={}))
            stack.enter_context(patch.object(server, "scheduled_chat_activity", return_value={}))
            empty = "20270301T000000Z-aaaaaaaa"
            missing = "20270302T000000Z-bbbbbbbb"
            warned = {retention.WARNED_SINCE: (NOW - timedelta(days=9)).isoformat()}
            server.state.tasks.update({empty: chat(empty, 20, **warned), missing: chat(missing, 19, **warned)})
            (task_root / empty).mkdir(parents=True)
            self.assertFalse((task_root / missing).exists())
            # The app was on until now, so no wait after a long stop begins.
            (server.paths.data_root / "chat_retention.json").write_text(
                json.dumps({"last_pass": NOW.timestamp() - 3600}), encoding="utf-8")
            self.assertEqual(server.delete_expired_chats(NOW.timestamp()), [empty, missing])
            self.assertFalse((task_root / empty).exists())
            self.assertEqual(server.state.tasks, {})


if __name__ == "__main__":
    unittest.main()
