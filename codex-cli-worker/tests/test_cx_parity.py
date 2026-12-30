"""Parity: no category settings or bundled house practice, the owner's file, and the words of a permission card."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server


class ParityTests(unittest.TestCase):
    def test_category_settings_removed(self):
        import yaml
        config = yaml.safe_load((ROOT / 'config.yaml').read_text())
        for options in (config['options'], config['schema'], server.state.default_options):
            self.assertNotIn('refuse_categories', options)
        self.assertNotIn('refuse_categories', (ROOT / 'translations/en.yaml').read_text())

    def test_no_house_practice_is_bundled(self):
        self.assertFalse((ROOT / 'policy/house-rules.md').exists())
        self.assertIn('/addon_config/AGENTS.md', (ROOT / 'server.py').read_text())


class DeviceCommandSpeedTests(unittest.TestCase):
    """A plain device command reads the owner's file again only when it changed."""

    def test_rules_no_longer_ask_for_the_owner_file_in_each_message(self):
        rules = server.PAGE_INSTRUCTIONS
        self.assertNotIn('check for it in each message', rules)
        self.assertIn('Owner workspace instructions: if /addon_config/AGENTS.md exists, follow it.', rules)
        self.assertIn('read the file again only when its owner_instructions text says to', rules)

    def test_exchange_info_names_the_owner_file_revision_or_that_it_is_gone(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'AGENTS.md'
            with patch.object(server.paths, 'agents_path', target):
                self.assertIn(f'There is no {target} now', server.exchange_info('chat', None)['owner_instructions'])
                target.write_text('Synthetic owner rules')
                os.utime(target, (1_800_000_000, 1_800_000_000))
                first = server.exchange_info('chat', None)['owner_instructions']
                self.assertIn(f'exists, revision {server.owner_instructions_revision()}.', first)
                self.assertEqual(first, server.exchange_info('chat', None)['owner_instructions'])
                # A new time alone is not a new revision; new text in the same second is.
                os.utime(target, (1_800_000_060, 1_800_000_060))
                self.assertEqual(first, server.exchange_info('chat', None)['owner_instructions'])
                target.write_text('Synthetic owner RULES')
                os.utime(target, (1_800_000_060, 1_800_000_060))
                self.assertNotEqual(first, server.exchange_info('chat', None)['owner_instructions'])


class ApprovalParityTests(unittest.TestCase):
    def test_preserved_action_confirmation_describes_target_and_effect(self):
        import approvals
        record = {'kind': 'command', 'command': 'curl /api/services/light/turn_on -d light.sample',
                  'cwd': '/homeassistant', 'can_allow': True, 'changes': []}
        text = approvals.confirmation(record)
        self.assertEqual(text['what'], 'Run the Home Assistant action light.turn_on.')
        self.assertEqual(text['where'], 'light.sample.')
        self.assertEqual(text['effect'], 'This turns on light.sample.')
        record['command'] = 'curl -X POST /api/services/automation/reload'
        self.assertEqual(approvals.confirmation(record)['what'], 'Reload the automations.')

    def test_action_words_are_only_for_one_plain_call(self):
        import approvals
        address = 'http://supervisor/core/api/services/light/turn_on'
        call = f'curl -s -X POST {address}'
        data = """-d '{"entity_id": "light.sample"}'"""
        header = '-H "Authorization: Bearer ' + '$NAME"'
        plain = {
            'data': f'{call} {data}',
            'a header with a variable': f'{call} {header} {data}',
            'a shell around the call': "/bin/bash -lc 'curl -X POST " + address + " -d light.sample'",
            'marks inside quotes': f"""{call} -d '{{"entity_id": "light.sample", "effect": "a; b & c"}}'""",
        }
        more = {
            'a second command': f'{call} {data}; touch /other/one',
            'a second command without a space': f'{call} {data}&&touch /other/one',
            'a command before it': f'touch /other/one && {call} {data}',
            'a pipe': f'{call} {data} | sh',
            'the background': f'{call} {data} & touch /other/one',
            'a line end': f'{call} {data}\ntouch /other/one',
            'a final line end': f'{call} {data}\n',
            'an address alone': address,
            'a read request': f'curl {address}',
            'missing data': f'curl {address} -d',
            'a substitution': f'{call} -d "$(cat /other/one)"',
            'a substitution in backticks': f'{call} -d "`cat /other/one`"',
            'a variable in the data': f'{call} -d "$NAME"',
            'a file written': f'{call} {data} > /other/one',
            'an output option': f'{call} {data} -o /other/one',
            'data from a file': f'{call} -d @/other/one',
            'a second address': f'{call} {data} http://supervisor/core/api/services/lock/unlock',
            'another host': f'curl -X POST https://example.test/api/services/light/turn_on {data}',
            'the address as a text': f'echo {address}',
            'a second command in a shell': f'/bin/bash -lc "{call} -d light.sample; touch /other/one"',
            'a quote without an end': f"{call} -d '" + '"$a' * 200,
        }
        for commands, named in ((plain, True), (more, False)):
            for name, command in commands.items():
                for status in ('pending', 'needs_yes'):
                    with self.subTest(command=name, status=status):
                        text = approvals.confirmation({
                            'kind': 'command', 'command': command, 'cwd': '/homeassistant', 'can_allow': True,
                            'changes': [], 'status': status})
                        self.assertEqual('light.turn_on.' in text['what'], named)
                        self.assertEqual(text['where'], 'light.sample.' if named else 'In /homeassistant.')

    def test_a_command_with_a_hidden_part_gets_the_general_words(self):
        import approvals
        for status in ('pending', 'needs_yes'):
            with self.subTest(status=status):
                text = approvals.confirmation({
                    'kind': 'command', 'cwd': '/homeassistant', 'can_allow': False, 'changes': [], 'status': status,
                    'note': 'A part is hidden.',
                    'command': 'curl -X POST http://supervisor/core/api/services/light/turn_on -d "[redacted] one"'})
                self.assertNotIn('light.turn_on.', text['what'])
                self.assertEqual(text['where'], 'In /homeassistant.')

    def test_action_words_name_every_target_of_the_call(self):
        import approvals
        text = approvals.confirmation({
            'kind': 'command', 'cwd': '/homeassistant', 'can_allow': True, 'changes': [],
            'command': 'curl -X POST http://supervisor/core/api/services/light/turn_on '
                       """-d '{"entity_id": "light.sample", "area_id": "porch"}'"""})
        self.assertEqual(text['where'], 'light.sample, every light in area porch.')

    def test_preserved_file_confirmation_explains_when_changes_apply(self):
        import approvals
        record = {'kind': 'file_change', 'can_allow': True, 'changes': [
            {'path': 'automations.yaml', 'kind': 'update'}, {'path': 'scenes.yaml', 'kind': 'add'}]}
        text = approvals.confirmation(record)
        self.assertEqual(text['what'], 'Create and change 2 files.')
        self.assertIn('automations change once automations are reloaded', text['effect'])
        self.assertIn('scenes change once scenes are reloaded', text['effect'])

    def test_protected_request_confirmation_does_not_offer_a_change(self):
        import approvals
        record = {'kind': 'command', 'command': 'edit protected policy', 'cwd': '/homeassistant',
                  'can_allow': False, 'changes': [], 'note': 'Protected policy cannot be changed.'}
        self.assertTrue(approvals.confirmation(record)['effect'].startswith('This request cannot be allowed here.'))

    def test_device_command_has_plain_words_and_requires_its_own_decision(self):
        import test_approvals as fixtures
        fixture = fixtures.ApprovalTests('runTest')
        fixture.setUp()
        try:
            approval_id = fixture.request(command='ha services call lock unlock', cwd='/homeassistant')
            record = fixture.records[-1]
            self.assertTrue(record['can_allow'])
            self.assertEqual(record['status'], 'pending')
            self.assertEqual(set(record['confirmation']), {'what', 'where', 'effect'})
            self.assertTrue(all(record['confirmation'].values()))
            self.assertNotEqual(fixture.writer.messages()[-1].get('result'), {'decision': 'accept'})
            fixture.session.decide(approval_id, 'allow')
            self.assertEqual(fixture.writer.messages()[-1]['result'], {'decision': 'accept'})
        finally:
            fixture.doCleanups()


if __name__ == '__main__':
    unittest.main()
