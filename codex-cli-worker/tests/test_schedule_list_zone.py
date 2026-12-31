"""Codex's list of schedules names the Home Assistant time zone and each next run in it. (#344)

The daily limits count the home's day, and a cron schedule cannot be turned on while the zone is unknown. (#550)
"""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
import unittest.mock
from zoneinfo import ZoneInfo

import test_scheduling as fixtures
from test_scheduling import NOW, proposal, scheduling
from test_server import server

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule

CHAT = 'zone-chat'
ZONE = 'America/Chicago'


def home(*parts):
    """The moment of a wall time in the home's zone."""
    return datetime(*parts, tzinfo=ZoneInfo(ZONE)).timestamp()


def log_runs(store, schedule_id, count, created):
    """Make the run log hold exactly this many finished runs of the schedule."""
    with store.connect() as db:
        db.execute('DELETE FROM runs')
        db.executemany('INSERT INTO runs(id,schedule_id,task_id,due,created,status) VALUES(?,?,?,?,?,?)',
                       [(f'run-{n}', schedule_id, f'chat-{n}', created, created, 'completed') for n in range(count)])


class ChatWorker(fixtures.FakeWorker):
    """The shared fake, for a schedule that a chat owns: the engine passes the chat's own fields too."""

    def submit(self, task_id, prompt, mode, name, schedule_id, **_own):
        return super().submit(task_id, prompt, mode, name, schedule_id)


class ListZoneTests(unittest.TestCase):
    setUp = fixtures.SchedulingApiTests.setUp
    request_owner = fixtures.SchedulingApiTests.request_owner

    def thread(self):
        server.state.tasks[CHAT] = {'status': 'running', 'current_turn_id': 'synthetic-turn'}
        return fixtures.open_exchange(self, CHAT)

    def call(self, operation, arguments, thread):
        return self.service.dispatch({'operation': operation, 'arguments': arguments, 'thread_id': thread})

    def test_the_list_names_the_zone_and_the_next_run_in_it(self):
        thread = self.thread()
        with unittest.mock.patch.object(self.service.worker, 'schedule_timezone', return_value='America/New_York'):
            self.call('propose_schedule', proposal(spec={'kind': 'cron', 'expression': '0 7 * * *'}), thread)
            answer = self.call('list_schedules', {}, thread)
        self.assertEqual(answer['timezone'], 'America/New_York')
        item = answer['items'][0]
        self.assertIn('7:00 AM', item['next_run'])
        self.assertIn('next_due', item)

    def test_a_wakeup_that_already_ran_has_no_next_run(self):
        thread = self.thread()
        saved = self.call('propose_schedule', proposal(spec={'kind': 'once', 'at': NOW + 60}), thread)
        store = self.service.engine().store
        row = store.schedules()[0]
        store.action(saved['schedule_id'], 'approve', NOW, row['revision'])
        scheduling.Engine(store, ChatWorker()).tick(NOW + 120)
        item = self.call('list_schedules', {}, thread)['items'][0]
        self.assertIsNone(item['next_due'])
        self.assertIsNone(item['next_run'])

    def test_without_a_zone_both_are_null_and_nothing_fails(self):
        thread = self.thread()
        self.call('propose_schedule', proposal(), thread)
        store = self.service.engine().store
        with unittest.mock.patch.object(self.service.worker, 'schedule_timezone', return_value=None):
            answer = self.call('list_schedules', {}, thread)
        self.assertIsNone(store.timezone)
        self.assertIsNone(answer['timezone'])
        self.assertIsNone(answer['items'][0]['next_run'])

    def test_the_owner_fields_stay_out_of_an_item(self):
        thread = self.thread()
        self.call('propose_schedule', proposal(), thread)
        item = self.call('list_schedules', {}, thread)['items'][0]
        self.assertNotIn('chat_id', item)
        self.assertNotIn('model', item)

    def test_the_page_learns_which_schedules_wait_at_a_daily_limit(self):
        now = home(2027, 3, 1, 17)
        with unittest.mock.patch.object(self.service.worker, 'schedule_timezone', return_value=ZONE), \
                unittest.mock.patch('time.time', return_value=now):
            store = self.service.engine().store
            own, other, paused = [store.save(proposal(name=name), owner=True, now=now - 3600)['id']
                                  for name in ('Own', 'Other', 'Paused')]
            tomorrow = store.save(proposal(spec={'kind': 'cron', 'expression': '0 7 * * *'}), owner=True, now=now)['id']
            store.action(paused, 'pause', now)
            for count, waiting in ((scheduling.MAX_SCHEDULE_DAILY_RUNS - 1, set()),
                                   (scheduling.MAX_SCHEDULE_DAILY_RUNS, {own}),
                                   (scheduling.MAX_DAILY_RUNS, {own, other})):
                with self.subTest(count=count):
                    log_runs(store, own, count, now - 60)
                    rows = self.request_owner('GET', '/schedules').json['schedules']
                    self.assertEqual({row['id'] for row in rows}, {own, other, paused, tomorrow})
                    self.assertEqual({row['id'] for row in rows if row['daily_limit']}, waiting)

    def test_without_a_zone_a_cron_schedule_is_not_turned_on_but_can_be_paused_and_deleted(self):
        store = self.service.engine().store
        cron = proposal(spec={'kind': 'cron', 'expression': '0 7 * * *'})
        store.action(store.save(cron, owner=True, now=NOW)['id'], 'pause', NOW)
        paused = store.schedules()[0]  # Read after the pause, which gave the schedule a new revision.
        waiting = store.save(cron, owner=False, author='codex', now=NOW)
        with unittest.mock.patch.object(self.service.worker, 'schedule_timezone', return_value=None):
            for item, action in ((paused, 'resume'), (waiting, 'approve')):
                with self.subTest(action=action):
                    route = f"/schedules/{item['id']}/"
                    answer = self.request_owner('POST', route + action, {'revision': item['revision']})
                    self.assertEqual(answer.status_code, 400)
                    self.assertIn('time zone is unavailable', answer.json['error'])
                    self.assertFalse(any(row['enabled'] for row in store.schedules()))
                    for allowed in ('pause', 'delete'):
                        self.assertEqual(self.request_owner('POST', route + allowed, {}).status_code, 200, allowed)
        self.assertEqual(store.schedules(), [])


class HomeDayTests(unittest.TestCase):
    def test_the_daily_limit_counts_the_homes_day(self):
        for what, ran, later, starts in (
            ('the same evening, the next UTC day', (2027, 3, 1, 17), (2027, 3, 1, 23, 59), False),
            ('the first moment of the next day', (2027, 3, 1, 23, 59), (2027, 3, 2), True),
            ('the last hour of a day of 25 hours', (2027, 11, 7, 0, 30), (2027, 11, 7, 23, 59), False),
            ('the first moment after a day of 23 hours', (2027, 3, 14, 23, 59), (2027, 3, 15), True),
        ):
            with self.subTest(what), tempfile.TemporaryDirectory() as folder:
                store = scheduling.Store(Path(folder) / 'schedules.sqlite3', zone=ZONE)
                item = store.save(proposal(), owner=True, now=home(*ran) - 3600)
                log_runs(store, item['id'], scheduling.MAX_SCHEDULE_DAILY_RUNS, home(*ran))
                self.assertEqual(store.reserve(home(*later), item['id']) is not None, starts)


if __name__ == '__main__':
    unittest.main()
