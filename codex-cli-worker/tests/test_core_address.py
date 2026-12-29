"""Bounded JSON reads from the Supervisor."""
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core_address  # noqa: E402


VALUE = "x" * 40
SELF_INFO_URL = "http://supervisor/addons/self/info"


def join_core_reads():
    """Wait for each read thread that a deadline left running, and fail if one is still running after 2 s."""
    for thread in [t for t in threading.enumerate() if t.name == 'core-read']:
        thread.join(2)
        if thread.is_alive():
            raise AssertionError('a core-read thread is still running after its test')


class SupervisorTransportTests(unittest.TestCase):
    def test_supervisor_transport_is_fixed_bounded_and_cannot_redirect(self):
        response = Mock(); response.status_code = 200; response.iter_content.return_value = [json.dumps({"data": {"update_available": False}}).encode()]
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.return_value = response
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        with patch.object(core_address.requests, 'Session', return_value=client):
            self.assertEqual(core_address.get_json(SELF_INFO_URL, VALUE, 65536),
                             {"data": {"update_available": False}})
        self.assertFalse(session.trust_env)
        args, kwargs = session.get.call_args
        self.assertEqual(args, (SELF_INFO_URL,)); self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(kwargs['timeout'], (3, 5)); self.assertEqual(kwargs['headers'], {'Authorization': 'Bearer ' + VALUE})
        for status, chunks, error in (
            (200, [b'x' * 65537], core_address.ResponseTooLarge),
            (302, [b'{"data": {}}'], ValueError),
        ):
            with self.subTest(status=status):
                response.status_code = status
                response.iter_content.return_value = chunks
                with patch.object(core_address.requests, 'Session', return_value=client), self.assertRaises(error):
                    core_address.get_json(SELF_INFO_URL, VALUE, 65536)
        with patch.object(core_address.requests, 'Session') as no_request, self.assertRaises(ValueError):
            core_address.get_json(SELF_INFO_URL, '', 65536)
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
            core_address.get_json('http://supervisor/core/api/states/light.sample', VALUE, 4096, (0.5, 1.0))
        self.assertEqual(session.get.call_args.kwargs['timeout'], (0.5, 1.0))
        # The default timeout keeps the old bound per part of the reply: a slow whole reply is still read.
        with patch.object(core_address.requests, 'Session', return_value=client), \
                patch.object(core_address.time, 'monotonic', side_effect=AssertionError('no deadline expected')):
            self.assertEqual(core_address.get_json('http://supervisor/core/info', VALUE, 4096), {'a': 1})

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
                core_address.get_json('http://supervisor/core/api/states/light.sample', VALUE,
                                      4096, (0.2, 0.2))
            elapsed = time.monotonic() - start
            # Without one deadline over the whole read, the answer comes after about 0.30 s.
            self.assertLess(elapsed, 0.27)
            # A reply that fits the deadline is still read in full on the same path.
            session.get.side_effect = None; session.get.return_value = response
            response.iter_content.side_effect = None; response.iter_content.return_value = [b'{"a": 1}']
            self.assertEqual(core_address.get_json('http://supervisor/core/api/states/light.sample',
                                                   VALUE, 4096, (0.2, 0.2)), {'a': 1})

    def test_an_error_inside_a_read_with_a_deadline_reaches_the_caller(self):
        response = Mock(); response.status_code = 401
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        session = Mock(); session.get.return_value = response
        client = Mock(); client.__enter__ = Mock(return_value=session); client.__exit__ = Mock(return_value=False)
        with patch.object(core_address.requests, 'Session', return_value=client), \
                self.assertRaisesRegex(ValueError, 'Supervisor read is unavailable'):
            core_address.get_json('http://supervisor/core/api/states/light.sample', VALUE,
                                  4096, (0.5, 1.0))

if __name__ == "__main__":
    unittest.main()
