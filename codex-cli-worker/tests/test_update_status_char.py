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


class LoadedVersion(unittest.TestCase):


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
