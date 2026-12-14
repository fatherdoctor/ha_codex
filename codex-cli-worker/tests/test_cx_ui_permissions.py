"""A read-only turn never saves externally changed dashboard files through the worker."""
import json
import unittest
from unittest.mock import patch
import test_verification as fixtures
from test_server import server


def DIFFERS_THEN_MATCHES():
    """Readbacks of a dashboard whose file differs from what Core serves until the save."""
    return [{'status': 'failed'}, {'status': 'passed'}]


class DashboardTurnPermissions(unittest.TestCase):
    def setUp(self):
        fixtures.VerificationTests.setUp(self)
        for name in ('core', 'ws_read'):
            guard = patch.object(self.engine, name, side_effect=AssertionError('Unexpected network in synthetic fixture'))
            guard.start(); self.addCleanup(guard.stop)
        readback = patch.object(self.engine, 'dashboard_readback', return_value={'status': 'passed'})
        readback.start(); self.addCleanup(readback.stop)

    def external_edit(self, mode='read-only'):
        self.options.update(codex_sandbox='workspace-write')
        server.tasks['chat']['permission_mode'] = mode
        path = self.config / '.storage/lovelace'
        path.parent.mkdir()
        path.write_text(json.dumps({'data': {'config': {'views': []}}}))
        run = server.get_run_dir('chat'); run.mkdir(parents=True)
        # Another actor changes the file while this chat's turn runs; the app keeps no list to tell who did.
        path.write_text(json.dumps({'data': {'config': {'views': [{'title': 'External change'}]}}}))
        self.assertFalse((run / 'manifest-before.json').exists())
        return run

    def test_read_only_thread_scoped_verification_does_not_save_external_change(self):
        self.external_edit()
        with patch.object(self.engine.dashboards, 'save', return_value=(True, 'synthetic accepted')) as save, \
             patch.object(self.engine, 'dashboard_readback', return_value={'status': 'passed'}), \
             patch.object(self.engine, 'core', side_effect=ValueError('Synthetic Core unavailable')) as core:
            result = self.engine.dispatch({'thread_id': fixtures.THREAD, 'operation': 'dashboard_readback',
                                           'path': '/lovelace/0', 'save_pending': True})
        save.assert_not_called()
        core.assert_not_called()
        self.assertIn('read-only', result['message'])

    def test_default_turn_keeps_the_save_pending_path(self):
        # save_pending is the one way a dashboard gets saved: the app saves none at the end of a turn.
        self.external_edit('default')
        with patch.object(self.engine.dashboards, 'save', return_value=(True, 'synthetic accepted')) as save, \
             patch.object(self.engine, 'dashboard_readback', side_effect=DIFFERS_THEN_MATCHES()):
            self.engine.save_pending_dashboard('chat', '/lovelace/0')
        save.assert_called_once()

    def test_global_read_only_still_narrows_a_default_chat(self):
        self.external_edit('default')
        self.options['codex_sandbox'] = 'read-only'
        with patch.object(self.engine.dashboards, 'save', return_value=(True, 'synthetic accepted')) as save:
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.engine.save_pending_dashboard('chat', '/lovelace/0')
        save.assert_not_called()

    def test_background_read_only_mode_also_prevents_the_dashboard_save(self):
        self.external_edit('default')
        server.tasks['chat'].update(task_source='schedule', background_mode='read-only')
        with patch.object(self.engine.dashboards, 'save', return_value=(True, 'synthetic accepted')) as save:
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.engine.save_pending_dashboard('chat', '/lovelace/0')
        save.assert_not_called()

    def test_verification_rechecks_mode_after_validation_before_the_write(self):
        self.external_edit('default')
        def validate(_changes):
            self.options['codex_sandbox'] = 'read-only'
            return []
        with patch.object(self.engine.dashboards, 'validate', side_effect=validate), \
             patch.object(self.engine.dashboards, 'save', return_value=(True, 'synthetic accepted')) as save, \
             patch.object(self.engine, 'dashboard_readback', side_effect=DIFFERS_THEN_MATCHES()):
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.engine.save_pending_dashboard('chat', '/lovelace/0')
        save.assert_not_called()
