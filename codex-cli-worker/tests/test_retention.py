"""Chat retention: when a chat with no message for a while is deleted, and when the page warns about it."""
from __future__ import annotations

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

NOW = datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc)
DAY = 86400


def ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def chat(task_id: str, days: float, **extra) -> dict:
    return {"task_id": task_id, "status": "completed", "created_at": ago(days + 1), "updated_at": ago(days), **extra}


def due(chats, scheduled=None, days=14, active=()):
    """Run one pass over chats that have shown their warning for four days, or since the time a chat brings itself."""
    chats = [{retention.WARNED_SINCE: ago(4), **item} for item in chats]
    return retention.expired_ids(chats, NOW.timestamp(), days, scheduled or {}, active)


class SettingTests(unittest.TestCase):
    def test_default_is_14_and_the_value_is_clamped(self):
        cases = ((None, 14), ("x", 14), ("", 14), (0, 1), (-5, 1), (30, 30), ("30", 30), (9999, 365))
        for configured, expected in cases:
            with self.subTest(configured=configured):
                self.assertEqual(retention.retention_days({"chat_retention_days": configured}), expected)
        self.assertEqual(retention.retention_days({}), 14)


class ExpiryTests(unittest.TestCase):
    def test_a_chat_with_no_message_for_the_time_is_deleted_and_a_newer_one_is_kept(self):
        chats = [chat("old", 14.01), chat("edge", 13.99), chat("new", 1)]
        self.assertEqual(due(chats), ["old"])

    def test_the_setting_changes_the_time(self):
        chats = [chat("a", 5), chat("b", 2)]
        self.assertEqual(due(chats, days=3), ["a"])

    def test_a_pinned_chat_never_expires(self):
        self.assertEqual(due([chat("p", 400, pinned=True)]), [])
        self.assertIsNone(retention.deletion_warning(chat("p", 12, pinned=True), NOW.timestamp(), 14, {}))

    def test_a_scheduled_run_counts_as_a_message(self):
        run_time = (NOW - timedelta(days=2)).timestamp()
        self.assertEqual(due([chat("s", 30)], {"s": run_time}), [])
        self.assertEqual(due([chat("s", 30)], {"s": (NOW - timedelta(days=20)).timestamp()}), ["s"])

    def test_a_chat_with_an_approved_enabled_schedule_is_kept(self):
        schedules = [{"id": "x", "chat_id": "s", "approved": 1, "enabled": 1}]
        scheduled = retention.scheduled_activity(schedules, [])
        self.assertEqual(due([chat("s", 400)], scheduled), [])
        self.assertIsNone(retention.deletion_warning(chat("s", 400), NOW.timestamp(), 14, scheduled))

    def test_schedule_facts_come_from_runs_of_the_chats_own_schedules(self):
        schedules = [
            {"id": "a", "chat_id": "c1", "approved": 1, "enabled": 0},
            {"id": "b", "chat_id": "", "approved": 1, "enabled": 1},
            {"id": "c", "chat_id": "c2", "approved": 0, "enabled": 1},
        ]
        runs = [{"schedule_id": "a", "created": 100.0}, {"schedule_id": "a", "created": 300.0},
                {"schedule_id": "b", "created": 999.0}, {"schedule_id": "gone", "created": 5.0},
                {"schedule_id": "a", "created": True}]
        self.assertEqual(retention.scheduled_activity(schedules, runs), {"c1": 300.0})

    def test_a_running_or_waiting_chat_is_never_deleted(self):
        chats = [chat("r", 30, status="running"), chat("q", 30, status="queued"),
                 chat("w", 30, status="waiting_for_input"), chat("a", 30), chat("z", 30)]
        self.assertEqual(due(chats, active={"a"}), ["z"])

    def test_with_one_day_of_retention_a_message_starts_the_whole_warning_again(self):
        task = chat("n", 0)

        def pass_on_day(day):
            return retention.expired_ids([task], NOW.timestamp() + day * DAY, 1, {})

        self.assertEqual([pass_on_day(day) for day in (0, 1)], [[], []])
        task["updated_at"] = ago(-1.5)
        self.assertEqual([pass_on_day(day) for day in (2, 3, 4, 5)], [[], [], [], ["n"]])

    def test_a_chat_with_no_readable_time_is_kept(self):
        broken = {"task_id": "b", "status": "completed", "created_at": "soon", "updated_at": ""}
        self.assertEqual(due([broken]), [])

    def test_a_time_without_a_zone_is_read_as_utc(self):
        naive = {"task_id": "n", "status": "completed", "updated_at": "2026-05-01T00:00:00"}
        self.assertEqual(due([naive]), ["n"])

    def test_the_oldest_deletion_comes_first(self):
        # Each warning began three days before the end of the chat's time.
        chats = [chat(name, days, **{retention.WARNED_SINCE: ago(days - 11)}) for name, days in (("a", 20), ("b", 40))]
        self.assertEqual(due(chats), ["b", "a"])

    def test_a_chat_that_ages_normally_goes_on_its_day_and_a_message_starts_over(self):
        task = chat("n", 10)

        def pass_on_day(day):
            return retention.expired_ids([task], NOW.timestamp() + day * DAY, 14, {})

        self.assertEqual([pass_on_day(day) for day in range(5)], [[], [], [], [], ["n"]])
        task["updated_at"] = ago(-4)  # A message on day 4: the chat now ends on day 18.
        self.assertEqual(pass_on_day(4), [])
        # Found again only on day 30, it gets three new days of warning.
        self.assertEqual([pass_on_day(day) for day in (30, 32, 33)], [[], [], ["n"]])

    def test_a_noted_time_that_is_damaged_or_in_the_future_is_replaced(self):
        for value in ("soon", None, 5, ago(-400)):
            with self.subTest(value=value):
                task = chat("n", 20, **{retention.WARNED_SINCE: value})
                self.assertEqual(retention.expired_ids([task], NOW.timestamp(), 14, {}), [])
                self.assertEqual(retention.deletion_warning(task, NOW.timestamp(), 14, {})["days_left"], 3)


class WarningTests(unittest.TestCase):
    def warn(self, days_idle, **extra):
        return retention.deletion_warning(chat("w", days_idle, **extra), NOW.timestamp(), 14, {})

    def test_no_warning_until_the_last_three_days(self):
        self.assertIsNone(self.warn(10.9))
        self.assertEqual(self.warn(11.5)["days_left"], 3)
        self.assertEqual(self.warn(12.5)["days_left"], 2)
        self.assertEqual(self.warn(13.5)["days_left"], 1)

    def test_the_warning_names_the_deletion_time(self):
        warning = self.warn(13)
        self.assertEqual(warning["deletes_at"], (NOW + timedelta(days=1)).isoformat(timespec="seconds"))

    def test_no_warning_once_the_time_has_passed(self):
        self.assertIsNone(self.warn(14.5))


class ServerTests(unittest.TestCase):
    """The worker deletes an expired chat with its files, keeps the rest, and shows the warning."""

    def setUp(self):
        from app_folders import isolated_app_folders
        from chat_stores import own_runners
        from test_server import server
        self.server = server
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(isolated_app_folders(server, root / "app"))
        self.root = root / "tasks"
        stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name, value in (("task_activity", {}), ("message_queue", [])):
            stack.enter_context(patch.object(server.state, name, value))
        stack.enter_context(own_runners(server))
        stack.enter_context(patch.object(server, "task_root", return_value=self.root))
        stack.enter_context(patch.object(server.paths, "task_state_file", root / "index.json"))
        stack.enter_context(patch.object(server, "read_options", return_value={}))
        self.scheduled = {}
        # The deletion pass reads the name on server; the page's warning reads the data-keeping instance.
        for target in (server, server.data_keeping_engine):
            stack.enter_context(patch.object(target, "scheduled_chat_activity", side_effect=lambda: self.scheduled))
        for task_id, days, extra in (("20260101T000000Z-aaaaaaaa", 20, {}), ("20260102T000000Z-bbbbbbbb", 20, {"pinned": True}),
                                     ("20260103T000000Z-cccccccc", 1, {}), ("20260104T000000Z-dddddddd", 12, {})):
            server.state.tasks[task_id] = chat(task_id, days, **extra)
            (self.root / task_id).mkdir(parents=True)
            (self.root / task_id / "prompt.txt").write_text("hi", encoding="utf-8")
        self.ids = list(server.state.tasks)
        # The chat that is past its end has shown its warning; no pass has noted a time on the others.
        server.state.tasks[self.ids[0]][retention.WARNED_SINCE] = ago(9)
        self.times = server.paths.data_root / "chat_retention.json"
        self.off_for(1 / 24)

    def off_for(self, days):
        """Save that the last deletion pass ran this many days before NOW."""
        self.times.write_text(json.dumps({"last_pass": NOW.timestamp() - days * DAY}), encoding="utf-8")

    def pass_on_day(self, day):
        """Run a deletion pass this many days after NOW; all it knows of earlier passes is in the file."""
        return self.server.delete_expired_chats(NOW.timestamp() + day * DAY)

    def warning_on_day(self, day, task_id):
        """Return the warning that the page gets for the chat this many days after NOW."""
        with patch.object(self.server.time, "time", return_value=NOW.timestamp() + day * DAY):
            context = self.server.retention_context()
        return self.server.task_payload(self.server.state.tasks[task_id], summary=True, deletion=context)["deletion_warning"]

    def test_after_a_long_stop_a_due_chat_waits_three_days_with_one_fixed_date(self):
        date = (NOW + timedelta(days=3)).isoformat(timespec="seconds")
        # The days of the passes after a stop of three weeks, and the days that the last warning counts.
        cases = (("first pass", (0,), 3), ("restart on day two", (0, 0.7, 1.4, 2), 1),
                 ("second stop inside the wait", (0, 1.5), 2))
        for name, days, left in cases:
            with self.subTest(name):
                self.off_for(21)
                for day in days:
                    self.assertEqual(self.pass_on_day(day), [])
                self.assertEqual(self.warning_on_day(days[-1], self.ids[0]), {"deletes_at": date, "days_left": left})

    def test_a_chat_that_becomes_due_at_once_shows_its_warning_for_three_days(self):
        chat_id = self.ids[0]
        # What keeps a chat of 20 days until day 0: its own fields, its schedule facts, the setting in days.
        cases = (("unpinned", {"pinned": True}, {}, 14), ("schedule turned off", {}, {chat_id: float("inf")}, 14),
                 ("setting lowered", {}, {}, 30))
        for name, fields, scheduled, days in cases:
            with self.subTest(name):
                self.off_for(1 / 24)
                self.server.state.tasks.clear()
                self.server.state.tasks[chat_id] = chat(chat_id, 20, **fields)
                self.scheduled = scheduled
                self.server.read_options.return_value = {"chat_retention_days": days}
                self.assertEqual(self.pass_on_day(0), [])
                self.assertIsNone(self.warning_on_day(0, chat_id))
                self.server.state.tasks[chat_id]["pinned"] = False
                self.scheduled = {}
                self.server.read_options.return_value = {"chat_retention_days": 14}
                date = (NOW + timedelta(days=4)).isoformat(timespec="seconds")
                for day, left in ((1, 3), (2, 2), (3, 1)):
                    self.assertEqual(self.pass_on_day(day), [])
                    self.assertEqual(self.warning_on_day(day, chat_id), {"deletes_at": date, "days_left": left})
                self.assertEqual(self.pass_on_day(4), [chat_id])

    def test_warning_time_survives_restart_when_added_and_removed(self):
        chat_id = self.ids[0]
        task = self.server.state.tasks[chat_id]
        self.server.state.tasks.clear()
        self.server.state.tasks[chat_id] = task
        task.pop(retention.WARNED_SINCE)
        self.assertEqual(self.pass_on_day(0), [])
        self.server.state.tasks.clear()
        self.server.load_task_index()
        self.assertEqual(self.pass_on_day(1), [])
        self.assertEqual(self.warning_on_day(1, chat_id)["days_left"], 2)
        self.server.state.tasks[chat_id]["pinned"] = True
        self.assertEqual(self.pass_on_day(2), [])
        self.server.state.tasks.clear()
        self.server.load_task_index()
        self.server.state.tasks[chat_id]["pinned"] = False
        self.assertEqual(self.pass_on_day(3), [])
        self.assertEqual(self.warning_on_day(3, chat_id)["days_left"], 3)
        for day in (4, 5):
            self.assertEqual(self.pass_on_day(day), [])
        self.assertIn(chat_id, self.pass_on_day(6))

    def test_each_long_stop_that_outlasts_a_wait_starts_a_new_wait(self):
        self.off_for(21)
        self.scheduled = {self.ids[3]: float("inf")}
        self.pass_on_day(0)
        self.assertIn("not_before", json.loads(self.times.read_text(encoding="utf-8")))
        for kept in (self.ids[1], self.ids[3]):  # pinned, scheduled
            self.assertIsNone(self.warning_on_day(0, kept))
        # The app was off again when the wait ended, so the page could not show the warning; a new wait begins.
        date = (NOW + timedelta(days=8)).isoformat(timespec="seconds")
        for day, left in ((5, 3), (6, 2), (7, 1)):
            self.assertEqual(self.pass_on_day(day), [])
            self.assertEqual(self.warning_on_day(day, self.ids[0]), {"deletes_at": date, "days_left": left})
        # The first pass after a wait that the app was on for deletes the chat and ends the wait.
        self.assertEqual(self.pass_on_day(8), [self.ids[0]])
        self.assertEqual(sorted(self.server.state.tasks), sorted(self.ids[1:]))
        self.assertNotIn("not_before", json.loads(self.times.read_text(encoding="utf-8")))

    def test_a_stop_of_some_hours_waits_for_nothing(self):
        self.off_for(0.5)
        self.assertEqual(self.pass_on_day(0), [self.ids[0]])
        self.assertNotIn("not_before", json.loads(self.times.read_text(encoding="utf-8")))

    def test_a_missing_or_damaged_file_gives_one_wait(self):
        for content in (None, "", "{", "[]", '{"last_pass": "x"}', '{"last_pass": 1, "not_before": []}',
                        '{"last_pass": 1e999}', '{"last_pass": 1, "not_before": NaN}',
                        '{"last_pass": ' + '9' * 400 + '}'):
            with self.subTest(content=content):
                if content is None:
                    self.times.unlink()
                else:
                    self.times.write_text(content, encoding="utf-8")
                self.assertIsNone(self.warning_on_day(0, self.ids[0]))  # The page also works before the first pass.
                self.assertEqual(self.pass_on_day(0), [])
                self.assertEqual(self.warning_on_day(0, self.ids[0])["days_left"], 3)
        for day in (1, 2):  # The app stays on, so the wait ends on day 3.
            self.assertEqual(self.pass_on_day(day), [])
        self.assertEqual(self.pass_on_day(3), [self.ids[0], self.ids[3]])

    def test_only_the_expired_unpinned_chat_goes_with_its_files(self):
        deleted = self.server.delete_expired_chats(NOW.timestamp())
        self.assertEqual(deleted, [self.ids[0]])
        self.assertEqual(sorted(self.server.state.tasks), sorted(self.ids[1:]))
        self.assertFalse((self.root / self.ids[0]).exists())
        for kept in self.ids[1:]:
            self.assertTrue((self.root / kept / "prompt.txt").exists())

    def test_a_chat_with_a_message_waiting_in_the_queue_is_kept(self):
        entry = {"task_id": self.ids[0], "queue_id": "q1", "turn_id": "t1"}
        self.server.state.message_queue.append(entry)
        self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [])
        self.assertIn(self.ids[0], self.server.state.tasks)
        self.assertEqual(self.server.state.message_queue, [entry])

    def test_a_chat_that_waits_on_the_owner_is_kept_without_a_warning(self):
        due_id, warned_id = self.ids[0], self.ids[3]
        cases = (("question", {"status": "waiting_for_input"}),
                 ("permission", {"status": "interrupted", "approvals": [{"status": "pending"}]}))
        for name, fields in cases:
            with self.subTest(name):
                self.off_for(1 / 24)
                self.server.state.tasks[due_id] = chat(due_id, 20, **{retention.WARNED_SINCE: ago(9)}, **fields)
                self.server.state.tasks[warned_id] = chat(warned_id, 12, **fields)
                self.assertIsNone(self.warning_on_day(0, warned_id))
                self.assertEqual(self.pass_on_day(0), [])
                self.assertTrue((self.root / due_id / "prompt.txt").exists())
                # The wait ends with no new message: the chat first shows its whole warning.
                self.server.state.tasks[due_id].update(status="completed", approvals=[])
                self.assertEqual(self.pass_on_day(0.5), [])
                self.assertEqual(self.warning_on_day(0.5, due_id)["days_left"], 3)

    def test_the_schedules_are_read_again_before_a_chat_is_deleted(self):
        chat_id = self.ids[0]
        # What the second read gives, and whether the chat still has its noted warning time after a restart.
        for name, latest, noted in (("unreadable", None, True), ("resumed", {chat_id: float("inf")}, False)):
            with self.subTest(name):
                self.off_for(1 / 24)
                self.server.store.write_task(chat_id, self.server.state.tasks[chat_id])
                with patch.object(self.server, "scheduled_chat_activity", side_effect=[{}, latest]):
                    self.assertEqual(self.pass_on_day(0), [])
                self.assertTrue((self.root / chat_id / "prompt.txt").exists())
                saved = json.loads((self.root / chat_id / "task.json").read_text(encoding="utf-8"))
                self.assertEqual(retention.WARNED_SINCE in saved, noted)

    def test_a_chat_that_is_no_longer_due_is_kept_when_the_lock_is_taken(self):
        self.server.state.tasks[self.ids[0]]["pinned"] = True
        self.assertEqual(self.server.delete_chat(self.ids[0], lambda _id: False)[0], "active")
        self.assertTrue((self.root / self.ids[0] / "prompt.txt").exists())

    def test_a_pin_after_the_first_look_stops_the_deletion(self):
        real = self.server.retention.expired_ids
        calls = []

        def pin_after_first_look(*args, **kwargs):
            result = real(*args, **kwargs)
            if not calls:
                self.server.state.tasks[self.ids[0]]["pinned"] = True
            calls.append(1)
            return result

        with patch.object(self.server.retention, "expired_ids", side_effect=pin_after_first_look):
            self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [])
        self.assertIn(self.ids[0], self.server.state.tasks)

    def test_a_message_queued_after_the_first_look_stops_the_deletion(self):
        real = self.server.retention.expired_ids
        calls = []
        entry = {"task_id": self.ids[0], "queue_id": "q1", "turn_id": "t1"}

        def queue_after_first_look(*args, **kwargs):
            result = real(*args, **kwargs)
            if not calls:
                self.server.state.message_queue.append(entry)
            calls.append(1)
            return result

        with patch.object(self.server.retention, "expired_ids", side_effect=queue_after_first_look):
            self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [])
        self.assertIn(self.ids[0], self.server.state.tasks)
        self.assertEqual(self.server.state.message_queue, [entry])

    def test_the_chats_attachments_go_with_it(self):
        uploads = self.server.paths.attachments_root / self.ids[0] / "turn-1"
        uploads.mkdir(parents=True)
        (uploads / "photo.png").write_bytes(b"x")
        kept = self.server.paths.attachments_root / self.ids[2] / "turn-1"
        kept.mkdir(parents=True)
        (kept / "photo.png").write_bytes(b"x")
        self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [self.ids[0]])
        self.assertFalse((self.server.paths.attachments_root / self.ids[0]).exists())
        self.assertTrue((kept / "photo.png").exists())

    def test_nothing_is_deleted_when_the_schedules_cannot_be_read(self):
        with patch.object(self.server, "scheduled_chat_activity", return_value=None):
            self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [])
        self.assertEqual(len(self.server.state.tasks), 4)

    def test_a_scheduled_chat_survives(self):
        self.scheduled = {self.ids[0]: float("inf")}
        self.assertEqual(self.server.delete_expired_chats(NOW.timestamp()), [])

    def test_the_payload_carries_the_warning_only_in_the_last_days(self):
        context = (NOW.timestamp(), 14, {})
        warned = self.server.task_payload(self.server.state.tasks[self.ids[3]], summary=True, deletion=context)
        self.assertEqual(warned["deletion_warning"]["days_left"], 2)
        for kept in self.ids[1:3]:
            self.assertIsNone(self.server.task_payload(self.server.state.tasks[kept], summary=True, deletion=context)["deletion_warning"])
        self.assertIsNone(self.server.task_payload(self.server.state.tasks[self.ids[3]], summary=True)["deletion_warning"])

    def test_the_delete_route_keeps_its_answers(self):
        self.assertEqual(self.server.delete_chat("nope")[0], "missing")
        self.server.state.tasks[self.ids[2]]["status"] = "running"
        self.assertEqual(self.server.delete_chat(self.ids[2])[0], "active")


if __name__ == "__main__":
    unittest.main()
