"""Synthetic values only, never an account or a model call: the Codex account state, and what the door tells a page
whose Home Assistant cannot be reached."""
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unittest.mock import Mock
from account_access import AccountAccess, CHECK_INTERVAL_SECONDS, PINNED_REFRESH_MESSAGES


class AccountAccessTests(unittest.TestCase):
    def setUp(self):
        self.signature = 'synthetic-auth-generation'
        self.now = 1.0
        self.login = {'status_ok': True, 'has_auth_file': True, 'server_check': 'unchecked'}
        self.read = Mock(return_value={'rateLimits': {'planType': 'free', 'primary': {'usedPercent': 100}},
                                       'email': 'SYNTHETIC_ACCOUNT_VALUE'})
        self.record = Mock(return_value=True)
        self.check = AccountAccess(lambda: self.login, self.read, lambda: self.signature,
                                   self.record, clock=lambda: self.now)

    def test_plan_and_exhausted_usage_never_raise_a_repair_or_prove_access(self):
        self.check.refresh()
        result = self.check.snapshot(self.login)
        self.assertEqual(result['plan_type'], 'free')
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertFalse(result['needs_sign_in'])
        self.assertNotIn('SYNTHETIC_ACCOUNT_VALUE', str(result))

    def test_daily_check_and_new_signin_bypass_the_daily_cache(self):
        self.assertTrue(self.check.refresh())
        self.now += CHECK_INTERVAL_SECONDS - 1
        self.assertFalse(self.check.refresh())
        self.now += 1
        self.assertTrue(self.check.refresh())
        self.signature = 'new-synthetic-generation'
        self.assertTrue(self.check.refresh())
        self.assertEqual(self.read.call_count, 3)

    def test_elapsed_time_does_not_invent_a_signin_expiry(self) -> None:
        """However much time passes, the access state stays unconfirmed and asks for no new sign-in.

        Access-token refresh and the metadata check cadence are not a sign-in lifetime.
        """
        for hours in (0, 6, 24, 72, 8 * 24, 30 * 24):
            with self.subTest(hours=hours):
                self.now = 1.0 + hours * 3600
                self.check.refresh()
                result = self.check.snapshot(self.login)
                self.assertEqual(result['state'], 'unconfirmed')
                self.assertFalse(result['needs_sign_in'])
                self.assertEqual(set(result), {'state', 'needs_sign_in', 'plan_type',
                                               'checked_at', 'message'})
        self.record.assert_not_called()

    def test_busy_check_defers_without_consuming_the_day(self):
        self.check.busy = lambda: True
        self.assertFalse(self.check.refresh())
        self.check.busy = lambda: False
        self.assertTrue(self.check.refresh())

    def test_only_pinned_refresh_failures_record_expired_signin(self):
        for code in ('refresh_token_expired', 'refresh_token_reused', 'refresh_token_invalidated'):
            with self.subTest(code=code):
                self.read.side_effect = RuntimeError(code)
                self.record.reset_mock()
                self.check.refresh(force=True)
                self.record.assert_called_once_with('rejected', self.signature)

    def test_pinned_user_facing_refresh_messages_are_recognized(self):
        for message in PINNED_REFRESH_MESSAGES:
            with self.subTest(message=message):
                self.read.side_effect = RuntimeError('upstream: ' + message)
                self.record.reset_mock()
                self.check.refresh(force=True)
                self.record.assert_called_once_with('rejected', self.signature)

    def test_generic_errors_do_not_invent_an_access_or_signin_refusal(self):
        for error in ('401 Unauthorized', '403 Forbidden', '429 exhausted', 'network timeout'):
            with self.subTest(error=error):
                self.read.side_effect = RuntimeError(error)
                self.record.reset_mock()
                self.check.refresh(force=True)
                self.record.assert_not_called()
                self.assertEqual(self.check.snapshot(self.login)['state'], 'unconfirmed')

    def test_metadata_from_a_previous_signin_is_discarded(self):
        def changed():
            self.signature = 'new-synthetic-generation'
            return {'rateLimits': {'planType': 'pro'}}
        self.read.side_effect = changed
        self.check.refresh()
        self.assertIsNone(self.check.snapshot(self.login)['plan_type'])

    def test_unknown_plan_text_and_unknown_schema_remain_unavailable(self):
        for result in ({'rateLimits': {'planType': 'SYNTHETIC_ACCOUNT_VALUE'}}, {'account': {'planType': 'pro'}}, {}):
            with self.subTest(result=result):
                self.read.return_value = result
                self.check.refresh(force=True)
                self.assertIsNone(self.check.snapshot(self.login)['plan_type'])

    def test_signedout_expired_unavailable_and_good_signin_are_distinct(self):
        for login, required in (({'status_ok': False, 'has_auth_file': False}, True),
                                ({'status_ok': False, 'has_auth_file': True, 'server_check': 'rejected'}, True),
                                ({'status_ok': False, 'has_auth_file': True}, None),
                                ({'status_ok': True, 'has_auth_file': True}, False)):
            with self.subTest(login=login):
                self.assertIs(self.check.snapshot(login)['needs_sign_in'], required)

    def test_successful_turn_confirms_only_the_matching_signin(self):
        self.check.successful_turn('old-synthetic-generation')
        self.record.assert_not_called()
        self.check.successful_turn(self.signature)
        self.assertEqual(self.check.snapshot(self.login)['state'], 'confirmed_by_turn')
        self.signature = 'new-synthetic-generation'
        self.assertEqual(self.check.snapshot(self.login)['state'], 'unconfirmed')

    def test_only_a_needed_sign_in_carries_a_message(self):
        """The page shows no line about confirmed or unconfirmed access; it names only a sign-in to do."""
        self.assertEqual(self.check.snapshot(self.login)['message'], '')
        self.check.successful_turn(self.signature)
        self.assertEqual(self.check.snapshot(self.login)['state'], 'confirmed_by_turn')
        self.assertEqual(self.check.snapshot(self.login)['message'], '')
        for login in ({'status_ok': False, 'has_auth_file': False},
                      {'status_ok': False, 'has_auth_file': True, 'server_check': 'rejected'}):
            with self.subTest(login=login):
                self.assertIn('Sign in', self.check.snapshot(login)['message'])


class AccountAccessWorkerTests(unittest.TestCase):
    def test_existing_usage_read_updates_safe_plan_metadata(self):
        from test_server import server
        from unittest.mock import patch
        metadata = {'rateLimits': {'planType': 'go', 'primary': {'windowDurationMins': 10080, 'usedPercent': 25}}}
        with (patch.object(server, 'active_task_id', return_value=None),
              patch.object(server, 'codex_binary_path', return_value='synthetic-codex'),
              patch.object(server, 'codex_login_status', return_value={'status_ok': True}),
              patch.object(server, 'read_codex_rate_limits', return_value=metadata),
              patch.object(server, 'record_sign_in_check'),
              patch.object(server.account_access, 'observe_metadata') as observed):
            result = server.fetch_codex_usage()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(observed.call_args.args[0], metadata)

    def test_successful_task_clears_only_its_own_recorded_signin(self):
        from test_server import server
        from unittest.mock import patch
        with (patch.dict(server.state.task_sign_in_signatures, {'synthetic-task': 'synthetic-generation'}),
              patch.object(server.account_access, 'successful_turn') as accepted):
            server.record_successful_sign_in('synthetic-task')
            accepted.assert_called_once_with('synthetic-generation')
            self.assertNotIn('synthetic-task', server.state.task_sign_in_signatures)


    def test_daily_expiry_repair_signal_clears_after_a_matching_successful_turn(self):
        from test_server import server
        from unittest.mock import patch
        login = {'has_auth_file': True, 'status_ok': True, 'message': 'Synthetic local login'}
        signature = (1, 2)
        reader = Mock(side_effect=RuntimeError(PINNED_REFRESH_MESSAGES[0]))
        with (patch.object(server, '_auth_signature', return_value=signature),
              patch.object(server, 'codex_local_login_status', side_effect=lambda: dict(login)),
              patch.dict(server.state.sign_in_check, {'result': '', 'auth_signature': None, 'checked_at': ''})):
            check = AccountAccess(lambda: dict(login), reader, server._auth_signature, server.record_sign_in_check)
            check.refresh()
            self.assertTrue(check.snapshot(server.codex_login_status())['needs_sign_in'])
            reader.side_effect = None
            reader.return_value = {'rateLimits': {'planType': 'free'}}
            check.refresh(force=True)
            self.assertTrue(check.snapshot(server.codex_login_status())['needs_sign_in'])
            check.successful_turn(signature)
            self.assertFalse(check.snapshot(server.codex_login_status())['needs_sign_in'])
            self.assertEqual(check.snapshot(server.codex_login_status())['state'], 'confirmed_by_turn')


def status_from_usage_failure(error):
    """Exercise the real status-triggered usage refresh with synthetic local sign-in."""
    from contextlib import ExitStack
    from unittest.mock import patch
    from test_server import server
    signature = (100, 200)
    with ExitStack() as stack:
        for name, value in (
            ('_auth_signature', lambda: signature),
            ('codex_local_login_status', lambda: {'status_ok': True, 'has_auth_file': True}),
            ('active_task_id', lambda: None), ('codex_binary_path', lambda: 'synthetic-codex'),
            ('api_token', lambda: 'synthetic-worker-auth'), ('read_options', lambda: {}),
            ('integration_status', lambda: {}), ('remote_control_summary', lambda: {}),
            ('auth_status_payload', lambda: {})):
            stack.enter_context(patch.object(server, name, value))
        stack.enter_context(patch.object(server.state, 'tasks', {}))
        stack.enter_context(patch.object(server.state, 'message_queue', []))
        stack.enter_context(patch.dict(server.state.sign_in_check,
                                      {'result': '', 'auth_signature': None, 'checked_at': ''}, clear=True))
        stack.enter_context(patch.dict(server.state.usage_state, {'_refreshing': False}, clear=True))
        check = AccountAccess(server.codex_login_status, lambda: {}, server._auth_signature,
                              server.record_sign_in_check)
        stack.enter_context(patch.object(server, 'account_access', check))
        stack.enter_context(patch.object(server, 'read_codex_rate_limits', side_effect=RuntimeError(error)))
        stack.enter_context(patch.object(server, 'refresh_usage_status_async',
                                        side_effect=lambda force=False: server._refresh_usage_worker(force=True)))
        response = server.app.test_client().get('/status', headers={'Authorization': 'Bearer synthetic-worker-auth'})
        assert response.status_code == 200
        return response.get_json()


class StatusUsageErrorTests(unittest.TestCase):
    def test_status_refresh_generic_http_errors_do_not_report_expired_signin(self):
        for error in ('401 Unauthorized', '403 Forbidden', '429 exhausted', 'network timeout'):
            with self.subTest(error=error):
                status = status_from_usage_failure(error)
                self.assertNotEqual(status['codex_login']['server_check'], 'rejected')
                self.assertEqual(status['account_access']['state'], 'unconfirmed')
                self.assertFalse(status['account_access']['needs_sign_in'])

    def test_status_refresh_preserves_explicit_codex_signin_rejections(self):
        for error in ('token_revoked', 'refresh_token_expired', 'refresh_token_reused',
                      'refresh_token_invalidated', *PINNED_REFRESH_MESSAGES):
            with self.subTest(error=error):
                status = status_from_usage_failure(error)
                self.assertEqual(status['codex_login']['server_check'], 'rejected')
                self.assertTrue(status['account_access']['needs_sign_in'])

    def test_complete_status_omits_account_and_token_from_usage_errors(self):
        import json
        for category in ('401 Unauthorized', 'network error', 'token_revoked'):
            with self.subTest(category=category):
                private_error = category + ' SYNTHETIC_PRIVATE_ACCOUNT SYNTHETIC_PRIVATE_TOKEN'
                status = status_from_usage_failure(private_error)
                encoded = json.dumps(status)
                for marker in ('SYNTHETIC_PRIVATE_ACCOUNT', 'SYNTHETIC_PRIVATE_TOKEN'):
                    self.assertNotIn(marker, encoded)
                self.assertIn(status['codex_usage']['rate_limits_error_category'],
                              ('unavailable', 'sign_in_rejected'))

    def test_cached_usage_errors_are_bounded_before_the_next_refresh(self):
        import json
        from unittest.mock import patch
        from test_server import server
        private = 'SYNTHETIC_PRIVATE_ACCOUNT SYNTHETIC_PRIVATE_TOKEN'
        with patch.dict(server.state.usage_state, {'error': private, 'rate_limits_error': private,
                                            'rate_limits_error_category': private, 'raw_excerpt': private}, clear=True):
            payload = server.usage_status_payload()
        self.assertNotIn('SYNTHETIC_PRIVATE', json.dumps(payload))
        self.assertEqual(payload['rate_limits_error_category'], 'unavailable')


class RunTaskSignInRecoveryTests(unittest.TestCase):
    def exercise_turn(self, final_status, protocol_failure='completed'):
        import test_approvals_approval_api as approval_api
        from test_server import server
        from unittest.mock import patch
        import json
        fixture = approval_api.ApprovalRunTests('test_failed_turn_still_reviews_edits_and_recovery')
        fixture.setUp()
        try:
            server.paths.codex_home.mkdir(parents=True)
            (server.paths.codex_home / 'auth.json').write_text('{}')
            fixture.stack.enter_context(patch.dict(server.state.sign_in_check,
                {'result': '', 'auth_signature': None, 'checked_at': ''}, clear=True))
            fixture.stack.enter_context(patch.object(server.state, 'task_sign_in_signatures', {}))
            # The fake process answers one exchange on its own connection: the option-off start path.
            fixture.options['warm_start'] = False
            fixture.stack.enter_context(patch.object(server, 'codex_local_login_status',
                side_effect=lambda: {'status_ok': True, 'has_auth_file': True}))
            check = AccountAccess(server.codex_login_status, lambda: {}, server._auth_signature,
                                  server.record_sign_in_check)
            fixture.stack.enter_context(patch.object(server, 'account_access', check))
            fixture.stack.enter_context(patch.object(server, 'refresh_models'))
            server.record_sign_in_check('rejected')
            self.assertTrue(check.snapshot(server.codex_login_status())['needs_sign_in'])
            final = {'status': final_status, 'summary': 'Synthetic result', 'details': '',
                     'question': 'Continue?' if final_status == 'needs_input' else '',
                     'choices': ['Continue'] if final_status == 'needs_input' else []}
            process = fixture.process(failure=protocol_failure)
            original_output = process.stdout
            class Responses:
                pending = None
                def readline(self):
                    if self.pending is not None:
                        line, self.pending = self.pending, None
                        return line
                    line = original_output.readline()
                    value = json.loads(line) if line.strip() else {}
                    if value.get('method') == 'turn/completed':
                        self.pending = line
                        return json.dumps({'method': 'item/completed', 'params': {
                            'threadId': value['params']['threadId'], 'turnId': 'native-turn',
                            'item': {'id': 'synthetic-answer', 'type': 'agentMessage', 'phase': 'final_answer',
                                     'text': json.dumps(final)}}}) + '\n'
                    return line
            process.stdout = Responses()
            fixture.stack.enter_context(patch.object(server.subprocess, 'Popen', return_value=process))
            server.run_task('task', 'Inspect the sample configuration.')
            return dict(server.state.tasks['task']), check.snapshot(server.codex_login_status())
        finally:
            fixture.doCleanups()

    def test_run_task_completed_exit_zero_clears_a_remembered_rejection(self):
        task, access = self.exercise_turn('completed')
        self.assertEqual((task['status'], task['returncode']), ('completed', 0))
        self.assertFalse(access['needs_sign_in'])
        self.assertEqual(access['state'], 'confirmed_by_turn')

    def test_run_task_failed_waiting_and_nonzero_turns_do_not_clear_rejection(self):
        for status, protocol, expected in (('failed', 'completed', 'failed'),
                                            ('needs_input', 'completed', 'waiting_for_input'),
                                            ('completed', 'failed', 'failed')):
            with self.subTest(status=status, protocol=protocol):
                task, access = self.exercise_turn(status, protocol)
                self.assertEqual(task['status'], expected)
                self.assertTrue(access['needs_sign_in'])


class UnreachableHomeAssistantTests(unittest.TestCase):
    """A Home Assistant that cannot be reached is not blamed on how the page was opened.

    Every click on a permission card and every /schedules request names the person through server.ingress_admin, and
    each of those routes answers 403 with the sentence it returns. With a cold administrator cache and Home Assistant
    away, the look-up gets no answer, and the person is still refused: nobody is let in on an identity the worker
    could not check.

    tests/test_plain_failures.py already spells the sentence out per failure. What this adds beside it is the rest of
    the promise: that sentence carries no advice about how the page was opened, the failed look-up leaves nothing in
    the administrator cache, and the same click once Home Assistant answers again goes through. Every value here is
    invented.
    """

    ADMIN_ID = 'a' * 32
    CREDENTIAL = 'x' * 40
    ADMIN = {'id': ADMIN_ID, 'name': 'Rivet', 'is_active': True, 'group_ids': ['system-admin']}
    INGRESS = {'X-Ingress-Path': '/api/hassio_ingress/synthetic', 'X-Remote-User-Id': ADMIN_ID}
    # None of these words belongs in that sentence: the person did open the page through Home Assistant, and
    # reopening it cannot bring a Home Assistant that is away back.
    BLAMES_THE_PAGE = r'(?i)reopen|open codex through|could not verify'

    def probe_client(self):
        """A bare app with one route that answers as a route of the worker does."""
        from flask import Flask, jsonify
        from test_server import server

        app = Flask(__name__)

        @app.get('/probe')
        def probe():
            admin, refusal = server.ingress_admin('answer permission requests')
            if admin is None:
                return jsonify({'ok': False, 'error': refusal}), 403
            return jsonify({'ok': True, 'admin': admin})

        return app.test_client()

    def test_a_home_assistant_that_cannot_be_reached_is_not_blamed_on_the_page(self):
        """One cold-cache click per way Home Assistant can be away, then the same click once it answers."""
        from unittest.mock import patch
        from test_server import server
        import ha_client
        from request_access import HOME_ASSISTANT_UNANSWERING

        # One row for each way the look-up can get no answer at all. A session that answers with a fault is a
        # different case, and tests/test_plain_failures.py spells out both sides of it.
        cases = (
            ('Home Assistant is restarting', ConnectionRefusedError('connection refused')),
            ('the proxy answers 502', Exception('HTTP 502 from the proxy')),
            ('the read runs out of time', TimeoutError('the read timed out')),
            ('the session reaches its deadline', ha_client.WsError('timeout')),
            ('the session breaks while it reads', ConnectionResetError('the session broke')),
        )
        proxy = {'REMOTE_ADDR': server.INGRESS_PROXY_IP}
        client = self.probe_client()
        for label, failure in cases:
            with self.subTest(click=label), \
                    patch.object(server, 'ha_token', return_value=self.CREDENTIAL), \
                    patch.object(server.state, 'admin_cache', {}), \
                    patch.object(ha_client, 'ws', side_effect=failure):
                answer = client.get('/probe', headers=self.INGRESS, environ_overrides=proxy)
                error = answer.get_json()['error']
                self.assertEqual(answer.status_code, 403, f'{label}: the request is still refused')
                self.assertEqual(error, HOME_ASSISTANT_UNANSWERING, label)
                self.assertNotRegex(HOME_ASSISTANT_UNANSWERING, self.BLAMES_THE_PAGE, label)
                self.assertNotIn(self.ADMIN_ID, server.state.admin_cache,
                                 f'{label}: an identity that was never checked is not kept')
            # The look-up reads the first result of the session, so the answer is a list holding the user list.
            with self.subTest(click=label + ', then Home Assistant answers'), \
                    patch.object(server, 'ha_token', return_value=self.CREDENTIAL), \
                    patch.object(server.state, 'admin_cache', {}), \
                    patch.object(ha_client, 'ws', return_value=[[self.ADMIN]]):
                healed = client.get('/probe', headers=self.INGRESS, environ_overrides=proxy)
                self.assertEqual(healed.status_code, 200, label)
                self.assertEqual(healed.get_json()['admin'], {'user_id': self.ADMIN_ID, 'name': 'Rivet'}, label)
