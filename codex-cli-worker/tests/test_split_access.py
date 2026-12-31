"""The split of the masks and the door checks: masking.py and request_access.py never import server, and every
name a test replaces on server reaches the moved code at the moment of the call.
"""
from __future__ import annotations

import subprocess
import sys
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from flask import Flask, jsonify

from test_server import server  # First: it puts the worker's folder on sys.path.

import ha_client  # noqa: E402  (after test_server, which puts the worker folder on the path)

WORKER = Path(__file__).resolve().parents[1]

# A value made at run time, never written out, and the label and the header names that stand in front of one.
VALUE = "x" * 40
OTHER_VALUE = "y" * 40
LABEL = "token"
WORKER_HEADER = "X-Codex-Worker-Token"
AUTH_HEADER = "Authorization"
ADMIN_ID = "01234567-89ab-cdef-0123-456789abcdef"
ADMIN = {"id": ADMIN_ID, "name": "Rivet", "is_active": True, "group_ids": ["system-admin"]}
INGRESS = {"X-Ingress-Path": "/api/hassio_ingress/test", "X-Remote-User-Id": ADMIN_ID}
ORIGINAL_PROXY = server.INGRESS_PROXY_IP
MOVED_NAMES = ("SENSITIVE_REPLACEMENTS", "known_secret_values", "redact", "SHARE_STEP_MARKS", "SHARE_MAX_LINES",
               "SHARE_SECRET_KEY", "SHARE_SECRET_SEPARATOR", "SHARE_QUOTED_BODY", "SHARE_DOUBLE_QUOTED",
               "SHARE_SINGLE_QUOTED", "SHARE_SECRET_REPLACEMENTS", "share_redact", "share_step_line",
               "share_transcript", "require_auth", "is_ingress_request", "lookup_ha_users", "UNVERIFIED_ACCOUNT",
               "ingress_admin", "require_ingress")


class ImportTests(unittest.TestCase):
    """The two modules stand on their own: importing them loads no part of the worker server."""

    def test_importing_the_modules_does_not_load_server(self):
        """In a fresh process, importing masking and request_access leaves the name server out of sys.modules."""
        code = ("import sys, types; sys.path.insert(0, %r); "
                "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
                "import masking, request_access; "
                "raise SystemExit(1 if 'server' in sys.modules else 0)") % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """A replaced server name takes effect in the moved checks, in one table of like cases."""

    def probe_client(self):
        """A bare app with one route that answers what server.ingress_admin says of this request."""
        app = Flask(__name__)

        @app.get("/probe")
        def probe():
            admin, refusal = server.ingress_admin()
            return jsonify({"admin": admin, "refusal": refusal})

        return app.test_client()

    def test_each_replaced_name_reaches_ingress_admin(self):
        """The user list, the administrator cache and the proxy address are read at the moment of the call.

        Each row replaces one or more names on server, makes one Ingress request through a bare app and expects
        the answer of the replaced names, not of the ones the module was built with.
        """
        seeded = {ADMIN_ID: (time.monotonic(), {"user_id": ADMIN_ID, "name": "Cached"})}

        def refuse_lookup():
            raise AssertionError("the replaced cache should have answered")

        cases = (
            # label, the replacements, the request headers, the request address, the expected answer
            ("the user list", (("lookup_ha_users", lambda: [ADMIN]), ("admin_cache", {})), INGRESS,
             {"REMOTE_ADDR": ORIGINAL_PROXY},
             {"admin": {"user_id": ADMIN_ID, "name": "Rivet"}, "refusal": ""}),
            ("the administrator cache", (("admin_cache", seeded), ("lookup_ha_users", refuse_lookup)),
             INGRESS, {"REMOTE_ADDR": ORIGINAL_PROXY},
             {"admin": {"user_id": ADMIN_ID, "name": "Cached"}, "refusal": ""}),
            ("the proxy address, a match", (("INGRESS_PROXY_IP", "127.0.0.1"), ("lookup_ha_users", lambda: [ADMIN]),
                                            ("admin_cache", {})),
             INGRESS, {"REMOTE_ADDR": "127.0.0.1"},
             {"admin": {"user_id": ADMIN_ID, "name": "Rivet"}, "refusal": ""}),
            ("the proxy address, no match", (("INGRESS_PROXY_IP", "127.0.0.1"),), INGRESS,
             {"REMOTE_ADDR": ORIGINAL_PROXY},
             {"admin": None, "refusal": "Open Codex through Home Assistant and sign in as an administrator "
                                        "to answer permission requests."}),
        )
        for label, replacements, headers, environ, expected in cases:
            with self.subTest(case=label), ExitStack() as stack:
                for name, replacement in replacements:
                    if name == "admin_cache":
                        target = server.state
                    else:
                        target = server
                    stack.enter_context(patch.object(target, name, replacement))
                answer = self.probe_client().get("/probe", headers=headers, environ_overrides=environ)
                self.assertEqual(answer.get_json(), expected)


class RuntimeValueTests(unittest.TestCase):
    """The masks hide a value that exists only at the moment of the call."""

    def test_a_value_made_at_run_time_is_hidden(self):
        """redact and share_redact hide the run-time value behind a label of the mask rules, in the same order."""
        text = f"{LABEL}: {VALUE}"
        for mask in (server.redact, server.share_redact):
            with self.subTest(mask=mask.__name__):
                result = mask(text)
                self.assertNotIn(VALUE, result)
                self.assertIn("[redacted]", result)


class ShareTranscriptTests(unittest.TestCase):
    """The Share transcript shape, written out in full: a message per exchange, its steps, its answer, nothing else."""

    def test_the_transcript_of_two_exchanges_is_exact(self):
        """The first exchange keeps its message, steps and answer; the second, with no steps and no answer, keeps only its message.

        The whole text is compared, so a message dropped next to the heading it follows, or an "## Codex" heading
        where no answer was given, is visible here and nowhere else: the chat page tests the same words through a
        file whose title repeats the first message.
        """
        turns = [
            {"turn_id": "t1", "created_at": "2026-12-22T00:00:00", "message": "Why is the porch light on?",
             "summary": "A sunset automation turned it on."},
            {"turn_id": "t2", "created_at": "", "message": "And the garage?"},
        ]
        steps = {"t1": [{"kind": "command", "text": "grep porch", "exit_code": 1}]}
        text = server.share_transcript("Title", turns, steps)
        self.assertEqual(text, (
            "# Title\n"
            "\n"
            "## You · 2026-12-22T00:00:00\n"
            "\n"
            "Why is the porch light on?\n"
            "\n"
            "### Steps\n"
            "\n"
            "› grep porch (exit 1)\n"
            "\n"
            "## Codex\n"
            "\n"
            "A sunset automation turned it on.\n"
            "\n"
            "## You\n"
            "\n"
            "And the garage?\n"
        ))


class DoorTests(unittest.TestCase):
    """The checks at the door of a route, case by case: who passes, what they are asked for, and what a failed look-up says."""

    def require_auth_client(self):
        """A bare app with one route behind the real require_auth, as a route of the worker is."""
        app = Flask(__name__)

        @app.get("/probe")
        @server.require_auth
        def probe():
            return jsonify({"ok": True})

        return app.test_client()

    def test_each_request_is_answered_by_the_door(self):
        """Ingress passes without a credential; the token passes; nothing else passes; only the token is seen.

        Each row is one request through the real decorator. The last column is whether the integration's last-seen
        time was updated, which happens only on an authenticated worker request.
        """
        seen_before = server.state.integration_state["seen"]
        self.addCleanup(lambda: server.state.integration_state.update(seen=seen_before))
        with patch.object(server, "api_token", return_value=VALUE):
            client = self.require_auth_client()
            cases = (
                # label, headers, the request address, the status, whether the request was seen
                ("ingress, no credential", INGRESS, {"REMOTE_ADDR": ORIGINAL_PROXY}, 200, False),
                ("the bearer form", {AUTH_HEADER: f"Bearer {VALUE}"}, {}, 200, True),
                ("the worker header", {WORKER_HEADER: VALUE}, {}, 200, True),
                ("the basic form beside the worker header", {AUTH_HEADER: f"Basic {OTHER_VALUE}", WORKER_HEADER: VALUE},
                 {}, 200, True),
                ("no credential", {}, {}, 401, False),
                ("a bearer with another value", {AUTH_HEADER: f"Bearer {OTHER_VALUE}"}, {}, 401, False),
            )
            for label, headers, environ, status, seen in cases:
                with self.subTest(case=label):
                    server.state.integration_state["seen"] = None
                    answer = client.get("/probe", headers=headers, environ_overrides=environ)
                    self.assertEqual(answer.status_code, status)
                    self.assertEqual(server.state.integration_state["seen"] is None, not seen)

    def test_an_empty_token_refuses_before_any_call(self):
        """lookup_ha_users refuses an empty credential before it reaches the WebSocket; any call proves it did not."""
        with patch.object(server, "ha_token", return_value=""), \
                patch.object(ha_client, "ws",
                             side_effect=AssertionError("an empty token must refuse before any call")):
            with self.assertRaisesRegex(RuntimeError, "no Home Assistant credential"):
                server.lookup_ha_users()

    def test_each_error_kind_keeps_its_own_message(self):
        """A refused credential says so; any other failed session says the user list did not come, and the caller refuses."""
        cases = (("auth", "refused the credential"), ("failed", "did not return its user list"))
        for kind, message in cases:
            with self.subTest(kind=kind), \
                    patch.object(server, "ha_token", return_value=VALUE), \
                    patch.object(ha_client, "ws", side_effect=ha_client.WsError(kind)):
                with self.assertRaisesRegex(RuntimeError, message):
                    server.lookup_ha_users()


if __name__ == "__main__":
    unittest.main()
