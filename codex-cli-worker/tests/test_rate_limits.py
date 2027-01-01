"""Usage from Codex's own rate-limit read, and usage unavailable with the reason when that read fails."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server
import worker_constants

# The reply `codex app-server` 0.166.0 gave on a lab install (ids already redacted there): one weekly window,
# sent as `primary`, with no `secondary` and no 5-hour window on that plan.
CAPTURED = json.loads((Path(__file__).with_name("fixtures") / "account-rateLimits-read.json").read_text())
CENTRAL = timezone(timedelta(hours=-6))
NOW = datetime(2026, 11, 8, 21, 37, tzinfo=CENTRAL)

FAKE_APP_SERVER = """#!{python}
import json, sys
reply = json.loads({reply!r})
for line in sys.stdin:
    message = json.loads(line)
    if message.get("method") == "initialize":
        print(json.dumps({{"id": message["id"], "result": {{"userAgent": "fake"}}}}), flush=True)
        print(json.dumps({{"method": "account/updated", "params": {{"authMode": "chatgpt"}}}}), flush=True)
    elif message.get("method") == "account/rateLimits/read":
        {answer}
"""


class UsageFromRateLimitsTests(unittest.TestCase):
    """The mapping from the captured result onto the usage fields the sensors read."""

    def test_captured_weekly_window_fills_the_weekly_fields(self) -> None:
        """Window length, not slot, picks the field; the percentage is what is left; the reset is local time."""
        usage = server.usage_from_rate_limits(CAPTURED["result"], NOW)
        self.assertEqual(usage["weekly_percent"], "100")
        self.assertEqual(usage["weekly_limit"], "weekly 100%")
        reset = datetime.fromtimestamp(1794771099, tz=CENTRAL)
        self.assertEqual(usage["weekly_reset_at"], reset.isoformat())
        self.assertEqual(usage["weekly_reset"], f"{reset:%H:%M} on {reset.day} {reset:%b}")
        self.assertEqual(usage["five_hour_percent"], "")
        self.assertEqual(usage["five_hour_limit"], "")
        self.assertIn("weekly 100% left", usage["raw_excerpt"])

    def test_both_windows_and_used_percent_become_left(self) -> None:
        """A 5-hour window in either slot is placed by its length; 37 % used is 63 % left."""
        result = {"rateLimits": {
            "primary": {"usedPercent": 37, "windowDurationMins": 10080, "resetsAt": 1794771099},
            "secondary": {"usedPercent": 12.6, "windowDurationMins": 300, "resetsAt": 1794200000}}}
        usage = server.usage_from_rate_limits(result, NOW)
        self.assertEqual((usage["weekly_percent"], usage["five_hour_percent"]), ("63", "87"))
        self.assertEqual(usage["five_hour_reset"], f"{datetime.fromtimestamp(1794200000, tz=CENTRAL):%H:%M}")

    def test_malformed_windows_give_nothing(self) -> None:
        """Missing fields, a window of an unknown length and a non-object result give empty usage fields."""
        for result in ({}, {"rateLimits": None}, {"rateLimits": {"primary": {"usedPercent": "x"}}},
                       {"rateLimits": {"primary": {"usedPercent": 5, "windowDurationMins": 3000}}}):
            with self.subTest(result=result):
                usage = server.usage_from_rate_limits(result, NOW)
                self.assertEqual((usage["five_hour_limit"], usage["weekly_limit"]), ("", ""))


class ReadRateLimitsTests(unittest.TestCase):
    """The app-server conversation, against a stand-in that answers with the captured reply."""

    def fake_codex(self, answer: str) -> str:
        """Write an executable stand-in for the CLI and return its path."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "codex"
        path.write_text(FAKE_APP_SERVER.format(python=sys.executable, reply=json.dumps(CAPTURED), answer=answer))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def read(self, answer: str, limit: float = 5) -> dict:
        """Run the read against the stand-in in a temporary working folder, with a read limit in seconds."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        real_popen = server.subprocess.Popen

        def popen(args, **kwargs):
            return real_popen(args, **{**kwargs, "cwd": folder.name})

        with (patch.object(server, "codex_env", return_value=dict(os.environ)),
              patch.object(server.subprocess, "Popen", side_effect=popen),
              patch.object(worker_constants, "RATE_LIMITS_TIMEOUT_SECONDS", limit)):
            return server.read_codex_rate_limits(self.fake_codex(answer))

    def test_initialize_then_read_returns_the_result(self) -> None:
        """The read skips notices and returns the result of request 2."""
        result = self.read('print(json.dumps({"id": message["id"], "result": reply["result"]}), flush=True)')
        self.assertEqual(result["rateLimits"]["primary"]["windowDurationMins"], 10080)

    def test_a_notice_and_the_result_in_one_write_are_both_read(self) -> None:
        """Messages that arrive in one chunk are read at once, not left in a buffer until the deadline."""
        started = time.monotonic()
        result = self.read(
            'sys.stdout.write(json.dumps({"method": "account/updated", "params": {}}) + "\\n"'
            ' + json.dumps({"id": message["id"], "result": reply["result"]}) + "\\n"); sys.stdout.flush()')
        self.assertEqual(result["rateLimits"]["primary"]["windowDurationMins"], 10080)
        self.assertLess(time.monotonic() - started, 4)

    def test_error_or_silence_raises(self) -> None:
        """An error reply raises with its message; a stand-in that never answers times out."""
        with self.assertRaisesRegex(RuntimeError, "not signed in"):
            self.read('print(json.dumps({"id": message["id"], "error": {"message": "not signed in"}}), flush=True)')
        with self.assertRaises((TimeoutError, RuntimeError)):
            # The silent stand-in waits out the whole read limit (patched RATE_LIMITS_TIMEOUT_SECONDS): 1 s, not 5 s.
            self.read("pass", limit=1)


class FetchCodexUsageTests(unittest.TestCase):
    """The account's read is the only source: a failure leaves usage unavailable with the reason."""

    def fetch(self, read=None, active=None, codex=server.CODEX_BINARY, signed_in=True, finished=True):
        """Run fetch_codex_usage with stand-ins for the CLI, its sign-in check and the read; no process may start."""
        with (patch.object(server, "active_task_id", return_value=active),
              patch.object(server, "codex_binary_path", return_value=codex),
              patch.object(server, "codex_login_status",
                           return_value={"status_ok": signed_in, "status_known": finished}),
              patch.object(server, "read_codex_rate_limits", **(read or {"return_value": CAPTURED["result"]})),
              patch.object(server.subprocess, "Popen") as popen):
            usage = server.fetch_codex_usage()
        # No terminal session is started to read a screen, on any path.
        popen.assert_not_called()
        return usage

    def assert_unavailable(self, usage, category):
        """The usage has no figures, no source and no note, and names the reason for the category."""
        reason = server.USAGE_FAILURE_MESSAGES[category]
        self.assertEqual((usage["status"], usage["source"], usage["note"]), ("unavailable", "", ""))
        self.assertEqual((usage["rate_limits_error"], usage["rate_limits_error_category"]), (reason, category))
        self.assertEqual(usage["error"], f"Codex usage is unavailable. {reason}")
        for key in ("five_hour_limit", "five_hour_percent", "weekly_limit", "weekly_percent", "weekly_reset_at",
                    "raw_excerpt"):
            self.assertEqual(usage[key], "", key)

    def test_the_accounts_read_is_used(self) -> None:
        """A good read sets the fields with source rate_limits and no note."""
        usage = self.fetch()
        self.assertEqual((usage["status"], usage["source"], usage["note"]), ("ok", "rate_limits", ""))
        self.assertEqual(usage["weekly_percent"], "100")
        self.assertEqual((usage["error"], usage["rate_limits_error"]), ("", ""))

    def test_a_failed_read_leaves_usage_unavailable_with_the_reason(self) -> None:
        """A failure, or a reply with no window, gives no estimate: usage is unavailable and says why."""
        cases = (({"side_effect": TimeoutError("slow")}, "unavailable"),
                 ({"return_value": {"rateLimits": {}}}, "missing_window"))
        for read, category in cases:
            with self.subTest(category=category):
                self.assert_unavailable(self.fetch(read=read), category)

    def test_a_missing_cli_says_so(self) -> None:
        """With no CLI the read is not made and the reason says so."""
        read = Mock()
        self.assert_unavailable(self.fetch(read={"new": read}, codex=""), "no_codex")
        read.assert_not_called()

    def test_each_end_of_the_sign_in_check_gives_its_own_reason(self) -> None:
        """Only a check that finished with no reads as signed out; the quota is read only after a yes."""
        cases = (
            # label, signed in, the check finished, the reason ("" for a good read)
            ("finished with yes", True, True, ""),
            ("finished with no", False, True, "signed_out"),
            ("did not finish", False, False, "unavailable"),
        )
        for label, signed_in, finished, category in cases:
            with self.subTest(case=label):
                read = Mock(return_value=CAPTURED["result"])
                usage = self.fetch(read={"new": read}, signed_in=signed_in, finished=finished)
                if category:
                    self.assert_unavailable(usage, category)
                    read.assert_not_called()
                else:
                    self.assertEqual((usage["status"], usage["rate_limits_error_category"]), ("ok", ""))
                    read.assert_called_once()

    def test_the_payload_keeps_only_the_fixed_reasons(self) -> None:
        """The state the page and the sensors read carries the fixed reason text, never other error text."""
        with patch.dict(server.state.usage_state):
            server._update_usage_state(**server.usage_unavailable("signed_out"))
            self.assertEqual(server.usage_status_payload()["error"], "Codex usage is unavailable. Codex is not signed in.")
            server._update_usage_state(error="raw upstream text", rate_limits_error="raw upstream text",
                                       rate_limits_error_category="something new")
            payload = server.usage_status_payload()
            self.assertEqual(payload["error"], "Codex usage is unavailable. Codex usage could not be read.")
            self.assertEqual(payload["rate_limits_error"], "Codex usage could not be read.")

    def test_a_running_task_defers_and_keeps_the_last_figures(self) -> None:
        """While a task runs the read is not made; only the status and its message change, so the figures stay."""
        with patch.object(server, "read_codex_rate_limits") as read:
            usage = self.fetch(active="task")
            read.assert_not_called()
        self.assertEqual(usage, {"status": "deferred", "error": server.USAGE_DEFERRED})
        with patch.dict(server.state.usage_state, {"weekly_percent": "70", "source": "rate_limits"}):
            server._update_usage_state(**usage)
            payload = server.usage_status_payload()
        self.assertEqual((payload["status"], payload["weekly_percent"], payload["source"]),
                         ("deferred", "70", "rate_limits"))


if __name__ == "__main__":
    unittest.main()
