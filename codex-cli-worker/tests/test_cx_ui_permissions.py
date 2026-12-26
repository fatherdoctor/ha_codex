"""A read-only turn never saves externally changed dashboard files through the worker.
The texts of the Permissions window are checked here too.
"""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import test_verification as fixtures
from test_server import server

WEB = Path(__file__).resolve().parents[1] / "web"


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
        # Another actor changed the file while this chat's turn runs.
        path.write_text(json.dumps({'data': {'config': {'views': [{'title': 'External change'}]}}}))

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
             patch.object(self.engine, 'dashboard_readback', side_effect=[{'status': 'failed'}, {'status': 'passed'}]):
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
             patch.object(self.engine, 'dashboard_readback', return_value={'status': 'failed'}):
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.engine.save_pending_dashboard('chat', '/lovelace/0')
        save.assert_not_called()


class ModeWordsTests(unittest.TestCase):
    """The Permissions window: the text of each mode button, as the page shows it."""

    def test_each_mode_names_what_it_does(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        # The whole text of each button, so a mode that stops naming a folder is red, and so is a mode with no
        # text at all. Ask for approval names the three folders a command may write in without a request, the
        # writable roots of the default sandbox in server.py (SHARE_ROOT, MEDIA_ROOT, ADDON_CONFIG_ROOT).
        cases = (
            ("default", "Edits Home Assistant's files, /share, /media and /addon_config, the app's own folder. "
                        "Asks before anything else."),
            ("auto-review", "Codex's own reviewer decides. It does not ask you."),
            ("read-only", "Looks at everything. Asks before every change."),
            ("full-access", "Off. An administrator can turn it on in Settings."),
        )
        for mode, text in cases:
            with self.subTest(mode=mode):
                button = html.split(f'data-mode="{mode}"', 1)[1].split("</button>", 1)[0]
                # The full-access span carries an id of its own, so the text is taken after the first ">".
                shown = button.split("<span", 1)[1].split(">", 1)[1].split("</span>", 1)[0]
                self.assertEqual(shown, text)
