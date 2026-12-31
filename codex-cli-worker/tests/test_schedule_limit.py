"""Page sizes and refusal reasons for the codex_scheduling tools.

A model asked list_schedules for 50 schedules and got only the generic
"Invalid, refused or expired scheduling request.", so it could not correct
itself. A limit outside 1-20 is now clamped, and every refusal on this path
says its reason.
"""
import io
import json
import unittest
from unittest.mock import patch

from test_server import server
import scheduling
import scheduling_mcp
import test_scheduling
from test_scheduling import NOW

GENERIC = 'Invalid, refused or expired scheduling request.'
ROWS = 25          # more than one full page of 20


class ServiceSocket:
    """A connection of the MCP tool that hands the request line to the service without a real socket."""

    def __init__(self, service):
        self.service = service; self.reply = b''

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def settimeout(self, _seconds):
        pass

    def connect(self, _path):
        pass

    def sendall(self, data):
        self.reply = json.dumps(self.service.answer(data)).encode() + b'\n'

    def makefile(self, _mode):
        return io.BytesIO(self.reply)


class ScheduleLimitTests(unittest.TestCase):
    setUp = test_scheduling.SchedulingApiTests.setUp
    request_owner = test_scheduling.SchedulingApiTests.request_owner

    def begin_turn(self):
        task_id = 'synthetic-task'
        server.state.tasks[task_id] = {'status': 'running', 'current_turn_id': 'synthetic-turn'}
        return task_id, test_scheduling.open_exchange(self, task_id)

    def fill(self):
        store = self.service.engine().store
        for i in range(ROWS):
            store.save(test_scheduling.proposal(name=f'Sample {i}'), owner=True, now=test_scheduling.NOW)

    def ask(self, thread, operation, arguments):
        """One request through the socket handler's code path, as the MCP tool sends it."""
        raw = json.dumps({'operation': operation, 'arguments': arguments, 'thread_id': thread}).encode() + b'\n'
        return self.service.answer(raw)

    def test_limit_is_clamped_for_each_tool(self):
        _, thread = self.begin_turn()
        self.fill()
        operation = 'list_schedules'
        for limit, size, next_offset in ((0, 1, 1), (1, 1, 1), (20, 20, 20), (21, 20, 20), (50, 20, 20)):
            with self.subTest(operation=operation, limit=limit):
                result = self.ask(thread, operation, {'limit': limit})
                self.assertTrue(result['ok'], result)
                self.assertEqual(len(result['items']), size)
                self.assertEqual(result['next_offset'], next_offset)
        # the next page after a clamped one holds the rest
        rest = self.ask(thread, operation, {'offset': 20, 'limit': 50})
        self.assertEqual(len(rest['items']), ROWS - 20)
        self.assertIsNone(rest['next_offset'])

    def test_every_page_offered_after_long_wakeup_history_can_be_read(self):
        # A review found the owner's one schedule last behind 140 spent wakeups, and next_offset=140 refused.
        store = self.service.engine().store
        _, thread = self.begin_turn()
        reminder = store.save(test_scheduling.proposal(name='Owner reminder'), owner=True, now=NOW)
        waiting = store.save(test_scheduling.proposal(name='Codex hourly'), owner=False, author='codex', now=NOW + 1)
        spent = 140
        for index in range(spent):
            due = NOW + 600 + index * 86400  # one a day: scheduled runs have a daily limit too
            item = store.save(test_scheduling.proposal(name=f'Wakeup {index}', spec={'kind': 'once', 'at': due}),
                              owner=False, author='codex', now=NOW + 2 + index)
            self.assertIsNotNone(store.reserve(due, item['id']))
        seen, offset = [], 0
        while offset is not None:
            result = self.ask(thread, 'list_schedules', {'offset': offset, 'limit': 20})
            self.assertTrue(result['ok'], result)
            seen += [item['id'] for item in result['items']]
            offset = result['next_offset']
        self.assertEqual(seen[:2], [waiting['id'], reminder['id']])  # active ones and proposals come first
        self.assertEqual(len(seen), scheduling.LISTED)
        self.assertEqual(len(set(seen)), len(seen))

    def test_limit_that_is_not_a_whole_number_is_refused_with_its_reason(self):
        _, thread = self.begin_turn()
        for limit in ('20', 2.5, True, None, [5]):
            with self.subTest(limit=limit):
                result = self.ask(thread, 'list_schedules', {'limit': limit})
                self.assertFalse(result['ok'])
                self.assertIn('limit must be a whole number', result['error'])

    def test_each_refusal_names_its_reason(self):
        task_id, thread = self.begin_turn()
        cases = [
            ('list_schedules', {'offset': -1}, 'offset must be a whole number from 0 to 120.'),
            ('list_schedules', {'offset': 121}, 'offset must be a whole number from 0 to 120.'),
            ('list_schedules', {'unread': True}, 'list_schedules accepts only offset and limit.'),
            ('read_mailbox', {}, 'approvals are owner-only'),
            ('post_mailbox', {'body': 'Sample.'}, 'approvals are owner-only'),
            ('propose_schedule', {'name': 'Sample'}, 'prompt must be nonempty text'),
            ('approve_schedule', {}, 'approvals are owner-only'),
        ]
        for operation, arguments, reason in cases:
            with self.subTest(operation=operation, arguments=arguments):
                result = self.ask(thread, operation, arguments)
                self.assertFalse(result['ok'])
                self.assertIn(reason, result['error'])
        self.assertIn('needs exactly operation, arguments and thread_id', self.service.answer(b'{}\n')['error'])
        self.assertEqual(self.service.answer(b'not json\n')['error'], 'The request is not valid JSON.')
        self.assertEqual(self.service.answer(b'x' * 65537)['error'], 'The request is larger than 64 KiB.')
        server.ha_data.end(task_id)
        self.assertEqual(self.ask(thread, 'list_schedules', {})['error'], 'This exchange has ended.')

    def test_a_character_that_cannot_be_stored_is_refused_with_a_sentence(self):
        # A lone surrogate is valid JSON but cannot be encoded as UTF-8. Its error's first
        # argument is the codec name, which must not reach the caller as the reason.
        _, thread = self.begin_turn()
        result = self.ask(thread, 'propose_schedule', test_scheduling.proposal(prompt='Sample \ud800 text.'))
        self.assertFalse(result['ok'])
        self.assertEqual(result['error'], 'The text holds a character that cannot be stored.')

    def test_a_full_length_prompt_is_accepted_in_every_script(self):
        _, thread = self.begin_turn()
        store = self.service.engine().store
        request = {'method': 'tools/call', 'params': {'name': 'propose_schedule', '_meta': {'threadId': thread}}}
        for what, letter in (('Latin', 'a'), ('Greek', '\u03b1'), ('Russian', '\u0436'), ('emoji', '\U0001f600')):
            for length, accepted in ((16000, True), (16001, False)):
                with self.subTest(what, length=length), \
                        patch.object(scheduling_mcp.socket, 'socket', return_value=ServiceSocket(self.service)):
                    request['params']['arguments'] = test_scheduling.proposal(prompt=letter * length)
                    result = json.loads(scheduling_mcp.respond(request)['content'][0]['text'])
                    self.assertEqual(result['ok'], accepted, result)
                    if accepted:
                        saved = {row['id']: row['prompt'] for row in store.schedules()}
                        self.assertEqual(saved[result['schedule_id']], letter * length)
                    else:
                        self.assertIn('16000 characters', result['error'])

    def test_a_refused_person_reads_about_schedules(self):
        with patch.object(server, 'lookup_ha_users', return_value=[]):
            for method, path in (('GET', '/schedules'), ('POST', '/schedules'), ('POST', '/schedules/sample/pause')):
                with self.subTest(method=method, path=path):
                    answer = self.request_owner(method, path, {})
                    self.assertEqual(answer.status_code, 403)
                    self.assertIn('schedules', answer.json['error'])
                    self.assertNotIn('permission requests', answer.json['error'])

    def test_an_unexpected_error_stays_generic(self):
        _, thread = self.begin_turn()
        for error in (KeyError('synthetic-task'), RuntimeError('internal detail')):
            with self.subTest(error=error), patch.object(self.service, 'dispatch', side_effect=error):
                self.assertEqual(self.ask(thread, 'list_schedules', {})['error'], GENERIC)


class SchedulingToolTests(unittest.TestCase):
    def test_tool_schema_does_not_cap_the_limit(self):
        # A client that enforces the schema would otherwise refuse 50 before the service could clamp it.
        tool = next(t for t in scheduling_mcp.TOOLS if t['name'] == 'list_schedules')
        limit = tool['inputSchema']['properties']['limit']
        self.assertEqual(limit['type'], 'integer')
        self.assertNotIn('maximum', limit)
        self.assertNotIn('minimum', limit)
        self.assertIn('1-20', limit['description'])

    def test_tool_schema_offers_every_offset_the_service_takes(self):
        tool = next(t for t in scheduling_mcp.TOOLS if t['name'] == 'list_schedules')
        offset = tool['inputSchema']['properties']['offset']
        self.assertEqual((offset['minimum'], offset['maximum']), (0, scheduling.LISTED))

    def call(self, name, arguments):
        request = {'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}}
        return json.loads(scheduling_mcp.respond(request)['content'][0]['text'])

    def test_tool_refusals_name_their_reason(self):
        self.assertIn('Unknown scheduling tool', self.call('approve_schedule', {})['error'])
        self.assertIn('Unknown scheduling tool', self.call('read_mailbox', {})['error'])
        self.assertEqual(self.call('list_schedules', {'unread': True})['error'],
                         'list_schedules accepts only these arguments: offset, limit.')
        with patch.object(scheduling_mcp.socket, 'socket', side_effect=OSError('no socket')):
            self.assertEqual(self.call('list_schedules', {})['error'],
                             'The scheduling service is not reachable; the add-on may be restarting.')
        no_params = {'ok': False, 'error': 'A tool call needs params with a name and an arguments object.'}
        self.assertEqual(scheduling_mcp.respond({'method': 'tools/call', 'params': []})['content'][0]['text'],
                         json.dumps(no_params))

    def test_the_tool_refuses_a_character_that_cannot_be_encoded(self):
        answer = self.call('propose_schedule', test_scheduling.proposal(prompt='Sample \ud800 text.'))
        self.assertEqual(answer, {'ok': False, 'error': 'The text holds a character that cannot be stored.'})

    def test_service_reason_reaches_the_model(self):
        refused = {'ok': False, 'error': 'offset must be a whole number from 0 to 120.'}
        with patch.object(scheduling_mcp, 'fetch', return_value=refused):
            request = {'method': 'tools/call', 'params': {'name': 'list_schedules', 'arguments': {}}}
            result = scheduling_mcp.respond(request)
        self.assertTrue(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text']), refused)


if __name__ == '__main__':
    unittest.main()
