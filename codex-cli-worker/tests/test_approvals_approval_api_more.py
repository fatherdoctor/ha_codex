"""The saved Home Assistant value that stays out of the log, and the notification that a task waits for a decision.

Both classes moved here from test_approvals_approval_api.py, which other tests import for its endpoint and its
worker run. That file keeps every name it hands out, so nothing an importer of it has lost.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# The name of the optional Home Assistant setting, as the app's own saved options write it. It moved with the
# tests below, the only ones that read it.
OPTION = "HA_TOKEN"


class SavedValueTests(unittest.TestCase):
    """The app's saved options stay out of the log and out of files that a chat's commands can read."""

    def setUp(self):
        """Save options with a stand-in value in a temporary data folder."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.options = self.data / "options.json"
        self.value = "x" * 40
        self.options.write_text(json.dumps({OPTION: self.value}), encoding="utf-8")
        saved = patch.object(server.paths, "options_path", self.options)
        saved.start()
        self.addCleanup(saved.stop)

    def test_the_log_hides_the_saved_home_assistant_value(self):
        """The task log hides the optional Home Assistant value and the worker's own one, with no label near them."""
        own = "y" * 40
        with patch.object(server, "api_token", return_value=own), \
                patch.object(server.store, "task_dir", return_value=self.data / "task"):
            server.write_task_log("task", "stderr", f"sent {self.value} and {own} here")
        logs = [path.read_text(encoding="utf-8") for path in self.data.rglob("codex.log")]
        self.assertEqual(len(logs), 1)
        self.assertIn("sent [redacted] and [redacted] here", logs[0])

    def test_options_are_written_through_a_hidden_folder(self):
        """The new options never have another name outside a folder that codex-bwrap hides, also when the write fails."""
        wrapper = (Path(server.__file__).parent / "codex-bwrap").read_text(encoding="utf-8")
        hidden = wrapper.split('HIDDEN_DIRS="', 1)[1].split('"', 1)[0].split()
        before = self.options.read_text(encoding="utf-8")
        real_dump, seen = json.dump, []

        def dump(value, handle, **kwargs):
            """Note the files that exist during the write, then write."""
            real_dump(value, handle, **kwargs)
            handle.flush()
            seen.extend(path for path in self.data.rglob("*") if path.is_file() and path != self.options)

        def full(value, handle, **kwargs):
            """Fail after a part of the text was written, as on a full disk."""
            dump(value, handle, **kwargs)
            raise OSError("no space")

        for writer, fails in ((full, True), (dump, False)):
            with self.subTest(fails=fails), patch.object(server.json, "dump", side_effect=writer):
                seen.clear()
                if fails:
                    with self.assertRaises(OSError):
                        server.write_local_option("remote_control_name", "Porch")
                    self.assertEqual(self.options.read_text(encoding="utf-8"), before)
                else:
                    server.write_local_option("remote_control_name", "Porch")
                    self.assertEqual(json.loads(self.options.read_text(encoding="utf-8")),
                                     {OPTION: self.value, "remote_control_name": "Porch"})
                self.assertTrue(seen)
                for path in seen:
                    self.assertIn(f"/data/{path.relative_to(self.data).parent}", hidden)
                self.assertEqual([path for path in self.data.rglob("*") if path.is_file()], [self.options])
                self.assertEqual(self.options.stat().st_dev, (self.data / "github").stat().st_dev)


class PermissionNotificationTests(unittest.TestCase):
    """The notification that tells the user a task waits for a permission decision."""

    def test_notification_points_to_the_chat_and_leaves_out_the_action(self):
        """The text names the kind of request and its reason, never the command or the diff."""
        waiting = threading.Event()
        with patch.object(server, "notify") as notify:
            server.notify_permission("task-1", {"kind": "command", "reason": "Read  sensor\nhistory",
                                                "command": "curl https://example.test"}, waiting)
            server.notify_permission("task-1", {"kind": "file_change", "reason": "",
                                                "changes": [{"path": "/other/a.yaml", "diff": "+name: After"}]}, waiting)
            server.notify_permission("task-1", {"kind": "command", "reason": "Why? " + "x" * 500}, waiting)
            server.notify_permission("task-1", {"kind": "tool", "reason": "",
                                                "arguments": '{"service": "light.turn_off"}'}, waiting)
        first, second, third, fourth = [call.args for call in notify.call_args_list]
        self.assertEqual(first, ("Codex needs permission",
                                 "Codex is waiting for your decision on a command. Reason: Read sensor history. "
                                 "Open the Codex chat to review it. Task: task-1"))
        self.assertEqual(second[1], "Codex is waiting for your decision on a file change. "
                                    "Open the Codex chat to review it. Task: task-1")
        self.assertIn("x… Open the Codex chat", third[1])
        self.assertLess(len(third[1]), server.PERMISSION_REASON_MAX + 120)
        self.assertEqual(fourth[1], "Codex is waiting for your decision on a tool request. "
                                    "Open the Codex chat to review it. Task: task-1")

    def test_notification_does_not_hold_up_the_caller(self):
        """Requests are saved under the worker lock, so sending must not wait for Home Assistant there."""
        release, sent = threading.Event(), threading.Event()

        def slow(*_args):
            """Stand in for a Home Assistant that answers late."""
            release.wait(5)
            sent.set()

        record, withdrawn = {"kind": "command", "reason": "Read history"}, threading.Event()
        with patch.object(server, "notify_permission", side_effect=slow) as notice:
            with server.state.lock:
                server.notify_permission_async("task-1", record, withdrawn)
            self.assertFalse(sent.is_set())
            release.set()
            self.assertTrue(sent.wait(5))
        notice.assert_called_once_with("task-1", record, withdrawn)

    def test_result_notification_waits_for_an_alert_that_is_being_delivered(self):
        """A slow alert and the result that follows it reach Home Assistant in that order, not reversed."""
        entered, release = threading.Event(), threading.Event()
        delivered = []

        def deliver(_service, data):
            """Hold the alert inside its delivery, as a slow Home Assistant would."""
            if data["title"] == "Codex needs permission":
                entered.set()
                release.wait(5)
            delivered.append(data["title"])
            return True, "ok"

        with patch.object(server, "call_ha_service", side_effect=deliver), patch.object(server, "read_options", return_value={}):
            alert = threading.Thread(target=server.notify_permission,
                                     args=("task-1", {"kind": "command", "reason": "Read history"}, threading.Event()))
            alert.start()
            self.assertTrue(entered.wait(5))
            result = threading.Thread(target=server.notify, args=("Codex task completed", "History read Task: task-1"))
            result.start()
            result.join(0.3)
            self.assertTrue(result.is_alive())
            self.assertEqual(delivered, [])
            release.set()
            alert.join(5)
            result.join(5)
        self.assertEqual(delivered, ["Codex needs permission", "Codex task completed"])

    def test_alert_is_not_retried_once_the_request_was_answered(self):
        """A notify service that fails slowly must not make the persistent alert appear after the answer."""
        withdrawn = threading.Event()
        attempts = []

        def deliver(service, _data):
            """Fail the configured service, with the user answering in the chat meanwhile."""
            attempts.append(service)
            withdrawn.set()
            return False, "timed out"

        with (patch.object(server, "call_ha_service", side_effect=deliver),
              patch.object(server, "read_options", return_value={"notify_service": "notify.mobile_app_phone"})):
            server.notify_permission("task-1", {"kind": "command", "reason": "Read history"}, withdrawn)
            self.assertEqual(attempts, ["notify.mobile_app_phone"])
            # An ordinary notification still falls back to the persistent one.
            server.notify("Codex task completed", "History read Task: task-1")
        self.assertEqual(attempts, ["notify.mobile_app_phone", "notify.mobile_app_phone", "persistent_notification.create"])
