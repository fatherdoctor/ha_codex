"""Schedule run history, daily limits and cleanup of schedule-only chats."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_scheduling as fixtures
from test_scheduling import NOW, proposal, scheduling
from test_server import server


class RunHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'schedules.sqlite3'
        self.store = scheduling.Store(self.path)

    def schedule(self, name='Sample schedule'):
        return self.store.save(proposal(name=name, spec={'kind': 'interval', 'seconds': 60}), owner=True, now=NOW)

    def test_sixth_run_hides_the_oldest_and_the_failed_run_counts(self):
        schedule = self.schedule()
        other = self.schedule('Other schedule')
        for number in range(1, 7):
            run = self.store.reserve(NOW + 60 * number, schedule['id'])
            self.store.finish(run['id'], 'failed' if number == 4 else 'completed')
        other_run = self.store.reserve(NOW + 400, other['id'])
        own = [row for row in self.store.runs() if row['schedule_id'] == schedule['id']]
        self.assertEqual([row['created'] for row in own], [NOW + 60 * n for n in (6, 5, 4, 3, 2)])
        self.assertEqual(own[2]['status'], 'failed')
        self.assertIn(other_run['id'], {row['id'] for row in self.store.runs()})

    def test_daily_limits_still_count_rows_that_the_view_hides(self):
        schedule = self.schedule()
        for number in range(1, scheduling.MAX_SCHEDULE_DAILY_RUNS + 1):
            run = self.store.reserve(NOW + 60 * number, schedule['id'])
            self.store.finish(run['id'], 'completed')
        self.assertEqual(len(self.store.runs()), 5)
        self.assertIsNone(self.store.reserve(NOW + 5000, schedule['id']))
        for number in range(scheduling.MAX_DAILY_RUNS - scheduling.MAX_SCHEDULE_DAILY_RUNS):
            other = self.schedule(f'Other {number}')
            run = self.store.reserve(NOW + 5000, other['id'])
            self.store.finish(run['id'], 'completed')
        last = self.schedule('Last')
        self.assertIsNone(self.store.reserve(NOW + 5000, last['id']))
        self.assertIsNotNone(self.store.reserve(NOW + 2 * 86400 + 60, schedule['id']))
        with self.store.connect() as db:
            old = db.execute('SELECT count(*) FROM runs WHERE schedule_id=? AND created<?',
                             (schedule['id'], NOW + 86400)).fetchone()[0]
        self.assertEqual(old, 4)

    def test_upgrade_prunes_old_history_and_keeps_an_older_active_run(self):
        schedule = self.schedule()
        with self.store.connect() as db:
            db.executemany('INSERT INTO runs(id,schedule_id,task_id,due,created,status) VALUES(?,?,?,?,?,?)',
                           [(str(n), schedule['id'], f'chat-{n}', NOW + n, NOW + n,
                             'waiting_for_input' if n == 0 else 'completed') for n in range(7)])
        with patch.object(scheduling.time, 'time', return_value=NOW + 2 * 86400):
            reopened = scheduling.Store(self.path)
        self.assertEqual([row['id'] for row in reopened.runs()], ['6', '5', '4', '3', '0'])
        self.assertEqual([row['id'] for row in reopened.active_runs()], ['0'])
        with reopened.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 5)


class ScheduleChatCleanupTests(unittest.TestCase):
    setUp = fixtures.SchedulingApiTests.setUp

    def start_cleanup(self):
        store = self.service.engine().store
        store.chat_cleanup_from = NOW
        schedule = store.save(proposal(), owner=True, now=NOW)
        self.addCleanup(server.state.message_queue.clear)
        attachments = patch.object(server.paths, 'attachments_root', self.root / 'attachments')
        attachments.start()
        self.addCleanup(attachments.stop)
        return store, schedule

    def add_chat(self, number, schedule):
        task_id = f'scheduled-chat-{number}'
        task_dir = self.root / 'tasks' / task_id
        task_dir.mkdir(parents=True)
        (task_dir / 'user-prompt.txt').write_text('Inspect the sample configuration.')
        server.state.tasks[task_id] = {
            'task_id': task_id,
            'schedule_id': schedule['id'],
            'task_source': 'schedule',
            'created_at': datetime.fromtimestamp(NOW + number, timezone.utc).isoformat(),
            'status': 'completed',
            'turns': [{'turn_id': 'scheduled-turn', 'task_source': 'schedule'}],
        }
        return task_id

    def test_scheduler_removes_the_sixth_oldest_chat_and_its_files(self):
        store, schedule = self.start_cleanup()
        ids = [self.add_chat(n, schedule) for n in range(6)]
        engine = self.service.engine()
        self.assertIs(engine.store, store)
        self.service.stop.clear()
        self.addCleanup(self.service.stop.clear)
        with patch.object(engine, 'tick'), patch.object(self.service.stop, 'wait', side_effect=lambda _: self.service.stop.set()):
            self.service.loop()
        self.assertEqual(set(server.state.tasks), set(ids[1:]))
        self.assertFalse((self.root / 'tasks' / ids[0]).exists())

    def test_chats_opened_before_the_update_stay_and_do_not_count(self):
        store, schedule = self.start_cleanup()
        before = [self.add_chat(n, schedule) for n in range(-7, 0)]
        after = [self.add_chat(n, schedule) for n in range(6)]
        self.service.runner.trim_schedule_chats(store)
        self.assertEqual(set(server.state.tasks), {*before, *after[1:]})

    def test_person_replies_and_existing_destination_chats_are_kept(self):
        store, schedule = self.start_cleanup()
        user_chat, replied_chat, continued_chat, old_chat = [self.add_chat(n, schedule) for n in range(4)]
        server.state.tasks[user_chat].pop('task_source')
        server.state.tasks[user_chat]['turns'].insert(0, {'turn_id': 'user-turn', 'message': 'Inspect a room.'})
        server.state.tasks[replied_chat]['turns'].append({'turn_id': 'user-reply', 'message': 'Send a summary.'})
        server.state.tasks[continued_chat]['turns'].append({'turn_id': 'scheduled-reply', 'task_source': 'schedule'})
        for n in range(4, 9):
            self.add_chat(n, schedule)
        self.service.runner.trim_schedule_chats(store)
        self.assertTrue({user_chat, replied_chat, continued_chat}.issubset(server.state.tasks))
        self.assertNotIn(old_chat, server.state.tasks)

    def test_active_runs_configured_destinations_and_pinned_chats_are_kept(self):
        store, schedule = self.start_cleanup()
        active, target, pinned, old_chat = [self.add_chat(n, schedule) for n in range(4)]
        for n in range(4, 9):
            self.add_chat(n, schedule)
        run = store.reserve(NOW + 3600, schedule['id'])
        store.started(run['id'], scheduling.Placed(active, 'scheduled-turn'))
        store.save(proposal(name='Target schedule', chat_id=target), owner=True, now=NOW)
        server.state.tasks[pinned]['pinned'] = True
        self.service.runner.trim_schedule_chats(store)
        self.assertTrue({active, target, pinned}.issubset(server.state.tasks))
        self.assertNotIn(old_chat, server.state.tasks)

    def test_delete_rechecks_for_a_message_queued_after_the_candidate_scan(self):
        store, schedule = self.start_cleanup()
        ids = [self.add_chat(n, schedule) for n in range(6)]
        delete_chat = server.delete_chat

        def queue_before_deleting(task_id, still_due):
            with server.state.lock:
                server.state.message_queue.append({'task_id': task_id})
            return delete_chat(task_id, still_due)

        with patch.object(server.schedule_service.worker, 'delete_chat', side_effect=queue_before_deleting) as deletion:
            self.service.runner.trim_schedule_chats(store)
        deletion.assert_called_once()
        self.assertEqual(set(server.state.tasks), set(ids))
