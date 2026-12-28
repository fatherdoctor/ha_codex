"""Core discovery, the paths a state read may take, and the lines about the address that the page no longer shows."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core_address  # noqa: E402
import relay_reads  # noqa: E402
from test_server import server  # noqa: E402

WEB = Path(__file__).resolve().parents[1] / "web"


def info(port=8123, ssl=False):
    return {'result': 'ok', 'data': {'port': port, 'ssl': ssl}}


def join_core_reads():
    """Wait for each read thread that a deadline left running, and fail if one is still running after 2 s."""
    for thread in [t for t in threading.enumerate() if t.name == 'core-read']:
        thread.join(2)
        if thread.is_alive():
            raise AssertionError('a core-read thread is still running after its test')


class AddressTests(unittest.TestCase):
    def test_discovery_default_alternate_custom_port_and_ssl(self):
        address = core_address.CoreAddress()
        for port, ssl in ((8123, False), (80, False), (43210, False), (443, True), (9443, True)):
            fetch = Mock(return_value=info(port, ssl))
            result = address.refresh({}, 'synthetic-supervisor', fetch)
            self.assertEqual(result['url'], f'{"https" if ssl else "http"}://homeassistant:{port}')
            self.assertEqual(result['source'], 'discovery'); fetch.assert_called_once_with('synthetic-supervisor')

    def test_empty_and_legacy_defaults_do_not_pin_a_port(self):
        for value in ('', ' ', None, *core_address.LEGACY_DEFAULTS, 'http://homeassistant:8123/'):
            address = core_address.CoreAddress()
            result = address.refresh({'ha_url': value}, 'synthetic', lambda _: info(80))
            self.assertEqual(result['url'], 'http://homeassistant:80')
        self.assertIsNone(core_address.CoreAddress().snapshot({})['url'])

    def test_override_wins_and_removal_needs_fresh_discovery(self):
        address = core_address.CoreAddress(); override = 'https://homeassistant:9443'
        result = address.refresh({'ha_url': override}, 'synthetic', lambda _: info(80))
        self.assertEqual(result, {'url': override, 'source': 'override', 'error': ''})
        self.assertIsNone(address.snapshot({})['url'])
        self.assertEqual(address.refresh({}, 'synthetic', lambda _: info(80))['url'], 'http://homeassistant:80')
        def missing(_):
            raise OSError('Synthetic transport failure.')
        self.assertEqual(address.refresh({'ha_url': override}, 'synthetic', missing)['url'], override)

    def test_unavailable_or_invalid_reading_stays_null(self):
        address = core_address.CoreAddress()
        for value in ({}, {'result': 'error', 'data': info()['data']}, info(True), info(0), info(65536), info('80'), info(80, 'false')):
            with self.subTest(value=type(value).__name__):
                address.refresh({}, 'synthetic', lambda _: info(80))
                result = address.refresh({}, 'synthetic', lambda _: value)
                self.assertIsNone(result['url']); self.assertEqual(result['source'], 'unavailable')
        result = address.refresh({}, '', lambda _: (_ for _ in ()).throw(OSError()))
        self.assertIsNone(result['url'])

    def test_override_rejects_credentials_schemes_queries_and_bad_ports(self):
        for url in ('file:///config', 'http://user:password@homeassistant:80', 'http://homeassistant:0',
                    'http://homeassistant:99999', 'http://homeassistant:80/?token=sample', 'http://homeassistant:80/#sample'):
            self.assertIsNone(core_address.CoreAddress().refresh({'ha_url': url}, '', lambda _: info())['url'])

    def test_supervisor_transport_is_fixed_bounded_and_cannot_redirect(self):
        response = Mock(); response.status_code = 200; response.iter_content.return_value = [json.dumps(info(80)).encode()]
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.return_value = response
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        with patch.object(core_address.requests, 'Session', return_value=client):
            self.assertEqual(core_address.fetch_info('synthetic-supervisor'), info(80))
        self.assertFalse(session.trust_env)
        args, kwargs = session.get.call_args
        self.assertEqual(args, (core_address.INFO_URL,)); self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(kwargs['timeout'], (3, 5)); self.assertEqual(kwargs['headers'], {'Authorization': 'Bearer synthetic-supervisor'})
        response.iter_content.return_value = [b'x' * 65537]
        with patch.object(core_address.requests, 'Session', return_value=client), self.assertRaises(ValueError):
            core_address.fetch_info('synthetic-supervisor')
        response.status_code = 302
        with patch.object(core_address.requests, 'Session', return_value=client), self.assertRaises(ValueError):
            core_address.fetch_info('synthetic-supervisor')
        with patch.object(core_address.requests, 'Session') as no_request, self.assertRaises(ValueError):
            core_address.fetch_info('')
        no_request.assert_not_called()

    def test_a_read_with_its_own_timeout_ends_at_its_deadline_even_when_the_reply_trickles(self):
        chunks = [b'{"a"', b': 1', b'}']
        clock = iter([100.0, 100.5, 101.2, 102.5])
        response = Mock(); response.status_code = 200; response.iter_content.return_value = chunks
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.return_value = response
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        with patch.object(core_address.requests, 'Session', return_value=client), \
                patch.object(core_address.time, 'monotonic', lambda: next(clock)), \
                self.assertRaises(core_address.requests.Timeout):
            core_address.get_json('http://supervisor/core/api/states/light.sample', 'synthetic-supervisor', 4096, (0.5, 1.0))
        self.assertEqual(session.get.call_args.kwargs['timeout'], (0.5, 1.0))
        # The default timeout keeps the old bound per part of the reply: a slow whole reply is still read.
        with patch.object(core_address.requests, 'Session', return_value=client), \
                patch.object(core_address.time, 'monotonic', side_effect=AssertionError('no deadline expected')):
            self.assertEqual(core_address.get_json('http://supervisor/core/info', 'synthetic-supervisor', 4096), {'a': 1})

    def test_a_read_with_its_own_timeout_ends_at_its_deadline_when_headers_and_body_are_each_slow(self):
        """Each wait fits the timeout on its own, but their sum does not: the caller still stops at the deadline."""
        def slow_chunks(_size):
            time.sleep(0.15)
            yield b'{"a": 1}'

        def slow_get(*_args, **_kwargs):
            time.sleep(0.15)
            return response

        response = Mock(); response.status_code = 200; response.iter_content.side_effect = slow_chunks
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.side_effect = slow_get
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        # The caller stops waiting at the deadline, but the read thread ends on its own a little later. Wait for it
        # here, so no read thread outlives the test (the Home Assistant test plugin fails a test that leaves one).
        self.addCleanup(join_core_reads)
        with patch.object(core_address.requests, 'Session', return_value=client):
            start = time.monotonic()
            with self.assertRaises(core_address.requests.Timeout):
                core_address.get_json('http://supervisor/core/api/states/light.sample', 'synthetic-supervisor',
                                      4096, (0.2, 0.2))
            elapsed = time.monotonic() - start
            # Without one deadline over the whole read, the answer comes after about 0.30 s.
            self.assertLess(elapsed, 0.27)
            # A reply that fits the deadline is still read in full on the same path.
            session.get.side_effect = None; session.get.return_value = response
            response.iter_content.side_effect = None; response.iter_content.return_value = [b'{"a": 1}']
            self.assertEqual(core_address.get_json('http://supervisor/core/api/states/light.sample',
                                                   'synthetic-supervisor', 4096, (0.2, 0.2)), {'a': 1})

    def test_an_error_inside_a_read_with_a_deadline_reaches_the_caller(self):
        response = Mock(); response.status_code = 401
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.return_value = response
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        with patch.object(core_address.requests, 'Session', return_value=client), \
                self.assertRaisesRegex(ValueError, 'Supervisor read is unavailable'):
            core_address.get_json('http://supervisor/core/api/states/light.sample', 'synthetic-supervisor',
                                  4096, (0.5, 1.0))

    def test_codex_gets_the_supervisor_key_and_address_whatever_the_options_say(self):
        """SUPERVISOR_TOKEN stays, HA_TOKEN has its value and HA_URL is the Supervisor's address of Core.

        The options HA_TOKEN and ha_url, and inherited values under those names, have no effect.
        """
        option = 'HA_TOKEN'
        value = 'x' * 40
        for saved in ({option: '', 'ha_url': ''}, {option: 'y' * 40, 'ha_url': 'https://ha.example.test:8443'}):
            with self.subTest(options_set=bool(saved[option])), \
                 patch.object(server, 'core_address', core_address.CoreAddress()), \
                 patch.object(server, 'read_options', return_value={**server.DEFAULT_OPTIONS, **saved}), \
                 patch.object(core_address, 'get_json', return_value=info(80)), \
                 patch.object(server, 'check_core_access'), \
                 patch.dict(os.environ, {'SUPERVISOR_TOKEN': value, option: 'inherited',
                                         'HA_URL': 'http://stale.example.test', 'HA_RELAY_CAPABILITY': 'stale'}):
                # The worker's own reading of Core's address ignores the option too.
                self.assertEqual(server.refresh_core_address()['url'], 'http://homeassistant:80')
                self.assertEqual(server.codex_ha_url(server.read_options()), 'http://homeassistant:80')
                for environment in (server.codex_env(), server.relay_env()):
                    self.assertEqual([environment[name] for name in ('SUPERVISOR_TOKEN', option, 'HA_URL')],
                                     [value, value, 'http://supervisor/core'])
                    self.assertNotIn('HA_RELAY_CAPABILITY', environment)

    def test_task_launch_refreshes_before_the_snapshot_and_process_start(self):
        class Boundary(BaseException):
            pass
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(server, 'task_cancellation_requested', return_value=False), \
             patch.object(server, 'get_run_dir', return_value=Path(temp)), \
             patch.object(server, 'update_task'), patch.object(server, 'note_task_sign_in'), \
             patch.object(server.verification, 'begin', return_value='synthetic'), \
             patch.object(server.ha_data, 'begin', return_value='synthetic'), \
             patch.object(server, 'start_activity'), patch.object(server, 'refresh_core_address') as refresh, \
             patch.object(server, 'record_before_state', side_effect=Boundary):
            with self.assertRaises(Boundary):
                server.run_task('sample-task', 'Inspect the sample configuration.')
            refresh.assert_called_once()

    def test_a_remote_host_command_gets_the_key_and_the_address(self):
        """Run a real command as the Remote Control host does, with Python in the place of Codex.

        It gets what a chat's command gets, and no tool capability of a parent process.
        """
        value = 'x' * 40
        program = 'import json, os; print(json.dumps(dict(os.environ)))'
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(server, 'read_options', return_value=dict(server.DEFAULT_OPTIONS)), \
             patch.object(server, 'CODEX_BINARY', sys.executable), \
             patch.dict(os.environ, {'SUPERVISOR_TOKEN': value, 'HA_RELAY_CAPABILITY': 'inherited'}):
            code, text = server.make_remote_host().run(['-c', program], cwd=temp, timeout=30,
                                                       cancelled=threading.Event())
        self.assertEqual(code, 0)
        environment = json.loads(text)
        self.assertEqual(environment['CODEX_HOME'], str(server.CODEX_HOME))
        self.assertEqual([environment[name] for name in ('SUPERVISOR_TOKEN', 'HA_TOKEN', 'HA_URL')],
                         [value, value, 'http://supervisor/core'])
        self.assertNotIn('HA_RELAY_CAPABILITY', environment)


class StateReadTests(unittest.TestCase):
    """fetch_states, the read that the worker's own tools share."""

    def test_only_a_state_path_reaches_core(self):
        cases = (('/states', True), ('/states/light.sample', True), ('/states/', False), ('/states/../auth', False),
                 ('/states/light.sample?x=1', False), ('/services/light/turn_on', False), ('/config', False),
                 ('http://elsewhere.example.test/states', False))
        for path, allowed in cases:
            with self.subTest(path=path), patch.object(relay_reads, 'get_json', return_value=[]) as get:
                if allowed:
                    self.assertEqual(relay_reads.fetch_states(path, 'synthetic-supervisor'), [])
                    self.assertEqual(get.call_args.args[:3], ('http://supervisor/core/api' + path, 'synthetic-supervisor',
                                                              16 * 1024 * 1024))
                else:
                    with self.assertRaises(relay_reads.ReadError):
                        relay_reads.fetch_states(path, 'synthetic-supervisor')
                    get.assert_not_called()


class RetiredAddressLinesTest(unittest.TestCase):
    """The page shows neither the banner of a blocked address nor a Core address line; the banner style stays.

    Codex reaches Home Assistant through the Supervisor, so a block of the direct address stops nothing there. One
    table of the files the page is built from: a text each holds, and whether it must still be there. A row that
    must be gone turns red when that line comes back; a row that must stay turns red when its line is taken out,
    so the guidance in Settings, Remote Control and the style the other banners share cannot quietly disappear.
    """

    # (file under web/, text, must it still be there)
    CASES = (
        ("index.html", 'id="core-access-banner"', False),
        ("index.html", 'id="core-access-message"', False),
        ("index.html", 'id="core-access-steps"', False),
        ("index.html", 'id="remote-core-address"', False),
        ("index.html", 'id="remote-read-tools"', True),
        ("index.html", 'id="update-banner" class="page-banner"', True),
        ("assets/chat-shell.js", "renderCoreAccess", False),
        ("assets/chat-shell.js", "core-access-banner", False),
        ("assets/chat-connections.js", "core_address", False),
        ("assets/chat-connections.js", "remote-core-address", False),
        ("assets/chat-connections.js", '$("remote-read-tools").textContent', True),
        ("assets/chat-dialogs.css", ".page-banner {", True),
    )

    def test_each_page_file_holds_what_it_must(self):
        for name, text, stays in self.CASES:
            with self.subTest(file=name, text=text):
                self.assertEqual(text in (WEB / name).read_text(encoding="utf-8"), stays)


if __name__ == "__main__":
    unittest.main()
