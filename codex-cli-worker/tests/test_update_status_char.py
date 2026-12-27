"""Characterize the update banner facts without contacting Home Assistant."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import update_status as status  # noqa: E402


def manifest(version="1.2.3"):
    return {"id": 1, "type": "result", "success": True, "result": {"version": version}}


class Socket:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.timeouts = []
        self.closed = False

    def recv(self):
        value = self.replies.pop(0)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)

    def send(self, value):
        self.sent.append(json.loads(value))

    def settimeout(self, value):
        self.timeouts.append(value)

    def close(self):
        self.closed = True


ACCESS = "value"


class VersionLimits(unittest.TestCase):
    def test_clean_version_shape_and_length(self):
        self.assertEqual(status.clean_version("a" * 40), "a" * 40)
        self.assertIsNone(status.clean_version("a" * 41))

    def test_a_malformed_version_on_disk_is_never_compared(self):
        with patch.object(status, "install_option_on", return_value=True), \
                patch.object(status, "manifest_version", return_value="bad version"), \
                patch.object(status, "loaded_integration_version") as loaded:
            self.assertIsNone(status.restart_version(ACCESS))
        loaded.assert_not_called()

    def test_the_self_info_read_is_size_limited(self):
        with patch.object(status, "get_json", return_value={}) as get:
            self.assertIsNone(status.available_update(ACCESS))
        get.assert_called_once_with(status.SELF_INFO_URL, ACCESS, status.MAX_REPLY_BYTES)


class LoadedVersion(unittest.TestCase):
    def test_the_connection_has_a_time_limit(self):
        ws = Socket([{"type": "auth_required"}, {"type": "auth_ok"}, manifest()])
        with patch.object(status.websocket, "create_connection", return_value=ws) as connect:
            self.assertEqual(status.loaded_integration_version(ACCESS), "1.2.3")
        connect.assert_called_once_with(status.CORE_WEBSOCKET_URL, timeout=status.WEBSOCKET_SECONDS)

    def test_missing_token_never_connects(self):
        with patch.object(status.websocket, "create_connection") as connect, self.assertRaises(status.ReadFailed):
            status.loaded_integration_version("")
        connect.assert_not_called()

    def test_bad_or_oversized_replies_and_io_failure_are_refused_and_closed(self):
        cases = ([{"type": "wrong"}], [{"type": "auth_required"}, {"type": "auth_invalid"}],
                 ["not-json"], ["[]"], ["x" * (status.MAX_REPLY_BYTES + 1)],
                 [{"type": "auth_required"}, OSError("test error")],
                 [{"type": "auth_required"}, {"type": "auth_ok"}, manifest("bad value")])
        for index, replies in enumerate(cases):
            with self.subTest(case=index):
                ws = Socket(replies)
                with patch.object(status.websocket, "create_connection", return_value=ws), \
                        self.assertRaises(status.ReadFailed):
                    status.loaded_integration_version("example-token")
                self.assertTrue(ws.closed)


if __name__ == "__main__":
    unittest.main()
