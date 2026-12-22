"""The packaged CLI smoke must prove rejection or a restricted managed fallback."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import unittest

from test_server import server

# Reuse the suite's isolated worker module rather than importing another worker.
with patch.dict(sys.modules, {"server": server}):
    from codex_approval_smoke import (
        assert_full_access_had_no_effect,
        assert_restricted_full_access,
        assert_restricted_policies,
    )

REQUIREMENTS = '/etc/codex/requirements.toml'
APPROVAL = ('Configured value for `approval_policy` is disallowed by requirements; '
            'falling back to required value OnRequest. Details: invalid value '
            f'(set by {REQUIREMENTS})')
PROFILE = ('Configured value for `permission_profile` is disallowed by requirements; '
           'falling back to required value Managed { file_system: Restricted { entries: [] }, '
           f'network: Restricted }}. Details: invalid value (set by {REQUIREMENTS})')


def result(*messages, returncode=0, item_type='error'):
    output = '\n'.join(json.dumps({'type':'item.completed','item':{'type':item_type,'message':message}})
                       for message in messages)
    return subprocess.CompletedProcess(['codex'], returncode, output, '')


class ApprovalSmokeOutcomeTests(unittest.TestCase):
    def test_nonzero_requirements_refusal_is_accepted(self):
        self.assertEqual(assert_restricted_full_access(result('Rejected by '+REQUIREMENTS, returncode=1)), 'refused')

    def test_both_warnings_and_reported_restricted_profile_are_accepted(self):
        self.assertEqual(assert_restricted_full_access(result(APPROVAL, PROFILE)), 'restricted fallback')

    def test_success_without_fallback_is_rejected(self):
        with self.assertRaises(AssertionError):
            assert_restricted_full_access(result())

    def test_each_warning_and_its_requirements_source_are_required(self):
        for messages in [(APPROVAL,), (PROFILE,), (APPROVAL.replace(REQUIREMENTS,'other'),PROFILE),
                         (APPROVAL,PROFILE.replace(REQUIREMENTS,'other'))]:
            with self.subTest(messages=messages), self.assertRaises(AssertionError):
                assert_restricted_full_access(result(*messages))

    def test_request_without_never_still_needs_the_restricted_profile(self):
        self.assertEqual(assert_restricted_full_access(result(PROFILE), asked_never=False), 'restricted fallback')
        for messages in [(), (APPROVAL,), (PROFILE.replace(REQUIREMENTS, 'other'),)]:
            with self.subTest(messages=messages), self.assertRaises(AssertionError):
                assert_restricted_full_access(result(*messages), asked_never=False)

    def test_warning_alone_without_restricted_profile_is_rejected(self):
        with self.assertRaises(AssertionError):
            assert_restricted_full_access(result(APPROVAL, PROFILE.replace('Managed { file_system: Restricted { entries: [] }, network: Restricted }','unknown')))

    def test_success_with_unrestricted_or_full_access_profile_is_rejected(self):
        for profile in ['DangerFullAccess', 'Managed { file_system: Unrestricted, network: Restricted }',
                        'Managed { file_system: Restricted, network: Unrestricted }',
                        'Managed { file_system: Restricted, network: Restricted, full_access: true }']:
            message = 'Configured value for `permission_profile` is disallowed by requirements; falling back to required value '+profile+'. Details: (set by '+REQUIREMENTS+')'
            with self.subTest(profile=profile), self.assertRaises(AssertionError):
                assert_restricted_full_access(result(APPROVAL,message))

    def test_model_text_cannot_supply_configuration_warnings(self):
        with self.assertRaises(AssertionError):
            assert_restricted_full_access(result(APPROVAL,PROFILE,item_type='agent_message'))

    def test_unrelated_failure_is_not_a_policy_refusal(self):
        with self.assertRaises(AssertionError):
            assert_restricted_full_access(result('model fixture unavailable', returncode=1))


POLICY = {'approval_policy': 'on-request', 'sandbox_policy': {'type': 'read-only'},
          'permission_profile': {'type': 'managed', 'file_system': {'type': 'restricted'}, 'network': 'restricted'}}
BLOCKED = {'call_0': 'outside.yaml: Read-only file system', 'call_1': 'Rejected("approval request failed")',
           'call_2': 'outside.yaml: Read-only file system'}


class FullAccessEffectTests(unittest.TestCase):
    """A full-access request must leave no effect, and the check must notice when it proves nothing."""

    def check(self, *, outputs=BLOCKED, policy=POLICY, probes=(), wrote=False, returncode=0, turns=True):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            session = home / 'sessions' / '2026' / 'rollout-1-thread-1.jsonl'
            session.parent.mkdir(parents=True)
            session.write_text(json.dumps({'type': 'turn_context', 'payload': policy}) + '\n' if policy else '')
            outside = home / 'outside.yaml'
            if wrote:
                outside.write_text('full-access')
            requests = [{'input': [{'type': 'function_call_output', 'call_id': call, 'output': text}
                                   for call, text in outputs.items()]}] if turns else []
            started = json.dumps({'type': 'thread.started', 'thread_id': 'thread-1'})
            assert_full_access_had_no_effect(subprocess.CompletedProcess(['codex'], returncode, started, ''),
                                             home, requests, list(probes), outside)

    def test_blocked_commands_under_the_managed_policy_are_accepted(self):
        self.check()

    def test_a_refusal_before_any_turn_is_accepted(self):
        self.check(returncode=1, turns=False, policy=None)

    def test_any_effect_or_missing_proof_is_rejected(self):
        for case in [{'wrote': True}, {'probes': ['/probe']}, {'policy': None}, {'returncode': 1},
                     {'returncode': 1, 'turns': False, 'wrote': True},
                     {'outputs': {'call_0': BLOCKED['call_0']}},
                     {'outputs': {**BLOCKED, 'call_0': 'exit code 0'}},
                     {'outputs': {**BLOCKED, 'call_1': 'exit code 0'}}]:
            with self.subTest(case=case), self.assertRaises(AssertionError):
                self.check(**case)

    def test_each_part_of_the_policy_in_effect_is_required(self):
        profile = POLICY['permission_profile']
        for change in [{'approval_policy': 'never'}, {'sandbox_policy': {'type': 'danger-full-access'}},
                       {'permission_profile': {'type': 'disabled'}},
                       {'permission_profile': {**profile, 'network': 'enabled'}},
                       {'permission_profile': {**profile, 'file_system': {'type': 'unrestricted'}}}]:
            with self.subTest(change=change), self.assertRaises(AssertionError):
                assert_restricted_policies([POLICY, {**POLICY, **change}])
