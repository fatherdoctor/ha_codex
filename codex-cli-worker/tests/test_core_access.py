"""Core IP-ban detection, state persistence, notifications and /status output (core_access.py)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import threading
import time
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from test_server import server
import core_access

CORE_URL = "http://homeassistant:8123"
APP_IP = "192.0.2.10"
OTHER_IP = "198.51.100.20"
STAMP = "2026-12-23T00:00:00+00:00"


class CoreAccessStateTests(unittest.TestCase):
    """State transitions, readers, YAML validation, persistence and post-exchange trigger."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state_file = self.root / core_access.STATE_FILE
        session = patch.object(core_access.ha_client, "ws", return_value=[[]])
        self.session = session.start()
        self.addCleanup(session.stop)

    def make_tracker(self, probe, supervisor, bans, *, create=None, dismiss=None):
        return core_access.CoreAccess(
            self.state_file,
            probe=probe,
            read_supervisor=supervisor,
            read_bans=bans,
            create_notification=create or Mock(),
            dismiss_notification=dismiss or Mock(),
            now=lambda: STAMP,
        )

    def test_state_table(self):
        value = "synthetic-supervisor"
        cases = (
            ("banned", CORE_URL, value, (403, APP_IP), APP_IP, True, "banned", APP_IP, True),
            ("restart needed", CORE_URL, value, (403, APP_IP), APP_IP, False, "restart_needed", APP_IP, False),
            ("invalid yaml stays unknown", CORE_URL, value, (403, APP_IP), APP_IP, None, "unknown", APP_IP, True),
            ("address differs", CORE_URL, value, (403, APP_IP), OTHER_IP, True, "unknown", None, False),
            ("missing socket ip", CORE_URL, value, (403, None), APP_IP, True, "unknown", None, False),
            ("missing supervisor ip", CORE_URL, value, (403, APP_IP), None, True, "unknown", None, False),
            ("no supervisor credential still warns", CORE_URL, "", (403, APP_IP), APP_IP, True, "unknown", None, False),
            ("clear on 200", CORE_URL, value, (200, APP_IP), APP_IP, True, "clear", None, False),
            ("no core url sends nothing", None, value, (403, APP_IP), APP_IP, True, "clear", None, False),
        )
        for label, url, credential, probed, sup_ip, listed, expected, exp_addr, has_addr_in_steps in cases:
            with self.subTest(label):
                if self.state_file.exists():
                    self.state_file.unlink()
                probe = Mock(return_value=probed)
                supervisor = Mock(return_value=sup_ip)
                bans = Mock(return_value=listed)
                tracker = self.make_tracker(probe, supervisor, bans)
                snap = tracker.check(url, credential)
                self.assertEqual(snap["state"], expected)
                self.assertEqual(snap["address"], exp_addr)
                if expected == "clear":
                    self.assertEqual((snap["message"], snap["steps"], snap["since"]), ("", "", None))
                else:
                    self.assertTrue(snap["message"])
                    self.assertTrue(snap["steps"])
                    self.assertEqual(snap["since"], STAMP)
                    if has_addr_in_steps:
                        self.assertIn(APP_IP, snap["steps"])
                    else:
                        self.assertNotIn(APP_IP, snap["steps"])
                if not url:
                    probe.assert_not_called()
                    supervisor.assert_not_called()
                    bans.assert_not_called()
                if not credential:
                    supervisor.assert_not_called()

    def test_counted_sign_ins_table(self):
        value = "synthetic-supervisor"

        def entry(address, notification_id="http-login"):
            return {
                "created_at": STAMP,
                "message": "Login attempt or request with invalid authentication from "
                           f"synthetic-host ({address}). See the log for details.",
                "notification_id": notification_id,
                "title": "Login attempt failed",
            }

        ours = entry(APP_IP)
        # label, credential, probe status, session answer or error, state, sessions opened, log lines
        cases = (
            ("our address", value, 200, [[entry(OTHER_IP, "other"), ours]], "counted", 1, 0),
            ("untitled notification", value, 200,
             [[{**entry(OTHER_IP, "other"), "title": None}, ours]], "counted", 1, 0),
            ("another address", value, 200, [[entry(OTHER_IP)]], "clear", 1, 0),
            ("longer address", value, 200, [[entry(APP_IP + "0")]], "clear", 1, 0),
            ("another id", value, 200, [[entry(APP_IP, "ip-ban")]], "clear", 1, 0),
            ("empty answer", value, 200, [[]], "clear", 1, 0),
            ("unknown shape", value, 200, [{"synthetic-text": ours}], "clear", 1, 1),
            ("missing fields", value, 200, [[{
                "message": ours["message"], "notification_id": "http-login",
            }]], "clear", 1, 1),
            ("unknown message shape", value, 200, [[{**ours, "message": ["synthetic-text"]}]], "clear", 1, 1),
            ("session raises", value, 200, OSError("synthetic-text"), "clear", 1, 1),
            ("blocked", value, 403, [[ours]], "banned", 0, 0),
            ("no supervisor credential", "", 200, [[ours]], "clear", 0, 0),
        )
        for label, credential, status, answer, expected, sessions, log_lines in cases:
            with self.subTest(label):
                self.state_file.unlink(missing_ok=True)
                self.session.reset_mock()
                self.session.side_effect = [answer]
                create = Mock()
                tracker = self.make_tracker(
                    Mock(return_value=(status, APP_IP)), Mock(return_value=APP_IP), Mock(return_value=True),
                    create=create,
                )
                with contextlib.redirect_stdout(io.StringIO()) as log:
                    snap = tracker.check(CORE_URL, credential)
                self.assertEqual(snap["state"], expected)
                self.assertEqual(self.session.call_count, sessions)
                self.assertEqual(len(log.getvalue().splitlines()), log_lines)
                self.assertNotIn("synthetic-text", log.getvalue())
                if expected == "counted":
                    self.session.assert_called_once_with(
                        credential, [{"type": "persistent_notification/get"}],
                        core_access.ha_client.WsLimits(
                            timeout=5, deadline=5, max_frame_bytes=256 * 1024, max_frames=3,
                        ),
                    )
                    self.assertTrue(snap["message"])
                    self.assertEqual((snap["steps"], snap["address"]), ("", APP_IP))
                    create.assert_called_once()
                    self.assertIn(snap["message"], create.call_args.args[1])
                    self.session.side_effect = [answer, [[]]]
                    self.assertEqual(tracker.check(CORE_URL, credential)["state"], "counted")
                    self.assertEqual(tracker.check(CORE_URL, credential)["state"], "clear")

    def test_no_answer_and_raising_readers_never_raise(self):
        value = "synthetic-supervisor"
        tracker = self.make_tracker(Mock(return_value=(403, APP_IP)), Mock(return_value=APP_IP), Mock(return_value=True))
        self.assertEqual(tracker.check(CORE_URL, value)["state"], "banned")

        # No answer (None, None) leaves the prior state untouched.
        tracker._probe = Mock(return_value=(None, None))
        self.assertEqual(tracker.check(CORE_URL, value)["state"], "banned")

        # Raising probe leaves the prior state untouched and never raises.
        tracker._probe = Mock(side_effect=OSError("synthetic"))
        self.assertEqual(tracker.check(CORE_URL, value)["state"], "banned")

        # Raising Supervisor reader yields unknown without raising.
        tracker._probe = Mock(return_value=(403, APP_IP))
        tracker._read_supervisor = Mock(side_effect=RuntimeError("synthetic"))
        snap = tracker.check(CORE_URL, value)
        self.assertEqual(snap["state"], "unknown")
        self.assertIsNone(snap["address"])

        # Raising bans reader yields unknown (never restart_needed) without raising.
        tracker._read_supervisor = Mock(return_value=APP_IP)
        tracker._read_bans = Mock(side_effect=OSError("synthetic"))
        snap = tracker.check(CORE_URL, value)
        self.assertEqual(snap["state"], "unknown")
        self.assertEqual(snap["address"], APP_IP)

    def test_ip_bans_file_uses_config_root_and_refuses_invalid_files(self):
        cases = (
            ("absent", None, False),
            ("entry present", f"{APP_IP}:\n  banned_at: '2026-12-23T00:00:00Z'\n", True),
            ("other entry only", f"{OTHER_IP}:\n  banned_at: '2026-12-23T00:00:00Z'\n", False),
            ("empty file", "", False),
            ("null document", "null\n", None),
            ("malformed yaml", ":\n  - [\n", None),
            ("list not mapping", f"- {APP_IP}\n", None),
            ("oversized", "a" * (core_access.IP_BANS_MAX_BYTES + 1), None),
        )
        for label, content, expected in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                cfg = Path(folder)
                if content is not None:
                    (cfg / core_access.IP_BANS_FILE).write_text(content, encoding="utf-8")
                with patch.object(core_access, "CONFIG_ROOT", cfg):
                    self.assertIs(core_access.read_ip_bans(APP_IP), expected)

        with self.subTest("symlink"), tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            target = cfg / "real.yaml"
            target.write_text(f"{APP_IP}: {{}}\n", encoding="utf-8")
            (cfg / core_access.IP_BANS_FILE).symlink_to(target)
            with patch.object(core_access, "CONFIG_ROOT", cfg):
                self.assertIsNone(core_access.read_ip_bans(APP_IP))

        with self.subTest("unreadable"), tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            (cfg / core_access.IP_BANS_FILE).write_text(f"{APP_IP}: {{}}\n", encoding="utf-8")
            with patch.object(core_access, "CONFIG_ROOT", cfg), \
                 patch.object(core_access.os, "open", side_effect=PermissionError("synthetic")):
                self.assertIsNone(core_access.read_ip_bans(APP_IP))

        with self.subTest("hard link"), tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            target = cfg / "other.yaml"
            target.write_text("{}\n", encoding="utf-8")
            os.link(target, cfg / core_access.IP_BANS_FILE)
            with patch.object(core_access, "CONFIG_ROOT", cfg):
                self.assertIsNone(core_access.read_ip_bans(APP_IP))

    def test_confirmed_block_survives_slow_enrichment(self):
        release = threading.Event()
        notified = threading.Event()
        self.addCleanup(release.set)

        def read_supervisor(_):
            release.wait(2)
            return None

        tracker = self.make_tracker(
            Mock(return_value=(403, APP_IP)), read_supervisor, Mock(),
            create=lambda *_: notified.set(),
        )
        with patch.object(core_access, "CHECK_TIMEOUT", 0.05):
            tracker.check(CORE_URL, "value")
            release.set()
            self.assertTrue(notified.wait(1))
            self.assertEqual(tracker.snapshot()["state"], "unknown")

    def test_probe_ignores_redirect_without_reading_body(self):
        response = requests.Response()
        response.status_code = 302
        response.headers["Location"] = "/elsewhere"
        response.raw = Mock()
        response.raw._original_response = None
        response.raw.stream.return_value = iter([b"x" * (64 * 1024 + 1)])
        with patch.object(requests.adapters.HTTPAdapter, "send", return_value=response) as send:
            self.assertEqual(core_access.probe_manifest(CORE_URL), (None, None))
        send.assert_called_once()
        response.raw.stream.assert_not_called()

    def test_malformed_saved_state_does_not_prevent_startup(self):
        self.state_file.write_text('{"state": []}', encoding="utf-8")
        self.assertEqual(self.make_tracker(Mock(), Mock(), Mock()).snapshot()["state"], "clear")

    def test_deadline_and_overlapping_checks(self):
        entered = threading.Event()
        release = threading.Event()
        calls = Mock()

        def slow_probe(url):
            calls(url)
            entered.set()
            release.wait(2)
            return 403, APP_IP

        tracker = self.make_tracker(slow_probe, Mock(return_value=APP_IP), Mock(return_value=True))
        self.addCleanup(release.set)
        with patch.object(core_access, "CHECK_TIMEOUT", 0.05):
            started = time.monotonic()
            self.assertEqual(tracker.check(CORE_URL, "value")["state"], "clear")
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertTrue(entered.is_set())
            self.assertEqual(tracker.check(CORE_URL, "value")["state"], "clear")
            calls.assert_called_once()
            release.set()
            for _ in range(100):
                with tracker.lock:
                    if not tracker._inflight:
                        break
                time.sleep(0.005)
            self.assertEqual(tracker.snapshot()["state"], "clear")
            self.assertFalse(self.state_file.exists())

    def test_fifo_ban_file_does_not_block(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            os.mkfifo(cfg / core_access.IP_BANS_FILE)
            with patch.object(core_access, "CONFIG_ROOT", cfg):
                self.assertIsNone(core_access.read_ip_bans(APP_IP))

    def test_kept_file_persists_state_without_credentials(self):
        value = secrets.token_hex(16)
        digest = hashlib.sha256(value.encode()).hexdigest()
        tracker = self.make_tracker(Mock(return_value=(403, APP_IP)), Mock(return_value=APP_IP), Mock(return_value=True))
        tracker.check(CORE_URL, value)
        raw = self.state_file.read_text(encoding="utf-8")
        self.assertNotIn(value, raw)
        self.assertNotIn(digest, raw)
        saved = json.loads(raw)
        self.assertEqual(saved, {"state": "banned", "address": APP_IP, "since": STAMP})
        reloaded = self.make_tracker(Mock(), Mock(), Mock())
        self.assertEqual(reloaded.snapshot()["state"], "banned")
        self.assertEqual(reloaded.snapshot()["address"], APP_IP)
        self.assertEqual(reloaded.snapshot()["since"], STAMP)

    def test_post_exchange_check_runs_only_for_http_401_or_403_command_output(self):
        cases = (
            ("http 403 stdout", "HTTP/1.1 403 Forbidden\n403: Forbidden", True),
            ("http 401 stdout", "HTTP/1.1 401 Unauthorized", True),
            ("curl write-out", "HTTP: 403", True),
            ("labeled status", "HTTP status code: 401", True),
            ("successful write-out", "HTTP: 200", False),
            ("requests HTTP error", "403 Client Error: Forbidden for url: http://homeassistant:8123/api/", True),
            ("normal output", "HTTP/1.1 200 OK\nstate: on", False),
        )
        for label, output, should_check in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                task_id = "core-access-task"
                root = Path(folder)

                def fake_run_task(tid, prompt, session_id, reply):
                    server.start_activity(tid, "turn-1")
                    server.record_activity_event(tid, {
                        "type": "item.completed",
                        "item": {
                            "id": "cmd-1",
                            "type": "command_execution",
                            "command": "curl http://homeassistant:8123/api/states",
                            "aggregated_output": output,
                            "exit_code": 0,
                            "status": "completed",
                        },
                    })

                with patch.object(server, "run_task", side_effect=fake_run_task), \
                     patch.object(server, "check_core_access") as check, \
                     patch.object(server, "task_root", return_value=root), \
                     patch.object(server, "record_diagnostic"), \
                     patch.object(server, "start_next_queued"), \
                     patch.object(server, "cleanup_backups"):
                    server._run_background_task(task_id, "Check HA", None, None)
                if should_check:
                    check.assert_called_once_with()
                else:
                    check.assert_not_called()


class CoreAccessNoticeAndStatusTests(unittest.TestCase):
    """Home Assistant persistent notifications on state transitions and /status payload."""

    def test_notification_transitions_table(self):
        value = "synthetic-supervisor"
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(core_access.ha_client, "ws", return_value=[[]]):
            state_file = Path(folder) / core_access.STATE_FILE
            create = Mock()
            dismiss = Mock()
            probe = Mock()
            supervisor = Mock(return_value=APP_IP)
            bans = Mock()
            tracker = core_access.CoreAccess(
                state_file,
                probe=probe,
                read_supervisor=supervisor,
                read_bans=bans,
                create_notification=create,
                dismiss_notification=dismiss,
                now=lambda: STAMP,
            )
            steps = (
                ("clear to banned notifies once", (403, APP_IP), True, 1, 0),
                ("second banned check does not repeat", (403, APP_IP), True, 1, 0),
                ("banned to restart_needed updates notice", (403, APP_IP), False, 2, 0),
                ("restart_needed to clear dismisses notice", (200, APP_IP), False, 2, 1),
                ("second clear check does not dismiss again", (200, APP_IP), False, 2, 1),
            )
            for label, probed, listed, expected_creates, expected_dismisses in steps:
                with self.subTest(label):
                    probe.return_value = probed
                    bans.return_value = listed
                    tracker.check(CORE_URL, value)
                    self.assertEqual(create.call_count, expected_creates)
                    self.assertEqual(dismiss.call_count, expected_dismisses)
            self.assertEqual(create.call_args_list[0].args[2], core_access.NOTIFICATION_ID)
            self.assertIn(APP_IP, create.call_args_list[0].args[1])
            dismiss.assert_called_once_with(core_access.NOTIFICATION_ID)

    def test_codex_is_told_while_the_state_is_not_clear(self):
        revisions = {}
        with tempfile.TemporaryDirectory() as folder:
            tracker = core_access.CoreAccess(Path(folder) / core_access.STATE_FILE)
            with patch.object(server, "core_access", tracker), \
                 patch.object(server, "read_options", return_value={}), \
                 patch.dict(server.exchange_info_cache, clear=True):
                for state in ("clear", "counted", "counted", "banned", "restart_needed", "unknown", "clear"):
                    with self.subTest(state):
                        tracker.state = state
                        details = server.cached_exchange_info("synthetic-chat", None)
                        if state == "clear":
                            self.assertNotIn("home_assistant_block", details.info)
                        else:
                            self.assertIn(core_access.describe(state, None)[0], details.info["home_assistant_block"])
                        self.assertEqual(revisions.setdefault(state, details.revision), details.revision)
        self.assertEqual(len(set(revisions.values())), 5)

    def test_status_endpoint_includes_core_access(self):
        worker_val = secrets.token_hex(12)
        with tempfile.TemporaryDirectory() as folder:
            tracker = core_access.CoreAccess(
                Path(folder) / core_access.STATE_FILE,
                probe=Mock(return_value=(403, APP_IP)),
                read_supervisor=Mock(return_value=APP_IP),
                read_bans=Mock(return_value=True),
                create_notification=Mock(),
                dismiss_notification=Mock(),
                now=lambda: STAMP,
            )
            client = server.app.test_client()
            with patch.object(server, "core_access", tracker), \
                 patch.object(server, "api_token", return_value=worker_val), \
                 patch.object(server, "refresh_usage_status_async"), \
                 patch.object(server, "codex_login_status", return_value={"status_ok": True, "message": "ok"}), \
                 patch.object(server, "integration_status", return_value={"state": "ok", "version": "0.6.0", "minimum_version": "0.6.0"}), \
                 patch.object(server, "remote_control_summary", return_value={}), \
                 patch.object(server, "full_access_payload", return_value={"enabled": False}):
                auth_header = {"Authorization": f"Bearer {worker_val}"}
                first = client.get("/status", headers=auth_header)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.get_json()["core_access"], {
                    "state": "clear", "message": "", "steps": "", "address": None, "since": None,
                })
                tracker.check(CORE_URL, "synthetic-supervisor")
                second = client.get("/status", headers=auth_header)
                self.assertEqual(second.status_code, 200)
                payload = second.get_json()["core_access"]
                self.assertEqual(payload["state"], "banned")
                self.assertEqual(payload["address"], APP_IP)
                self.assertEqual(payload["since"], STAMP)
                self.assertTrue(payload["message"])
                self.assertIn(APP_IP, payload["steps"])


if __name__ == "__main__":
    unittest.main()
