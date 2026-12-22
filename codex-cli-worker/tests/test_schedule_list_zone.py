"""Codex's list of schedules names the Home Assistant time zone and each next run in it. (#344)"""
import unittest
import unittest.mock

import test_scheduling as fixtures
from test_scheduling import NOW, proposal, scheduling
from test_server import server

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule

CHAT = 'zone-chat'


class ChatWorker(fixtures.FakeWorker):
    """The shared fake, for a schedule that a chat owns: the engine passes the chat's own fields too."""

    def submit(self, task_id, prompt, mode, name, schedule_id, **_own):
        return super().submit(task_id, prompt, mode, name, schedule_id)


class ListZoneTests(unittest.TestCase):
    setUp = fixtures.SchedulingApiTests.setUp

    def thread(self):
        server.tasks[CHAT] = {'status': 'running', 'current_turn_id': 'synthetic-turn'}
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


if __name__ == '__main__':
    unittest.main()
