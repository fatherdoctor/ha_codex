"""A sign-out that fails says so in plain words, posts no "signed out" notice and leaves Remote Control as it was.

No Codex runs here: a stand-in answers `codex logout` and `codex login status`.
"""
from __future__ import annotations

import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

WAIT = "Wait for the working chats to finish before signing out."
UNFINISHED = "The sign-out did not finish. You are still signed in. Try again."
HIDDEN = "[hidden]"


def ended(code: int, text: str = "") -> SimpleNamespace:
    """Return a command that ended with this exit code and this line."""
    return SimpleNamespace(returncode=code, stdout="", stderr=text)


class SignOutTests(unittest.TestCase):
    def test_the_answer_the_state_the_notice_and_remote_control_follow_the_sign_out(self) -> None:
        private = "x" * 40
        slow = subprocess.TimeoutExpired("codex", 30)
        signed_in, signed_out = ended(0, "Logged in"), ended(1, "Not logged in")
        fails, line = ended(1, f"Could not remove {private}"), f"Could not remove {HIDDEN}"
        cases = (
            # name, the working chat, `codex logout`, `codex login status`, OpenAI's last answer,
            # the error (None: signed out), the state after it
            ("it succeeds", None, ended(0), signed_out, "", None, "logged_out"),
            ("it succeeds, the check would not finish", None, ended(0), slow, "", None, "logged_out"),
            ("it fails, the check says signed out", None, fails, signed_out, "", None, "logged_out"),
            ("it fails, the check says signed in", None, fails, signed_in, "", line, "logout_failed"),
            ("it fails, the check did not finish", None, fails, slow, "", line, "logout_failed"),
            ("it fails, the check reports an error", None, fails, ended(1, "Configuration error"), "", line, "logout_failed"),
            ("it fails, a signal stopped the check", None, fails, ended(-15), "", line, "logout_failed"),
            ("it fails, OpenAI refused the saved sign-in", None, fails, signed_in, "rejected", line, "logout_failed"),
            ("it does not start", None, OSError(f"Could not remove {private}"), signed_in, "", line, "logout_failed"),
            ("it times out", None, slow, signed_in, "", UNFINISHED, "logout_failed"),
            ("it times out, the check says signed out", None, slow, signed_out, "", None, "logged_out"),
            ("a chat works", "chat", ended(0), signed_in, "", WAIT, "completed"),
        )
        for name, chat, logout, check, refused, error, state in cases:
            def run(command, logout=logout, check=check, **_options):
                answer = logout if command[1:] == ["logout"] else check
                if isinstance(answer, Exception):
                    raise answer
                return answer

            stop, notify = MagicMock(), MagicMock()
            with self.subTest(name), \
                    patch.multiple(
                        server, active_task_id=lambda chat=chat: chat, codex_binary_path=lambda: "codex",
                        codex_env=lambda: {}, codex_workdir=lambda: "/",
                        redact=lambda text: text.replace(private, HIDDEN), _auth_signature=lambda: (1, 1),
                        stop_remote_control_for_sign_out=stop, notify=notify,
                        dismiss_persistent_notification=MagicMock(), forget_default_model=MagicMock(),
                        refresh_usage_status_async=MagicMock()), \
                    patch.object(server.state, "auth_process", None), \
                    patch.dict(server.state.auth_state, {"status": "completed"}, clear=True), \
                    patch.dict(server.state.sign_in_check,
                               {"result": refused, "auth_signature": (1, 1), "checked_at": ""}, clear=True), \
                    patch.object(server.subprocess, "run", side_effect=run):
                answer = server.logout_codex()
                done = error is None
                self.assertEqual((answer["ok"], answer.get("error")), (done, error))
                self.assertEqual(server.state.auth_state["status"], state)
                self.assertEqual([call.args[0] for call in notify.call_args_list], ["Codex signed out"] if done else [])
                self.assertEqual(stop.call_count, int(done), "Remote Control stops only after a sign-out that is done")


if __name__ == "__main__":
    unittest.main()
