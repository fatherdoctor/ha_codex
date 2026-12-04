"""Home Assistant configuration check, pre-change copies, and gated dashboard saves."""
from __future__ import annotations

import tempfile
import unittest
import warnings
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server


LWP_COOKIE_JAR = (
    '#LWP-Cookies-2.0\n'
    'Set-Cookie3: session=fake-cookie; path="/"; domain=".icloud.example"; '
    'path_spec; discard; version=0\n'
)
# Home Assistant's iCloud integration keeps its jar under .storage/icloud. Other
# integrations keep theirs under their own names, as iCloud3 does here.
ICLOUD_COOKIE_JAR = ".storage/icloud/account.cookiejar"
OTHER_COOKIE_JAR = ".storage/icloud3.apple_acct/account.cookies"


class FileSyntaxValidationTests(unittest.TestCase):
    """Changed files are parsed using their own format without being rewritten."""

    def setUp(self):
        """Keep all validation inputs in a temporary configuration folder."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.config = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(server, "CONFIG_ROOT", self.config))

    def test_valid_cookie_jars_are_read_only(self):
        """Added and refreshed cookie jars, including empty jars, pass without writes wherever they are kept."""
        for rel in (ICLOUD_COOKIE_JAR, ".storage/icloud/nested/account.COOKIEJAR", OTHER_COOKIE_JAR, ".storage/jar"):
            path = self.config / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            expired = LWP_COOKIE_JAR.replace('discard;', 'expires="2000-01-01 00:00:00Z";')
            commented = LWP_COOKIE_JAR.replace("\n", "\n\n  # Cookie metadata comment\n\n", 1)
            for content in ("#LWP-Cookies-2.0\n", LWP_COOKIE_JAR, expired, commented):
                for change in ("added", "changed"):
                    with self.subTest(rel=rel, content=content, change=change):
                        path.write_text(content, encoding="utf-8")
                        before = path.read_bytes()
                        modified = path.stat().st_mtime_ns
                        self.assertEqual(server.validate_changed_files({change: [rel]}), [])
                        self.assertEqual(path.read_bytes(), before)
                        self.assertEqual(path.stat().st_mtime_ns, modified)

    def test_malformed_cookie_jars_do_not_expose_contents(self):
        """Bad headers, cookie records, and encodings fail without leaking cookie data."""
        malformed = (
            b"#LWP-Cookies-2.0\nSet-Cookie3: session=fake-private-cookie; version=0\n",
            b"#LWP-Cookies-2.0\n\xfffake-private-cookie\n",
            b"#LWP-Cookies-2.0\nSet-Cookie3 session=fake-private-cookie\n",
            b"#LWP-Cookies-2.0\nSet-Cookie3:\n",
            b"#LWP-Cookies-2.0\nSet-Cookie3: ;\n",
            b"#LWP-Cookies-2.0\nunexpected=fake-private-cookie\n",
            b"#LWP-Cookies-fake-private-cookie\n",
        )
        cases = [(rel, content) for rel in (ICLOUD_COOKIE_JAR, OTHER_COOKIE_JAR) for content in malformed]
        # The iCloud jar is known by its path, so it is checked as a jar even without its header.
        cases.append((ICLOUD_COOKIE_JAR, b"fake-private-cookie-is-not-an-LWP-header\n"))
        for rel, content in cases:
            with self.subTest(rel=rel, content=content):
                path = self.config / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                modified = path.stat().st_mtime_ns
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    errors = server.validate_changed_files({"changed": [rel]})
                self.assertEqual(errors, [f"{rel}: Invalid LWP cookie jar."])
                self.assertEqual(caught, [])
                self.assertEqual(path.read_bytes(), content)
                self.assertEqual(path.stat().st_mtime_ns, modified)

    def test_other_storage_json_and_yaml_validation_is_preserved(self):
        """Files that are not cookie jars by the iCloud path or a leading header still reject bad JSON and YAML."""
        cases = (
            (".storage/core.config_entries", '{"data": {}}', "{broken"),
            (".storage/icloud/account.session", "{}", "{broken"),
            (".storage/other/account.cookiejar", "{}", "fake-private-cookie-is-not-an-LWP-header\n"),
            (".storage/other/late_header", '{"note": "#LWP-Cookies-2.0"}', "\n" + LWP_COOKIE_JAR),
            ("data.json", '{"valid": true}', "{broken"),
            ("cookies.json", '{"valid": true}', LWP_COOKIE_JAR),
            ("automations.yaml", "automation: !include automations.yaml\n", "automation: [\n"),
            ("scripts.yml", "script: []\n", "script: [\n"),
        )
        for rel, valid, malformed in cases:
            with self.subTest(rel=rel):
                path = self.config / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(valid, encoding="utf-8")
                self.assertEqual(server.validate_changed_files({"changed": [rel]}), [])
                path.write_text(malformed, encoding="utf-8")
                errors = server.validate_changed_files({"changed": [rel]})
                self.assertEqual(len(errors), 1)
                self.assertTrue(errors[0].startswith(f"{rel}: "))
                self.assertNotIn("fake-", errors[0])

    def test_unreadable_storage_file_is_not_taken_for_a_cookie_jar(self):
        """A .storage file that cannot be opened is left to the JSON check, which reports it as before."""
        self.assertFalse(server.is_lwp_cookiejar(".storage/gone", self.config / ".storage" / "gone"))


class FakeResponse:
    """A minimal stand-in for a `requests` response."""

    def __init__(self, status_code=200, payload=None, text=""):
        """Hold the status code, JSON payload, and body text the fake response returns."""
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        """Return the canned payload, or fail like a non-JSON body would."""
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class CheckConfigApiTests(unittest.TestCase):
    """The call to Home Assistant's configuration check endpoint."""

    def setUp(self):
        """Pretend to run inside the add-on with a Supervisor token."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(server, "ha_token", return_value="supervisor-token"))
        self.stack.enter_context(patch.object(server, "ha_token_source", return_value="supervisor"))

    def test_valid_invalid_and_unavailable_results(self):
        """Home Assistant's reply becomes valid, invalid, or unavailable, and anything but valid carries errors."""
        cases = [
            (FakeResponse(200, {"result": "valid", "errors": None, "warnings": None}), ("valid", "", "")),
            (FakeResponse(200, {"result": "invalid", "errors": "Invalid config for 'automation'", "warnings": "deprecated"}),
             ("invalid", "Invalid config for 'automation'", "deprecated")),
            (FakeResponse(200, {"result": "invalid", "errors": None}), ("invalid", "Home Assistant reported an invalid configuration.", "")),
            (FakeResponse(500, text="boom"), ("unavailable", None, "")),
            (FakeResponse(200, None), ("unavailable", None, "")),
        ]
        for response, (result, errors, warnings) in cases:
            with self.subTest(result=result, errors=errors):
                with patch.object(server.requests, "post", return_value=response) as post:
                    outcome = server.check_home_assistant_config()
                self.assertEqual(outcome["result"], result)
                self.assertEqual(outcome["warnings"], warnings)
                if errors is not None:
                    self.assertEqual(outcome["errors"], errors)
                else:
                    self.assertTrue(outcome["errors"])
                self.assertEqual(post.call_args.args[0], "http://supervisor/core/api/config/core/check_config")
                self.assertEqual(post.call_args.kwargs["timeout"], server.CONFIG_CHECK_TIMEOUT)

    def test_connection_failure_and_missing_token(self):
        """A failed connection or a missing token makes the check unavailable instead of raising."""
        with patch.object(server.requests, "post", side_effect=OSError("unreachable")):
            outcome = server.check_home_assistant_config()
        self.assertEqual(outcome["result"], "unavailable")
        self.assertIn("unreachable", outcome["errors"])
        with patch.object(server, "ha_token", return_value=""):
            self.assertEqual(server.check_home_assistant_config()["result"], "unavailable")


class TerminalOutcomeResetTests(unittest.TestCase):
    """Launch failures, cancellations, and new turns never carry the previous turn's check."""

    STALE = {
        "config_check": {"result": "invalid", "errors": "old", "warnings": ""},
        "recovery_files": [{"path": "automations.yaml", "copy": "/old/copy"}],
    }

    def setUp(self):
        """Give the worker one task whose previous turn failed the check."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.tasks, clear=True))
        for name, value in (("active_task_runners", set()), ("running_processes", {})):
            self.stack.enter_context(patch.object(server, name, value))
        self.stack.enter_context(patch.object(server, "task_root", return_value=root / "tasks"))
        self.stack.enter_context(patch.object(server, "TASK_STATE_FILE", root / "index.json"))
        self.stack.enter_context(patch.object(server, "CODEX_HOME", root / "codex"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "write_task_log"))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.events = []
        self.stack.enter_context(patch.object(
            server, "fire_ha_event", side_effect=lambda _event, data: (self.events.append(data) or True, "")))
        self.stack.enter_context(patch.object(server, "start_background_task"))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.CODEX_HOME / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True)
        (session_dir / f"rollout-2026-09-20T01-00-00-{self.session_id}.jsonl").write_text("{}\n")
        response = self.client.post("/tasks", json={"prompt": "Edit the automation"}, headers=self.headers)
        self.task_id = response.json["task_id"]
        server.update_task(self.task_id, status="failed", session_id=self.session_id, summary="Bad edit",
                           completed_at=server.utc_now(), **self.STALE)
        server.active_task_runners.discard(self.task_id)

    def assert_reset(self, record):
        """The record carries an empty check and no recovery files."""
        self.assertEqual(record["config_check"], server.EMPTY_CONFIG_CHECK)
        self.assertEqual(record["recovery_files"], [])

    def test_new_turn_starts_without_the_previous_check(self):
        """A new turn starts with an empty check and no recovery files; the earlier turn keeps its own."""
        response = self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        task = server.tasks[self.task_id]
        self.assert_reset(task)
        self.assert_reset(task["turns"][-1])
        self.assertEqual(task["turns"][0]["config_check"]["result"], "invalid")

    def test_failed_launch_resets_and_reports_the_fields(self):
        """A failed launch clears the check and recovery files on the task, its turn, and the result event."""
        self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        server.tasks[self.task_id].update(self.STALE)
        server.fail_task_launch(self.task_id, RuntimeError("no binary"))
        self.assert_reset(server.tasks[self.task_id])
        self.assert_reset(server.tasks[self.task_id]["turns"][-1])
        self.assert_reset(self.events[-1])

    def test_cancellation_resets_and_reports_the_fields(self):
        """A cancellation clears the check and recovery files on the task, its turn, and the result event."""
        self.client.post(f"/tasks/{self.task_id}/continue", json={"message": "Try again"}, headers=self.headers)
        server.tasks[self.task_id].update(self.STALE)
        ok, _proc, error = server.request_task_cancellation(self.task_id)
        self.assertTrue(ok, error)
        self.assert_reset(server.tasks[self.task_id])
        self.assert_reset(server.tasks[self.task_id]["turns"][-1])
        self.assertTrue(server.publish_cancelled_task_outcome(self.task_id))
        self.assert_reset(self.events[-1])


if __name__ == "__main__":
    unittest.main()
