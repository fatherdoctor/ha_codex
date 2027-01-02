"""Schedule time edges, durable reservations, owner authority and agent boundaries."""
import ast
import concurrent.futures
import dataclasses
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from test_server import server
from test_web_ui_repairs import run_js
import scheduling
import schedule_api
import scheduling_mcp
import tool_threads


def setUpModule():
    """These tests cover the scheduling code, which is switched off in this series; turn it on for them."""
    global _saved_switch
    _saved_switch = scheduling.SCHEDULED_RUNS
    scheduling.SCHEDULED_RUNS = True


def tearDownModule():
    scheduling.SCHEDULED_RUNS = _saved_switch


NOW = datetime(2027, 3, 1, tzinfo=timezone.utc).timestamp()


def proposal(**changes):
    return {'name': 'Sample inspection', 'prompt': 'Inspect the sample configuration.', 'mode': 'default',
            'spec': {'kind': 'interval', 'seconds': 3600}, **changes}


THREAD = '11111111-2222-4333-8444-555555555555'


def open_exchange(test, task_id):
    """Begin the task's running exchange and bind the chat's thread to it; return the thread id a request names."""
    server.ha_data.begin(task_id)
    tool_threads.CHATS.bind(task_id, THREAD)
    test.addCleanup(tool_threads.CHATS.release, task_id)
    test.addCleanup(server.ha_data.end, task_id)
    return THREAD


class FakeWorker:
    def __init__(self):
        self.tasks = {}; self.sent = []; self.blocked = False
    def busy(self, chat_id=''):
        return self.blocked
    def snapshot(self, task_id):
        return self.tasks.get(task_id)
    def submit(self, task_id, prompt, mode, name, schedule_id):
        self.sent.append((task_id, prompt, mode, name, schedule_id))
        self.tasks[task_id] = {'status': 'queued', 'current_turn_id': 'first-turn'}
        self.blocked = True
        return scheduling.Placed(task_id, 'first-turn')


class ScheduleStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'schedules.sqlite3'
        self.store = scheduling.Store(self.path)
        self.worker = FakeWorker(); self.engine = scheduling.Engine(self.store, self.worker)

    def save(self, **kwargs):
        return self.store.save(proposal(**kwargs), owner=True, now=NOW)

    def test_interval_has_minimum_and_rejects_nonfinite_and_bool(self):
        for value in (0, 59, True, 60.5, float('nan'), 366 * 86400 + 1):
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                self.save(spec={'kind': 'interval', 'seconds': value})
        self.assertEqual(self.save(spec={'kind': 'interval', 'seconds': 60})['next_due'], NOW + 60)

    def test_unsupported_modes_fields_and_oversized_prompts_are_refused(self):
        for payload in (proposal(mode='danger-full-access'), proposal(approved=True), proposal(prompt='x' * 16001), proposal(spec={'kind': 'shell', 'command': 'false'})):
            with self.assertRaises(ValueError):
                self.store.save(payload, owner=True, now=NOW)

    def test_once_requires_future_time_with_timezone(self):
        for at in (NOW, 'not-a-date', float('inf'), True):
            with self.assertRaises(ValueError):
                self.save(spec={'kind': 'once', 'at': at})
        value = self.save(spec={'kind': 'once', 'at': '2027-03-02T01:00:00+01:00'})
        self.assertEqual(value['next_due'], NOW + 86400)

    def test_cron_steps_ranges_lists_and_sunday_alias(self):
        value = self.save(spec={'kind': 'cron', 'expression': '*/15 0-2,23 * * 0,7'})
        self.assertEqual(datetime.fromtimestamp(value['next_due'], timezone.utc).isoformat(), '2027-03-07T00:00:00+00:00')
        spec = {'kind': 'cron', 'expression': '*/15 * * * *'}
        self.assertEqual(scheduling.next_due(spec, NOW + 59), NOW + 900)
        self.assertEqual(scheduling.next_due(spec, NOW + 900), NOW + 1800)

    def test_cron_day_fields_use_or_and_wildcard_uses_other_field(self):
        spec = {'kind': 'cron', 'expression': '0 0 2 * 3'}
        self.assertEqual(scheduling.next_due(spec, NOW), NOW + 86400)
        self.assertEqual(scheduling.next_due({'kind': 'cron', 'expression': '0 0 * * 3'}, NOW), NOW + 2 * 86400)
        self.assertEqual(scheduling.next_due({'kind': 'cron', 'expression': '0 0 */2 * 1'}, NOW), NOW + 14 * 86400)

    def test_cron_midnight_month_boundary_and_impossible_day(self):
        date = datetime(2027, 3, 31, 23, 59, tzinfo=timezone.utc).timestamp()
        self.assertEqual(scheduling.next_due({'kind': 'cron', 'expression': '0 0 1 * *'}, date), date + 60)
        for expression in ('0 0 31 2 *', '60 * * * *', '*/0 * * * *', '* * * *', '0 0 * JAN *', '0 0 * * 8', '* * * * * extra'):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                self.save(spec={'kind': 'cron', 'expression': expression})

    def test_agent_proposal_cannot_self_approve_or_be_edited_by_the_agent(self):
        value = self.store.save(proposal(), owner=False, author='codex', now=NOW)
        self.assertFalse(value['approved']); self.assertFalse(value['enabled'])
        self.engine.tick(NOW + 3601); self.assertEqual(self.worker.sent, [])
        with self.assertRaises(LookupError):
            self.store.save(proposal(prompt='Inspect another sample.'), owner=False, author='codex', now=NOW, schedule_id=value['id'])
        with self.assertRaises(ValueError):
            self.store.action(value['id'], 'approve', NOW, 'stale-revision')
        self.store.action(value['id'], 'approve', NOW, value['revision'])
        with self.assertRaises(LookupError):
            self.store.save(proposal(), owner=False, author='codex', now=NOW, schedule_id=value['id'])
        self.assertTrue(self.store.schedules()[0]['enabled'])

    def test_pause_resume_delete_and_expired_once(self):
        value = self.save(); self.store.action(value['id'], 'pause', NOW)
        self.engine.tick(NOW + 4000); self.assertFalse(self.worker.sent)
        self.store.action(value['id'], 'resume', NOW + 4000)
        self.assertEqual(self.store.schedules()[0]['next_due'], NOW + 7600)
        self.store.action(value['id'], 'delete', NOW)
        self.assertEqual(self.store.schedules(), [])
        once = self.save(spec={'kind': 'once', 'at': NOW + 60})
        with self.assertRaises(ValueError):
            self.store.action(once['id'], 'resume', NOW + 61)

    def test_restart_persists_schedule_and_coalesces_missed_intervals(self):
        self.save(); self.store = scheduling.Store(self.path); self.engine = scheduling.Engine(self.store, self.worker)
        self.engine.tick(NOW + 5 * 3600)
        self.assertEqual(len(self.worker.sent), 1)
        self.assertEqual(self.store.schedules()[0]['next_due'], NOW + 6 * 3600)
        self.engine.tick(NOW + 5 * 3600); self.assertEqual(len(self.worker.sent), 1)

    def test_timezone_change_keeps_waiting_due_run_and_recomputes_later_ones(self):
        """A waiting due cron run survives a zone change live or on reopen; future and reserved runs never replay."""
        chicago, winnipeg, denver = ZoneInfo('America/Chicago'), ZoneInfo('America/Winnipeg'), ZoneInfo('America/Denver')
        saved_at = datetime(2027, 3, 1, 8, 0, tzinfo=chicago).timestamp()
        before_due = datetime(2027, 3, 1, 8, 30, tzinfo=chicago).timestamp()
        due_chicago = datetime(2027, 3, 1, 9, 0, tzinfo=chicago).timestamp()
        after_due = datetime(2027, 3, 1, 9, 1, tzinfo=chicago).timestamp()
        free_at = datetime(2027, 3, 1, 9, 2, tzinfo=chicago).timestamp()
        next_winnipeg = datetime(2027, 3, 2, 9, 0, tzinfo=winnipeg).timestamp()
        today_denver = datetime(2027, 3, 1, 9, 0, tzinfo=denver).timestamp()
        cron = {'kind': 'cron', 'expression': '0 9 * * *'}
        cases = (
            ('busy live Chicago to Winnipeg', 'America/Winnipeg', False, 'busy', after_due,
             due_chicago, 1, next_winnipeg, [('queued', due_chicago)]),
            ('busy reopen Chicago to Winnipeg', 'America/Winnipeg', True, 'busy', after_due,
             due_chicago, 1, next_winnipeg, [('queued', due_chicago)]),
            ('busy live Chicago to Denver', 'America/Denver', False, 'busy', after_due,
             due_chicago, 1, today_denver, [('queued', due_chicago)]),
            ('future run', 'America/Denver', False, 'future', before_due,
             today_denver, 0, today_denver, []),
            ('reserved run', 'America/Winnipeg', True, 'reserved', after_due,
             next_winnipeg, 0, next_winnipeg, [('interrupted', due_chicago)]),
        )
        for index, (what, new_zone, reopen, state, change_at, due_after_change, sent_count,
                    due_after_tick, expected_runs) in enumerate(cases):
            with self.subTest(what):
                db_path = Path(self.temp.name) / f'zone-{index}.sqlite3'
                worker = FakeWorker()
                with patch.object(scheduling.time, 'time', return_value=saved_at):
                    store = scheduling.Store(db_path, zone='America/Chicago')
                engine = scheduling.Engine(store, worker)
                schedule = store.save(proposal(spec=cron), owner=True, now=saved_at)
                self.assertEqual(schedule['next_due'], due_chicago)
                if state == 'busy':
                    worker.blocked = True
                    engine.tick(after_due)
                    self.assertEqual((worker.sent, store.runs()), ([], []))
                elif state == 'reserved':
                    self.assertIsNotNone(store.reserve(due_chicago, schedule['id']))
                if reopen:
                    with patch.object(scheduling.time, 'time', return_value=change_at):
                        store = scheduling.Store(db_path, zone=new_zone)
                    engine = scheduling.Engine(store, worker)
                else:
                    store.set_timezone(new_zone, change_at)
                self.assertEqual(store.timezone, new_zone)
                self.assertEqual(store.schedules()[0]['next_due'], due_after_change)
                worker.blocked = False
                engine.tick(free_at)
                self.assertEqual(len(worker.sent), sent_count)
                self.assertEqual(store.schedules()[0]['next_due'], due_after_tick)
                self.assertEqual([(run['status'], run['due']) for run in store.runs()], expected_runs)

    def test_crash_between_reservation_and_task_save_is_not_retried(self):
        value = self.save(); self.store.reserve(NOW + 3600, value['id'])
        self.engine = scheduling.Engine(scheduling.Store(self.path), self.worker)
        self.engine.tick(NOW + 3601)
        self.assertEqual(self.store.runs()[0]['status'], 'interrupted')
        self.assertFalse(self.worker.sent)
        self.assertIn('not retried', self.store.runs()[0]['error'])

    def test_concurrent_reservations_only_claim_one_occurrence(self):
        value = self.save()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: scheduling.Store(self.path).reserve(NOW + 3600, value['id']), range(8)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_reservation_uses_current_approved_payload_after_edit_race(self):
        value = self.save()
        original = self.store.reserve
        def edited(now, schedule_id=None):
            self.store.save(proposal(prompt='Current approved sample.', spec={'kind': 'once', 'at': NOW + 1}), owner=True, now=NOW, schedule_id=value['id'])
            return original(now, schedule_id)
        with patch.object(self.store, 'reserve', side_effect=edited):
            self.engine.tick(NOW + 3600)
        self.assertEqual(self.worker.sent[0][1], 'Current approved sample.')

    def test_native_request_is_parked_and_never_auto_decided(self):
        self.save(mode='read-only'); self.engine.tick(NOW + 3600)
        task_id = self.worker.sent[0][0]
        self.worker.tasks[task_id] = {'status': 'running', 'approvals': [{'status': 'pending'}]}
        self.engine.tick(NOW + 7200)
        self.assertEqual(self.store.runs()[0]['status'], 'waiting_for_approval')
        self.assertEqual(len(self.worker.sent), 1)
        self.assertEqual(self.worker.sent[0][2], 'read-only')
        self.worker.tasks[task_id] = {'status': 'failed', 'approvals': [{'status': 'expired'}]}
        self.engine.reconcile(); self.assertEqual(self.store.runs()[0]['status'], 'failed')

    def test_a_run_with_a_step_that_needs_a_yes_stopped_early_once_it_ended(self):
        cases = (('running', 'run', 'running'), ('completed', 'run', 'stopped_early'),
                 ('completed', 'owner', 'stopped_early'))  # The last: a message of the owner follows the run.
        for status, current, expected in cases:
            with self.subTest(status=status, current=current):
                turns = [{'turn_id': 'run', 'status': status, 'needs_yes': [{'approval_id': 'a'}]},
                         {'turn_id': 'owner', 'status': 'running'}]
                task = {'status': status if current == 'run' else 'running', 'current_turn_id': current,
                        'turns': turns[:1] if current == 'run' else turns}
                self.assertEqual(scheduling.run_status(task, 'run'), expected)
        self.assertNotIn('stopped_early', scheduling.ACTIVE)

    def test_once_disables_after_claim_and_busy_skips(self):
        self.save(spec={'kind': 'once', 'at': NOW + 60})
        self.worker.blocked = True; self.engine.tick(NOW + 61)
        self.assertFalse(self.worker.sent); self.assertFalse(self.store.runs())
        self.worker.blocked = False; self.engine.tick(NOW + 62)
        self.assertFalse(self.store.schedules()[0]['enabled'])
        self.assertIsNone(self.store.schedules()[0]['next_due'])

    def test_daily_per_schedule_and_global_limits(self):
        value = self.save(spec={'kind': 'interval', 'seconds': 60})
        for i in range(scheduling.MAX_SCHEDULE_DAILY_RUNS):
            run = self.store.reserve(NOW + 60 * (i + 1), value['id']); self.assertIsNotNone(run)
            self.store.finish(run['id'], 'completed')
        self.assertIsNone(self.store.reserve(NOW + 5000, value['id']))
        self.assertIsNotNone(self.store.reserve(NOW + 86460, value['id']))
        for i in range(scheduling.MAX_DAILY_RUNS - scheduling.MAX_SCHEDULE_DAILY_RUNS):
            other = self.save(name=f'Other {i}', spec={'kind': 'once', 'at': NOW + 60})
            self.assertIsNotNone(self.store.reserve(NOW + 5000, other['id']))
        last = self.save(name='Last', spec={'kind': 'once', 'at': NOW + 60})
        self.assertIsNone(self.store.reserve(NOW + 5000, last['id']))

    def test_only_completed_run_history_is_pruned(self):
        with patch.object(scheduling, 'MAX_RUNS', 2):
            first = self.save(name='Pending', spec={'kind': 'once', 'at': NOW + 60})
            pending = self.store.reserve(NOW + 60, first['id'])
            for i in range(4):
                item = self.save(name=f'Done {i}', spec={'kind': 'once', 'at': NOW + 60})
                value = self.store.reserve(NOW + 60, item['id']); self.store.finish(value['id'], 'completed')
            runs = self.store.runs(); self.assertEqual(len(runs), 3)
            self.assertIn(pending['id'], {r['id'] for r in runs})

    def test_database_is_private_and_a_lead_author_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.save(proposal(), owner=False, author='lead', now=NOW)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        link = self.path.parent / 'linked.sqlite3'; link.symlink_to(self.path)
        with self.assertRaises(OSError):
            scheduling.Store(link)


class SchedulingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # The schedule service holds the worker's functions by name, so the two it shares with the worker's own
        # code are replaced in both places by one mock.
        worker = server.schedule_service.worker
        read_options = Mock(return_value={**server.state.default_options, 'codex_sandbox': 'workspace-write'})
        start = Mock()
        self.patches = [patch.object(worker, 'schedule_timezone', return_value='UTC'), patch.object(server.paths, 'data_root', self.root), patch.object(server.paths, 'task_state_file', self.root / 'tasks.json'),
                        patch.object(server, 'task_root', return_value=self.root / 'tasks'),
                        patch.object(server, 'read_options', read_options), patch.object(worker, 'read_options', read_options),
                        patch.object(server, 'api_token', return_value='synthetic-worker-credential'),
                        patch.object(server, 'lookup_ha_users', return_value=[{'id': 'synthetic-admin', 'is_active': True, 'group_ids': ['system-admin']}]),
                        patch.object(server, 'start_background_task', start), patch.object(worker, 'start_background_task', start),
                        patch.object(server, 'notify_permission_async')]
        for item in self.patches:
            item.start(); self.addCleanup(item.stop)
        server.state.tasks.clear(); server.state.active_task_runners.clear(); server.state.running_processes.clear(); server.state.message_queue.clear(); server.state.admin_cache.clear()
        self.addCleanup(server.state.tasks.clear); self.addCleanup(server.state.active_task_runners.clear); self.addCleanup(server.state.running_processes.clear)
        self.client = server.app.test_client(); self.service = server.schedule_service
        self.owner = {'X-Ingress-Path': '/sample', 'X-Remote-User-Id': 'synthetic-admin'}
        self.owner_env = {'REMOTE_ADDR': server.INGRESS_PROXY_IP}

    def request_owner(self, method, path, data=None):
        return self.client.open(path, method=method, json=data, headers=self.owner, environ_overrides=self.owner_env)

    def test_management_requires_real_ingress_administrator(self):
        with patch.object(server, 'lookup_ha_users', return_value=[]):
            self.assertEqual(self.request_owner('POST', '/schedules', proposal()).status_code, 403)
        server.state.admin_cache.clear()
        result = self.request_owner('POST', '/schedules', proposal())
        self.assertEqual(result.status_code, 201)
        self.assertTrue(result.json['schedule']['approved'])
        self.assertEqual(result.headers['Cache-Control'], 'no-store')

    def agent(self):
        """Open a running turn and return a function that sends one Codex socket request."""
        task_id = 'synthetic-task'; server.state.tasks[task_id] = {'status': 'running', 'current_turn_id': 'synthetic-turn'}
        thread = open_exchange(self, task_id)
        return lambda op, args: self.service.dispatch({'operation': op, 'arguments': args, 'thread_id': thread})

    def test_agent_proposal_cannot_activate_and_edit_invalidates_owner_approval(self):
        call = self.agent()
        result = call('propose_schedule', proposal())
        schedule = self.service.engine().store.schedules()[0]
        self.assertEqual(result['schedule_id'], schedule['id'])
        self.assertFalse(schedule['enabled']); self.assertFalse(schedule['approved'])
        endpoint = '/schedules/' + schedule['id'] + '/approve'
        self.assertEqual(self.client.post(endpoint, json={'revision': schedule['revision']}).status_code, 401)
        self.assertEqual(self.request_owner('POST', endpoint, {'revision': schedule['revision']}).status_code, 200)
        with self.assertRaises(LookupError):
            self.service.engine().store.save(proposal(prompt='Changed sample.'), owner=False, author='codex', now=NOW, schedule_id=schedule['id'])
        self.assertTrue(self.service.engine().store.schedules()[0]['approved'])
        with self.assertRaises(ValueError):
            call('propose_schedule', proposal(approved=True))

    def test_redacted_agent_prompt_cannot_be_blindly_approved(self):
        self.agent()('propose_schedule', proposal(prompt='A sample that must be hidden.'))
        value = self.service.engine().store.schedules()[0]
        with patch.object(server.schedule_service.worker, 'redact', side_effect=lambda text: '[redacted]' if 'must be hidden' in text else text):
            result = self.request_owner('POST', '/schedules/' + value['id'] + '/approve', {'revision': value['revision']})
        self.assertEqual(result.status_code, 400)
        self.assertFalse(self.service.engine().store.schedules()[0]['approved'])

    def test_owner_can_edit_pause_resume_and_delete(self):
        value = self.request_owner('POST', '/schedules', proposal()).json['schedule']
        route = '/schedules/' + value['id']
        self.assertEqual(self.request_owner('PATCH', route, proposal(mode='read-only')).status_code, 200)
        self.assertEqual(self.request_owner('POST', route + '/pause', {}).status_code, 200)
        self.assertFalse(self.request_owner('GET', '/schedules').json['schedules'][0]['enabled'])
        self.assertEqual(self.request_owner('POST', route + '/resume', {}).status_code, 200)
        self.assertEqual(self.request_owner('POST', route + '/delete', {}).status_code, 200)
        self.assertEqual(self.request_owner('GET', '/schedules').json['schedules'], [])

    def test_an_old_editor_change_is_refused_and_a_fresh_request_works(self):
        """One table of like cases: a pause followed by an old rename, and a changed prompt followed by an old delete.

        The newer state stays and the answer asks to open the changed schedule again; a request that carries the
        revision the row has now works. Each case also asks the store itself, so the refusal is checked inside the
        write transaction: an old toggle and an old delete are refused there too. The test catches the refusal as
        the ValueError it is and checks it by its name and words, so where the check is missing the test fails on
        an assertion, not on a name the old code does not have.
        """
        store = self.service.engine().store
        for case in ('a pause followed by an old rename', 'a changed prompt followed by an old delete'):
            with self.subTest(case=case):
                renames = case == 'a pause followed by an old rename'
                schedule_id = self.request_owner('POST', '/schedules', proposal()).json['schedule']['id']
                route = '/schedules/' + schedule_id
                opened = next(row['revision'] for row in store.schedules() if row['id'] == schedule_id)
                if renames:
                    store.action(schedule_id, 'pause', time.time())  # The newer change of the other window.
                    # The store itself refuses the old toggle, inside the transaction, and leaves the row paused.
                    with self.assertRaises(ValueError) as raised:
                        store.action(schedule_id, 'resume', time.time(), opened)
                    self.assertEqual(type(raised.exception).__name__, 'Stale')
                    self.assertIn('Open the changed schedule again', str(raised.exception))
                    refusal = self.request_owner('PATCH', route, {**proposal(name='Renamed sample'), 'revision': opened})
                else:
                    store.save(proposal(prompt='A changed prompt.'), owner=True, now=time.time(),
                               schedule_id=schedule_id)  # The newer change of the other window.
                    # The store itself refuses the old delete, inside the transaction, and leaves the row.
                    with self.assertRaises(ValueError) as raised:
                        store.action(schedule_id, 'delete', time.time(), opened)
                    self.assertEqual(type(raised.exception).__name__, 'Stale')
                    self.assertIn('Open the changed schedule again', str(raised.exception))
                    refusal = self.request_owner('POST', route + '/delete', {'revision': opened})
                self.assertEqual(refusal.status_code, 409, refusal.json)
                self.assertIn('Open the changed schedule again', refusal.json['error'])
                kept = next(row for row in store.schedules() if row['id'] == schedule_id)  # The newer state stays.
                self.assertEqual((kept['enabled'], kept['name'], kept['prompt']),
                                 (False, 'Sample inspection', 'Inspect the sample configuration.') if renames
                                 else (True, 'Sample inspection', 'A changed prompt.'))
                fresh = (self.request_owner('PATCH', route, {**proposal(name='Renamed sample'), 'revision': kept['revision']})
                         if renames else self.request_owner('POST', route + '/delete', {'revision': kept['revision']}))
                self.assertEqual(fresh.status_code, 200)
                rows = [row for row in store.schedules() if row['id'] == schedule_id]
                self.assertEqual(len(rows), int(renames))
                if renames:
                    self.assertEqual(rows[0]['name'], 'Renamed sample')

    def test_owner_saves_each_of_the_four_modes(self):
        """A new schedule and an edit take each mode, Full access also while its switch is off."""
        for switch in (False, True):
            for mode in ('default', 'auto-review', 'read-only', 'full-access'):
                with self.subTest(mode=mode, switch=switch), \
                        patch.object(server.full_access, 'is_on', return_value=switch):
                    made = self.request_owner('POST', '/schedules', proposal(mode=mode))
                    self.assertEqual((made.status_code, made.json['schedule']['mode']), (201, mode))
                    other = self.request_owner('POST', '/schedules', proposal()).json['schedule']
                    edited = self.request_owner('PATCH', '/schedules/' + other['id'], proposal(mode=mode))
                    self.assertEqual((edited.status_code, edited.json['schedule']['mode']), (200, mode))
                    saved = {row['id']: row['mode'] for row in self.service.engine().store.schedules()}
                    self.assertEqual((saved[made.json['schedule']['id']], saved[other['id']]), (mode, mode))

    def exchange_settings(self, task_id):
        """Return what Codex would get for the chat's current exchange, and then end that exchange."""
        proc = types.SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
        with patch.object(server, 'AppServerSession') as constructor, patch.object(server.paths, 'config_root', self.root):
            server.create_approval_session(task_id, proc, 'Sample prompt', self.root / 'final.json', None, {}, server.task_options(task_id))
        thread, turn = (constructor.call_args.kwargs[name] for name in ('thread_params', 'turn_params'))
        self.assertEqual((thread['approvalPolicy'], thread['approvalsReviewer']),
                         (turn['approvalPolicy'], turn['approvalsReviewer']))
        server.update_task(task_id, status='completed')
        server.state.active_task_runners.discard(task_id)
        return thread['sandbox'], turn['sandboxPolicy']['type'], turn['approvalPolicy'], turn['approvalsReviewer']

    def test_only_the_owners_wider_modes_are_not_narrowed_by_a_read_only_chat(self):
        """Each run continues one Read only chat; the owner's next message there is Read only again."""
        chat = 'sample-chat'
        read_only = ('read-only', 'readOnly', 'on-request', 'user')
        automatic = ('workspace-write', 'workspaceWrite', 'on-request', 'auto_review')
        full = ('danger-full-access', 'dangerFullAccess', 'on-request', 'user')
        server.state.tasks[chat] = {
            'task_id': chat, 'status': 'completed', 'title': 'Sample chat', 'prompt': 'First message',
            'session_id': THREAD, 'chat_settings': dict(server.DEFAULT_CHAT_SETTINGS), 'permission_mode': 'read-only',
            'current_turn_id': 'first', 'turns': [{'turn_id': 'first', 'message': 'First message', 'status': 'completed'}]}
        for item in (patch.object(server, 'session_available', return_value=True),
                     patch.object(self.service.worker, 'session_available', return_value=True)):
            item.start(); self.addCleanup(item.stop)

        def owner_message():
            sent = self.request_owner('POST', f'/tasks/{chat}/continue', {'message': 'Thanks'})
            self.assertEqual(sent.status_code, 200)

        for what, mode, by_owner, switch, expected in (
            ('Approve for me of the owner', 'auto-review', True, False, automatic),
            ('Ask for approval of the owner', 'default', True, False, read_only),
            ('a one-time wakeup that Codex set', 'default', False, False, read_only),
            ('Full access with the switch off', 'full-access', True, False, read_only),
            ('Full access with the switch on', 'full-access', True, True, full),
        ):
            with self.subTest(what), patch.object(server.full_access, 'is_on', return_value=switch):
                item = proposal(mode=mode, spec={'kind': 'once', 'at': time.time() + 3600})
                if by_owner:
                    self.assertEqual(self.request_owner('POST', '/schedules', {**item, 'chat_id': chat}).status_code, 201)
                else:
                    owner_message()  # Codex sets the wakeup in an exchange that a person started.
                    server.update_task(chat, status='running')
                    thread = open_exchange(self, chat)
                    answer = self.service.dispatch({'operation': 'propose_schedule', 'arguments': item, 'thread_id': thread})
                    self.assertTrue(answer['approved'])
                    self.assertEqual(self.exchange_settings(chat), read_only)
                self.service.engine().tick(time.time() + 7200)
                turn = server.current_turn(server.state.tasks[chat])
                self.assertEqual((turn['task_source'], turn['background_mode']), ('schedule', mode))
                self.assertEqual(self.exchange_settings(chat), expected)
                owner_message()
                self.assertEqual(self.exchange_settings(chat), read_only)

    def test_a_due_run_waits_only_for_a_message_that_is_ready_to_start(self):
        """A message held by its chat's question, or one whose chat works, does not stop the schedule of another chat."""
        self.addCleanup(server.state.message_queue.clear)
        server.read_options.return_value['simultaneous_chats'] = 2
        available = patch.object(self.service.worker, 'session_available', return_value=True)
        available.start(); self.addCleanup(available.stop)
        store = self.service.engine().store
        for what, status, starts in (('held by a question', 'waiting_for_input', True),
                                     ('its chat works', 'running', True),
                                     ('ready to start', 'completed', False)):
            with self.subTest(what):
                server.state.tasks.clear(); server.state.active_task_runners.clear(); server.state.message_queue.clear()
                for chat, state in (('message-chat', status), ('schedule-chat', 'completed')):
                    server.state.tasks[chat] = {
                        'task_id': chat, 'status': state, 'title': 'Sample chat', 'prompt': 'First message',
                        'session_id': THREAD, 'chat_settings': dict(server.DEFAULT_CHAT_SETTINGS), 'current_turn_id': 'first',
                        'turns': [{'turn_id': 'first', 'message': 'First message', 'status': state}]}
                entry = {'queue_id': 'a' * 32, 'task_id': 'message-chat', 'turn_id': 'b' * 32, 'message': 'Next message',
                         'sent_during_turn_id': 'first'}
                server.state.message_queue.append(entry)
                before = len(store.runs())
                schedule = store.save(proposal(chat_id='schedule-chat'), owner=True, now=time.time() - 3601)
                self.service.engine().tick()
                store.action(schedule['id'], 'delete', time.time())
                sources = [turn.get('task_source') for turn in server.state.tasks['schedule-chat']['turns']]
                self.assertEqual(sources, [None, 'schedule'] if starts else [None])
                self.assertEqual(len(store.runs()) - before, int(starts), 'a run that waits leaves no line in the run log')
                self.assertEqual(server.state.message_queue, [entry])
                if not starts:
                    with self.assertRaises(scheduling.Busy):
                        self.service.runner.submit('new-chat', 'Sample prompt', 'default', 'Sample', schedule['id'])

    def test_a_working_chat_holds_back_only_its_own_schedule(self):
        """Two schedules are due and one place is free; a schedule whose chat works stays due without a log line."""
        server.read_options.return_value['simultaneous_chats'] = 2
        available = patch.object(self.service.worker, 'session_available', return_value=True)
        available.start(); self.addCleanup(available.stop)
        store = self.service.engine().store
        for what, first_status, second_status, first_unfinished, second_runs in (
            ('the chat of the first works', 'running', 'completed', False, 1),
            ('the first has an unfinished run and the chat of the second works', 'waiting_for_input', 'running', True, 0),
        ):
            with self.subTest(what):
                server.state.tasks.clear(); server.state.active_task_runners.clear()
                for chat, state in (('first-chat', first_status), ('second-chat', second_status)):
                    server.state.tasks[chat] = {
                        'task_id': chat, 'status': state, 'title': 'Sample chat', 'prompt': 'First message',
                        'session_id': THREAD, 'chat_settings': dict(server.DEFAULT_CHAT_SETTINGS), 'current_turn_id': 'first',
                        'turns': [{'turn_id': 'first', 'message': 'First message', 'status': state}]}
                now = time.time()
                first = store.save(proposal(chat_id='first-chat'), owner=True, now=now - 7400)
                second = store.save(proposal(chat_id='second-chat'), owner=True, now=now - 3650)
                if first_unfinished:  # Its next time is then 100 seconds ago, still before the second's.
                    run = store.reserve(now - 3700, first['id'])
                    store.started(run['id'], scheduling.Placed('first-chat', 'first'))
                self.service.engine().tick(now)
                logged = [run['schedule_id'] for run in store.runs()]
                self.assertEqual(logged.count(first['id']), int(first_unfinished))
                self.assertEqual(logged.count(second['id']), second_runs)
                due = {row['id'] for row in store.schedules() if row['next_due'] <= now}
                self.assertEqual(due, {first['id']} if second_runs else {first['id'], second['id']})
                for schedule in (first, second):
                    store.action(schedule['id'], 'delete', now)

    def test_agent_cannot_answer_native_approval_or_create_bypass_fields(self):
        call = self.agent()
        self.assertEqual(self.client.post('/tasks/sample/approvals/sample', json={'decision': 'allow'}).status_code, 401)
        with self.assertRaises(ValueError):
            call('answer_approval', {'decision': 'allow'})
        for data in ({'mode': 'danger-full-access'}, {'approval_policy': 'never'}):
            with self.assertRaises(ValueError):
                call('propose_schedule', proposal(**data))
        self.assertEqual(self.service.engine().store.schedules(), [])
        server.start_background_task.assert_not_called()

    def test_oversized_or_malformed_json_do_not_launch(self):
        self.assertEqual(self.client.post('/schedules', data='not json', content_type='application/json', headers=self.owner, environ_overrides=self.owner_env).status_code, 400)
        self.assertEqual(self.request_owner('POST', '/schedules', proposal(prompt='x' * 70000)).status_code, 400)
        self.assertEqual(self.service.engine().store.schedules(), [])
        server.start_background_task.assert_not_called()

    def test_proposal_tool_requires_active_turn_and_has_no_approval_operation(self):
        task_id = 'synthetic-task'; call = self.agent()
        value = call('propose_schedule', proposal()); self.assertFalse(value['approved']); self.assertFalse(value['enabled'])
        self.assertEqual(len(call('list_schedules', {})['items']), 1)
        for operation in ('read_mailbox', 'post_mailbox'):   # removed; they are not operations any more
            with self.assertRaises(ValueError):
                call(operation, {})
        with self.assertRaises(ValueError):
            call('approve_schedule', {'id': value['schedule_id']})
        server.state.tasks[task_id]['current_turn_id'] = 'different-turn'
        with self.assertRaises(ValueError):
            call('propose_schedule', proposal())
        server.start_background_task.assert_not_called()

    def test_tool_pages_are_bounded_and_reject_invalid_limits(self):
        call = self.agent()
        for i in range(3):
            self.service.engine().store.save(proposal(name='Sample ' + str(i)), owner=False, author='codex', now=NOW + i)
        result = call('list_schedules', {'offset': 1, 'limit': 1})
        self.assertEqual(len(result['items']), 1); self.assertEqual(result['next_offset'], 2)
        for limit in (True, '1'):   # 0 and 21 are clamped now (tests/test_schedule_limit.py)
            with self.assertRaises(ValueError):
                call('list_schedules', {'limit': limit})

    def serve_tools(self):
        """Open an exchange and serve the tools on a real socket; return the task id, thread id and socket path."""
        # The HA pytest harness blocks sockets; allow only this local Unix
        # transport, keeping all IP networking blocked for this test.
        if os.environ.get('PYTEST_CURRENT_TEST'):
            import pytest_socket
            self.addCleanup(setattr, socket.socket, 'connect', socket.socket.connect)
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        task_id = 'synthetic-task'; server.state.tasks[task_id] = {'status': 'running', 'current_turn_id': 'synthetic-turn'}
        thread = open_exchange(self, task_id)
        path = self.root / 'schedules.sock'; listener = self.service.serve(path)
        self.addCleanup(listener.server_close); self.addCleanup(listener.shutdown)
        return task_id, thread, path

    def test_tool_transport_roundtrip_and_ended_exchange(self):
        task_id, thread, path = self.serve_tools()
        with patch.dict('os.environ', {'CODEX_SCHEDULE_SOCKET': str(path)}):
            response = scheduling_mcp.fetch('propose_schedule', proposal(), thread)
            self.assertTrue(response['ok']); self.assertFalse(response['enabled'])
            server.ha_data.end(task_id)
            self.assertFalse(scheduling_mcp.fetch('list_schedules', {}, thread)['ok'])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_proposal_says_whether_its_save_is_confirmed_refused_or_unknown(self):
        """Only a proposal that may have reached the service without a usable answer has an unknown outcome."""
        _, thread, path = self.serve_tools()
        store, real_answer = self.service.engine().store, self.service.answer
        saved, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        class ImpatientSocket(socket.socket):
            """A client that waits for the save, and then only a moment for the reply."""

            def makefile(self, *args, **kwargs):
                saved.wait(10)
                self.settimeout(0.05)
                return super().makefile(*args, **kwargs)

        def held_reply(raw):
            result = real_answer(raw)
            saved.set()
            release.wait(10)
            return result

        def unusable_reply(raw):
            real_answer(raw)
            return []

        def incomplete_reply(raw):
            real_answer(raw)
            return {'ok': True}

        impatient = types.SimpleNamespace(AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM, socket=ImpatientSocket)
        for what, extra, address, answer, client, ok, outcome, rows in (
            ('confirmed save', {}, path, real_answer, socket, True, None, 1),
            ('refused before the request is sent', {'approved': True}, path, real_answer, socket, False, None, 0),
            ('service not reachable', {}, self.root / 'absent.sock', real_answer, socket, False, None, 0),
            ('saved, reply lost', {}, path, held_reply, impatient, False, 'unknown', 1),
            ('saved, reply not usable', {}, path, unusable_reply, socket, False, 'unknown', 1),
            ('saved, reply incomplete', {}, path, incomplete_reply, socket, False, 'unknown', 1),
        ):
            with self.subTest(what), patch.dict('os.environ', {'CODEX_SCHEDULE_SOCKET': str(address)}), \
                    patch.object(self.service, 'answer', side_effect=answer), \
                    patch.object(scheduling_mcp, 'socket', client):
                before = len(store.schedules())
                wakeup = proposal(spec={'kind': 'once', 'at': time.time() + 3600}, **extra)
                response = scheduling_mcp.respond({'method': 'tools/call', 'params': {
                    'name': 'propose_schedule', 'arguments': wakeup, '_meta': {'threadId': thread}}})
                result = json.loads(response['content'][0]['text'])
                self.assertEqual((result['ok'], response['isError']), (ok, not ok), result)
                self.assertEqual(result.get('outcome'), outcome)
                self.assertEqual(len(store.schedules()) - before, rows)
                if outcome == 'unknown':  # The next step: where to look before another proposal.
                    self.assertIn('list_schedules', result['error'])
                    self.assertIn('Schedules', result['error'])

    def test_native_session_gets_actual_readonly_sandbox_and_on_request_approvals(self):
        task_id = 'synthetic-task'; server.state.tasks[task_id] = {'status': 'running', 'task_source': 'schedule', 'background_mode': 'read-only', 'current_turn_id': 'synthetic-turn'}
        proc = types.SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
        with patch.object(server, 'AppServerSession') as constructor:
            server.create_approval_session(task_id, proc, 'Sample prompt', self.root / 'final.json', None, {}, server.task_options(task_id))
        kwargs = constructor.call_args.kwargs
        self.assertEqual(kwargs['thread_params']['sandbox'], 'read-only')
        self.assertEqual(kwargs['turn_params']['sandboxPolicy'], {'type': 'readOnly', 'networkAccess': False})
        self.assertEqual(kwargs['turn_params']['approvalPolicy'], 'on-request')
        args = server.build_app_server_args()
        self.assertTrue(any('scheduling_mcp.py' in a for a in args))


class ScheduleWorkerInterfaceTests(unittest.TestCase):
    """ScheduleWorker lists exactly what schedule_api.py reads from the worker, and server.py passes each by name."""

    def setUp(self):
        """Collect the fields of the interface and the names that the module reads from the worker."""
        tree = ast.parse(Path(schedule_api.__file__).read_text(encoding='utf-8'))
        self.fields = {field.name for field in dataclasses.fields(schedule_api.ScheduleWorker)}

        def reads_worker(node):
            """True for `self.worker.<name>` and for `worker.<name>`, the two ways the module holds the worker."""
            held = node.value
            if isinstance(held, ast.Name):
                return held.id == 'worker'
            return (isinstance(held, ast.Attribute) and held.attr == 'worker'
                    and isinstance(held.value, ast.Name) and held.value.id == 'self')

        self.used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and reads_worker(node)}

    def test_the_interface_lists_each_name_that_the_module_reads_and_no_other(self):
        """A new use of the worker must be added to the interface; a name no longer used must leave it."""
        self.assertEqual(self.used, self.fields)

    def test_the_worker_passes_its_own_object_for_each_field(self):
        """Each field holds the object that server.py has under that name; the store and the data folder differ."""
        worker = server.schedule_service.worker
        self.assertIs(worker.store, server.store)
        self.assertIs(worker.message_queue, server.state.message_queue)
        self.assertEqual(worker.data_root(), server.paths.data_root)
        for name in sorted(self.fields - {'store', 'message_queue', 'data_root'}):
            self.assertIs(getattr(worker, name), getattr(server, name), name)


class RouteTableTests(unittest.TestCase):
    """The route table adds the four owner routes under the endpoint names they had before."""

    def test_each_route_has_its_method_and_endpoint(self):
        rules = {(rule.rule, method): rule.endpoint for rule in server.app.url_map.iter_rules()
                 if rule.rule.startswith('/schedules') for method in rule.methods - {'HEAD', 'OPTIONS'}}
        self.assertEqual(rules, {
            ('/schedules', 'GET'): 'schedules_list',
            ('/schedules', 'POST'): 'schedules_create',
            ('/schedules/<schedule_id>', 'PATCH'): 'schedules_edit',
            ('/schedules/<schedule_id>/<action>', 'POST'): 'schedules_action',
        })

    def test_each_route_asks_for_the_token_outside_ingress(self):
        """Without Ingress and without the worker API token, every route answers 401 and calls no handler."""
        client = server.app.test_client()
        with patch.object(server, 'is_ingress_request', return_value=False), \
                patch.object(server, 'api_token', return_value='sample-token'), \
                patch.object(schedule_api, 'state', side_effect=AssertionError('handler ran')):
            for method, path in (('get', '/schedules'), ('post', '/schedules'), ('patch', '/schedules/abc'),
                                 ('post', '/schedules/abc/approve')):
                with self.subTest(method=method, path=path):
                    self.assertEqual(getattr(client, method)(path, json={}).status_code, 401)


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class SchedulePageRevisionTests(unittest.TestCase):
    """The schedule windows send the revision their window showed; an old change is refused and the newer state stays."""

    def test_the_windows_send_the_revision_they_showed(self):
        """schedules.js runs in the VM harness against a worker mock that refuses an older revision, as the real one does.

        The list delete, the editor toggle and the editor delete each carry the revision their window showed, kept
        also after a background read brings a newer row; the newer state stays, and a request that carries the
        revision the row has now works.
        """
        result = run_js(r"""
const ctx = createDom(["settings", "schedule-dialog", "schedule-list", "schedule-runs", "schedule-timezone", "schedule-result"]);
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
vm.runInContext(`
  globalThis.sent = [];
  globalThis.rows = [{ id: "s1", name: "Sample", prompt: "Inspect the sample.", mode: "default", model: null,
    chat_id: "", author: "owner", approved: true, enabled: true, revision: "one", daily_limit: false,
    spec: { kind: "interval", seconds: 3600 }, next_due: null }];
  fetch = async (url, init) => {
    const path = String(url);
    const reply = (status, data) => ({ status, ok: status < 400, json: async () => data,
      clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } });
    if (!path.startsWith("schedules")) {
      return reply(200, { ok: true, task: { task_id: "x", title: "Chat" }, defaults: { reasoning_effort: "medium" }, models: [] });
    }
    if (!init || !init.method || init.method === "GET") {
      return reply(200, { ok: true, timezone: "UTC", schedules: globalThis.rows.map((item) => ({ ...item })), runs: [] });
    }
    const body = JSON.parse(init.body);
    globalThis.sent.push({ path, method: init.method, revision: body.revision });
    const row = globalThis.rows.find((item) => item.id === path.split("/")[1]);
    if (body.revision !== row.revision) {
      return reply(409, { ok: false, error: "This schedule changed since you opened it. Open the changed schedule again before changing it." });
    }
    if (path.endsWith("/delete")) globalThis.rows = globalThis.rows.filter((item) => item.id !== row.id);
    else if (path.endsWith("/pause")) { row.enabled = false; row.revision = "newer"; }
    return reply(200, { ok: true });
  };
`, ctx);
// The harness DOM does not keep a select's selectedOptions in step with its options; the editor reads the first.
ctx.document.getElementById("schedule-chat").selectedOptions = [{ value: "" }];
const dismiss = ctx.document.createElement("button");
dismiss.classList.add("icon-close");
ctx.document.getElementById("schedule-dialog").append(dismiss);
loadAssets(ctx, ["schedules.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      const settle = async () => { for (let index = 0; index < 10; index++) await _flush(); };
      const findButton = (root, label) => {
        for (const child of root.children || []) {
          if (child.tagName === "BUTTON" && child.textContent === label) return child;
          const found = findButton(child, label);
          if (found) return found;
        }
        return null;
      };
      const snaps = {};
      const snap = (name) => {
        snaps[name] = { editorOpen: $("schedule-dialog").open, error: $("schedule-error").textContent,
          result: $("schedule-result").textContent,
          rows: globalThis.rows.map((item) => ({ enabled: item.enabled, revision: item.revision })) };
      };
      $("settings").showModal();
      await settle();
      // A newer change reaches the worker; the rendered row still shows the revision it was drawn with.
      globalThis.rows[0].revision = "two";
      findButton($("schedule-list"), "Delete").click();
      await settle();
      snap("list");
      // The refusal read the list again, so the editor opens on the changed row.
      findButton($("schedule-list"), "Edit").click();
      await settle();
      // A newer pause reaches the worker, and a read brings it while the editor is open.
      globalThis.rows[0].revision = "three";
      globalThis.rows[0].enabled = false;
      $("settings").close();
      $("settings").showModal();
      await settle();
      // The editor still sends the revision it opened with; the worker refuses it and the newer state stays.
      $("schedule-toggle").click();
      await settle();
      snap("toggle");
      $("schedule-delete").click();
      await settle();
      snap("editor");
      // Opening the changed schedule again: the fresh delete carries the revision the new row shows and works.
      findButton($("schedule-list"), "Edit").click();
      await settle();
      $("schedule-delete").click();
      await settle();
      snap("fresh");
      globalThis.__out = { sent: globalThis.sent, snaps, rowLeft: globalThis.rows.length };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
""")
        self.assertEqual([(item["path"], item["method"], item.get("revision")) for item in result["sent"]],
                         [("schedules/s1/delete", "POST", "one"), ("schedules/s1/pause", "POST", "two"),
                          ("schedules/s1/delete", "POST", "two"), ("schedules/s1/delete", "POST", "three")])
        snaps = result["snaps"]
        self.assertIn("changed since you opened it", snaps["list"]["result"])
        self.assertEqual(snaps["list"]["rows"], [{"enabled": True, "revision": "two"}])
        self.assertEqual(snaps["toggle"]["rows"], [{"enabled": False, "revision": "three"}])
        self.assertIn("changed since you opened it", snaps["toggle"]["error"])
        self.assertTrue(snaps["toggle"]["editorOpen"])
        self.assertEqual(snaps["editor"]["rows"], [{"enabled": False, "revision": "three"}])
        self.assertIn("changed since you opened it", snaps["editor"]["error"])
        self.assertTrue(snaps["editor"]["editorOpen"])
        self.assertEqual(snaps["fresh"]["rows"], [])
        self.assertFalse(snaps["fresh"]["editorOpen"])
        self.assertEqual(result["rowLeft"], 0)
