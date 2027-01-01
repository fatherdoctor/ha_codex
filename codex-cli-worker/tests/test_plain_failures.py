"""The plain failures at the door: the sentence the page is told when Home Assistant gives no answer at all.

A bare Flask app carries one route that answers as a route of the worker does: 403 with the refusal, or the answer.
The refusal itself never changes - an account that cannot be checked is still refused - only the sentence with it.
Every value here is invented.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from flask import Flask, jsonify

from test_server import server  # First: it puts the worker's folder on sys.path.

import ha_client  # noqa: E402  (after test_server, which puts the worker folder on the path)
import request_access  # noqa: E402  (the kind of the failure that gets no answer)

# One invented value, made at run time and never written out.
VALUE = "x" * 40
ADMIN_ID = "01234567-89ab-cdef-0123-456789abcdef"
INGRESS = {"X-Ingress-Path": "/api/hassio_ingress/test", "X-Remote-User-Id": ADMIN_ID}
PROXY = {"REMOTE_ADDR": server.INGRESS_PROXY_IP}
UNANSWERING = server.HOME_ASSISTANT_UNANSWERING
UNVERIFIED = server.UNVERIFIED_ACCOUNT

# One row for each way the user look-up can fail: what the session does, and the sentence the page is told. A session
# that gets no answer at all says that Home Assistant does not answer; a session that answers with a fault keeps the
# sentence of an account that could not be verified. Either way the request is refused.
CASES = (
    ("Home Assistant is restarting", ConnectionRefusedError("connection refused"), UNANSWERING),
    ("the proxy answers 502", Exception("HTTP 502 from the proxy"), UNANSWERING),
    ("the read runs out of time", TimeoutError("the read timed out"), UNANSWERING),
    ("the session breaks while it reads", ConnectionResetError("the session broke"), UNANSWERING),
    ("Home Assistant refuses the credential", ha_client.WsError("auth"), UNVERIFIED),
    ("Home Assistant answers with a fault", ha_client.WsError("failed"), UNVERIFIED),
)


class PlainFailureTests(unittest.TestCase):
    """One Ingress request per row: the sentence of that failure, and the refusal that stays beside it."""

    def probe_client(self):
        """A bare app with one route that answers as a route of the worker does."""
        app = Flask(__name__)

        @app.get("/probe")
        def probe():
            admin, refusal = server.ingress_admin()
            if admin is None:
                return jsonify({"ok": False, "error": refusal}), 403
            return jsonify({"ok": True, "admin": admin})

        return app.test_client()

    def test_each_failure_keeps_its_own_sentence_and_still_refuses(self):
        """No answer says that Home Assistant does not answer; a fault keeps the other sentence; both refuse."""
        for label, failure, expected in CASES:
            with self.subTest(case=label), \
                    patch.object(server, "ha_token", return_value=VALUE), \
                    patch.object(server.state, "admin_cache", {}), \
                    patch.object(ha_client, "ws", side_effect=failure):
                answer = self.probe_client().get("/probe", headers=INGRESS, environ_overrides=PROXY)
                self.assertEqual(answer.status_code, 403, f"{label}: the request is refused")
                self.assertEqual(answer.get_json(), {"ok": False, "error": expected}, label)

    def test_a_session_that_got_no_answer_raises_its_own_kind(self):
        """The kind tells the two failures apart; it is a RuntimeError, so a caller that refuses a failed look-up refuses it."""
        self.assertTrue(issubclass(request_access.HomeAssistantUnreachable, RuntimeError),
                        "a caller that refuses every failed look-up must go on refusing this one")
        with patch.object(server, "ha_token", return_value=VALUE), \
                patch.object(ha_client, "ws", side_effect=ConnectionRefusedError("connection refused")):
            with self.assertRaises(request_access.HomeAssistantUnreachable):
                server.lookup_ha_users()


if __name__ == "__main__":
    unittest.main()