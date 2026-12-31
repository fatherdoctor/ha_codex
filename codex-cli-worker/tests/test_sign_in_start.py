"""At start the app never makes a sign-in code by itself; it points to the sign-in steps, and the owner starts one."""
from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server


class StartSignInTests(unittest.TestCase):
    """auto_start_login_if_needed, with the sign-in and the notifications replaced by recorders."""

    def setUp(self):
        """Point the old mark at an empty folder; record sign-in starts and notifications."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mark = folder / "auto_sign_in_started"
        self.enterContext(patch.object(server.paths, "auto_sign_in_mark", self.mark))
        self.signed_in = False
        self.enterContext(
            patch.object(server, "codex_login_status", side_effect=lambda: {"status_ok": self.signed_in})
        )
        self.starts = self.enterContext(patch.object(server, "start_codex_login_flow"))
        self.notices = self.enterContext(patch.object(server, "create_persistent_notification"))
        self.enterContext(patch.object(server, "refresh_usage_status_async"))
        self.enterContext(patch.object(server, "update_auth_state"))
        self.printed = self.enterContext(patch("builtins.print"))

    def test_a_signed_out_start_never_starts_a_sign_in_and_points_to_the_button(self):
        """Every start while signed out posts the same notice under the code notice's id and starts nothing."""
        for _ in range(3):
            server.auto_start_login_if_needed()
        self.starts.assert_not_called()
        self.assertEqual(self.notices.call_count, 3)
        _title, message, notification_id = self.notices.call_args.args
        self.assertEqual(notification_id, server.AUTH_NOTIFY_ID)
        # The notice points to the app's page and its on-screen steps, and to the two other ways in:
        # Settings for an existing account, and Sign in again above the message box for saved chats.
        self.assertIn("**Open Web UI**", message)
        self.assertIn("**Settings**", message)
        self.assertIn("**Sign in again**", message)
        # It never asks for a code at startup.
        self.assertNotIn("code:", message)
        self.assertNotIn("Get a new code", message)

    def test_a_signed_out_start_logs_that_it_waits_for_the_owner(self):
        """The console line tells the operator the app waits for the owner to start a sign-in."""
        server.auto_start_login_if_needed()
        logged = [call.args[0] for call in self.printed.call_args_list if call.args]
        self.assertTrue(any("waiting for the owner" in line for line in logged), logged)

    def test_a_signed_in_start_posts_nothing(self):
        """Signed in, the start refreshes the usage status only."""
        self.signed_in = True
        server.auto_start_login_if_needed()
        self.starts.assert_not_called()
        self.notices.assert_not_called()

    def test_the_mark_of_an_older_version_is_removed(self):
        """Versions before 0.3.2 left a mark after their own sign-in; a start removes it, signed in or not."""
        self.mark.touch()
        server.auto_start_login_if_needed()
        self.assertFalse(self.mark.exists())
        self.starts.assert_not_called()


class UnfinishedCheckTests(unittest.TestCase):
    """The real sign-in check, with only the `codex` programs and the notifications replaced."""

    def test_only_a_known_answer_is_told_to_the_owner(self):
        """Each row runs a start of the app and the end of a sign-in that Codex ended with success."""
        def finished(returncode):
            return subprocess.CompletedProcess(["codex"], returncode, stdout="", stderr="")

        timeout = subprocess.TimeoutExpired("codex", 20)
        cases = (
            # label, what the check does, OpenAI refused this sign-in, a notice at the start, the sign-in counts
            ("a timeout", timeout, False, False, True),
            ("a check that cannot run", OSError("value"), False, False, True),
            ("a check that a signal stopped", finished(-9), False, False, True),
            ("a finished no", finished(1), False, True, False),
            ("a finished yes", finished(0), False, False, True),
            ("a timeout after a refusal by OpenAI", timeout, True, True, False),
        )
        for label, check, refused, notice_at_start, counts in cases:
            with self.subTest(case=label), ExitStack() as stack:
                home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                (home / "auth.json").write_text("{}", encoding="utf-8")
                stack.enter_context(patch.object(server.paths, "codex_home", home))
                stack.enter_context(patch.object(server.paths, "auto_sign_in_mark", home / "no-such-mark"))
                stack.enter_context(patch.object(server.state, "auth_process", None))
                stack.enter_context(patch.dict(server.state.auth_state, {"login_id": "L1"}, clear=True))
                stack.enter_context(patch.dict(
                    server.state.sign_in_check, {"result": "", "auth_signature": None, "checked_at": ""}, clear=True))
                for name, value in (("codex_binary_path", "codex"), ("codex_workdir", str(home)), ("codex_env", {})):
                    stack.enter_context(patch.object(server, name, return_value=value))
                for name in ("refresh_usage_status_async", "forget_default_model", "dismiss_persistent_notification"):
                    stack.enter_context(patch.object(server, name))
                at_start = stack.enter_context(patch.object(server, "create_persistent_notification"))
                at_end = stack.enter_context(patch.object(server, "notify"))
                printed = stack.enter_context(patch("builtins.print"))
                stack.enter_context(patch.object(server.subprocess, "run", side_effect=[check, check]))
                login = stack.enter_context(patch.object(server.subprocess, "Popen")).return_value
                login.stdout = io.StringIO("")
                login.wait.return_value = 0
                if refused:
                    server.record_sign_in_check("rejected")

                server.auto_start_login_if_needed()
                self.assertEqual(at_start.called, notice_at_start)
                # A signed-in start is silent; every other start writes one line.
                signed_in = server.state.auth_state.get("status") == "authenticated"
                self.assertEqual(printed.call_count, 0 if signed_in else 1)

                server.run_codex_device_login("L1")
                self.assertEqual(server.state.auth_state["status"], "completed" if counts else "failed")
                at_end.assert_called_once()
                self.assertEqual(at_end.call_args.args[0],
                                 "Codex sign-in complete" if counts else "Codex sign-in failed")


if __name__ == "__main__":
    unittest.main()
