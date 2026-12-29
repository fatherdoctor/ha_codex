"""More of the page on the Remote Control host's connection: a chat that another client loaded, a chat that nobody has
loaded, no process beside the host, a review's mode, and what makes a restart of the host due. No Codex runs.
"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import codex_host
import remote_host
import test_shared_host as shared  # As a module: its own tests do not run a second time here.

THREAD = shared.THREAD
LOAD = {"cwd": "/share", "sandbox": "read-only", "approvalPolicy": "on-request"}


class OtherClientsThreadTests(shared.SharedHostBase):
    """The thread's state on the host is not the page's doing: another client can have it loaded, or nobody."""

    def test_a_wake_asks_for_the_tool_programs_when_no_notice_comes(self) -> None:
        for status, live in (("connected", True), ("failed", False)):
            with self.subTest(status=status):
                self.setUp()
                peer = self.connect(ready_timeout=5)
                peer.tool_status = status  # The peer sends no startup notice, as for a thread that is loaded already.
                if live:
                    self.assertEqual(self.host.wake("task", dict(LOAD), ["codex_scheduling"]), THREAD)
                else:
                    with self.assertRaises(codex_host.HostError):
                        self.host.wake("task", dict(LOAD), ["codex_scheduling"])
                self.assertEqual(self.host.chat("task").live, live)

    def test_helper_approval_follows_ownership_of_the_spawning_turn(self) -> None:
        for turn_id in (shared.PAGE_TURN, shared.OTHER_TURN):
            with self.subTest(turn_id=turn_id):
                self.setUp()
                peer = self.connect()
                self.host.wake("task", dict(LOAD), [])
                session = shared.RecordingSession()
                self.host.attach("task", session)
                peer.notice("item/completed", {"threadId": THREAD, "turnId": turn_id, "item": {
                    "type": "collabAgentToolCall", "tool": "spawnAgent", "senderThreadId": THREAD,
                    "receiverThreadIds": [shared.CHILD],
                }})
                peer.request("item/commandExecution/requestApproval", {"threadId": shared.CHILD}, request_id=7)
                self.host.host_reports_work()  # The reply follows both messages on the same socket.
                approvals = [message for message in session.received if message.get("id") == 7]
                self.assertEqual(bool(approvals), turn_id == shared.PAGE_TURN)

    def test_the_settings_reach_a_thread_in_every_state(self) -> None:
        update = "thread/settings/update"
        cases = (  # label, the loaded threads, the steps on the thread
            ("another client has it loaded", [THREAD], [update]),
            ("nobody has it loaded", [], ["thread/resume", update, "thread/unsubscribe"]),
        )
        for label, loaded, steps in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                peer.loaded = loaded
                self.assertTrue(self.host.apply_settings(THREAD, shared.READ_ONLY, LOAD))
                sent = [message for message in peer.served if (message.get("params") or {}).get("threadId") == THREAD]
                self.assertEqual([message["method"] for message in sent], steps)
                if not loaded:
                    self.assertEqual(sent[0]["params"], {**LOAD, "threadId": THREAD})

    def test_the_settings_reach_the_host_after_the_line_broke(self) -> None:
        self.connect()
        self.peers[-1].end()
        self.assertTrue(self.host.apply_settings(THREAD, shared.READ_ONLY, LOAD))
        self.assertEqual(len(self.peers), 2, "the update went over a new line")
        self.assertIn("thread/settings/update", [message.get("method") for message in self.peers[-1].served])


class NoSecondProcessTests(unittest.TestCase):
    """With the page on the shared host, a message that cannot start there is refused, never run beside it."""

    def test_a_message_the_shared_host_cannot_take_is_refused(self) -> None:
        cases = (  # label, the host's kind, the line is up, refused
            ("the line stays down", remote_host.SharedHost, False, True),
            ("the chat does not load", remote_host.SharedHost, True, True),
            ("the page's own process is off", codex_host.CodexHost, False, False),
            ("the chat does not load in the page's own process", codex_host.CodexHost, True, False),
        )
        for label, kind, up, refused in cases:
            with self.subTest(label=label):
                host = Mock(spec=kind)
                host.ready_for_message.return_value = up
                if kind is remote_host.SharedHost:
                    host.join.return_value = up
                host.follow.side_effect = codex_host.HostError("the chat did not load")

                def run():
                    return server.run_live_exchange("task", "hi", Path("final.json"), THREAD, {}, {}, [], 1, 1)

                with patch.object(server, "live_codex", host), patch.object(server, "SHARED_JOIN_SECONDS", 0), \
                        patch.object(server, "checkpoint"), patch.object(server, "write_task_log"):
                    if refused:
                        with self.assertRaises(server.LaunchRefused) as caught:
                            run()
                        self.assertEqual(caught.exception.summary, server.SHARED_NOT_READY)
                    else:
                        self.assertIsNone(run(), "a process of its own takes the message")


class ReviewModeTests(unittest.TestCase):
    """A review is a turn too: the chat's choice goes through the settings update before the review starts."""

    def test_the_reviews_mode_goes_through_the_settings_update_before_it_starts(self) -> None:
        cases = (  # label, the host's answer, the review starts
            ("the host acknowledged", True, True),
            ("the host did not acknowledge", False, False),
        )
        for label, acknowledged, starts in cases:
            with self.subTest(label=label):
                host = Mock(spec=remote_host.SharedHost)
                host.wake.return_value = THREAD
                host.restart_due = False
                host.process = object()
                host.apply_settings.return_value = acknowledged
                host.chat.return_value.thread_params = dict(LOAD)
                with patch.object(server, "live_codex", host), \
                        patch.object(server, "turn_command", return_value="review"), \
                        patch.object(server, "live_tool_programs", return_value=[]), \
                        patch.object(server, "task_mode_settings", return_value={
                            "sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"}), \
                        patch.object(server, "read_options", return_value=dict(server.DEFAULT_OPTIONS)):
                    if starts:
                        thread_id, process = server.live_thread("review-task", LOAD)
                        self.assertEqual(thread_id, THREAD)
                        self.assertIs(process, host.process)
                    else:
                        with self.assertRaises(codex_host.HostError) as caught:
                            server.live_thread("review-task", LOAD)
                        self.assertIn("could not be applied", str(caught.exception))
                host.apply_settings.assert_called_once_with(THREAD, shared.READ_ONLY, LOAD)


class DueRestartTests(unittest.TestCase):
    """What the host reads at its start makes a restart due; the restart stays due until nothing works."""

    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.home / "config.toml"
        self.given = {"config": "folders = 1\n", "environment": {"HA_URL": "http://one"}}
        self.sign_in("first", 1)
        self.host = Mock(spec=remote_host.SharedHost)
        self.host.restart_due = False
        self.host.running.return_value = True
        self.enterContext(patch.multiple(
            server, CODEX_HOME=self.home, CODEX_CONFIG_PATH=self.config, live_codex=self.host, host_inputs={},
            shared_handoff="", shared_handoff_error="", active_task_runners=set(), running_processes={},
            taken_back=set(), RESTART_POLL_SECONDS=0.01,
            runtime_config_text=lambda: self.given["config"], remote_host_env=lambda: self.given["environment"]))
        self.supervisor = self.enterContext(patch.object(server, "remote_control_supervisor"))
        self.supervisor.enabled.return_value = True
        self.supervisor.stop_keeping_choice.return_value = {"state": "off"}
        self.enterContext(patch.object(server, "remote_control_refusal", return_value=""))
        self.handoff = self.enterContext(patch.object(server, "begin_shared_handoff"))

    def sign_in(self, account: str, renewal: int) -> None:
        """Save an invented sign-in; renewal counts how often Codex renewed it."""
        (self.home / "auth.json").write_text(json.dumps(
            {"tokens": {"account_id": account}, "last_refresh": renewal}), encoding="utf-8")

    def test_only_what_the_host_reads_at_its_start_makes_a_restart_due(self) -> None:
        cases = (  # label, the change, the restart is due
            ("nothing changed", lambda: None, False),
            ("the page's own instructions", lambda: self.enterContext(
                patch.object(server, "build_page_instructions", return_value="Other words.")), False),
            ("the sign-in was renewed", lambda: self.sign_in("first", 2), False),
            ("another account signed in", lambda: self.sign_in("second", 1), True),
            ("the rendered config", lambda: self.given.update(config="folders = 2\n"), True),
            ("the environment", lambda: self.given.update(environment={"HA_URL": "http://two"}), True),
            ("the state of the connection", lambda: setattr(self.host, "restart_due", True), True),
        )
        for label, change, due in cases:
            with self.subTest(label=label), patch.object(server, "await_host_restart"):
                server.shared_handoff = ""
                server.write_host_inputs()
                change()
                server.check_host_restart()
                self.assertEqual(server.shared_handoff, "restarting" if due else "")

    def test_a_due_restart_waits_for_the_work_and_starts_the_host_on_the_new_config(self) -> None:
        server.write_host_inputs()
        self.given["config"] = "folders = 2\n"
        self.host.host_reports_work.side_effect = [True, True, False]
        read = []
        self.supervisor.resume.side_effect = lambda: read.append(self.config.read_text(encoding="utf-8"))
        server.check_host_restart()
        deadline = time.monotonic() + 5
        while not self.handoff.called and time.monotonic() < deadline:
            time.sleep(0.01)
        self.handoff.assert_called_once_with(restart=True)
        self.assertEqual(self.host.host_reports_work.call_count, 3)
        self.supervisor.stop_keeping_choice.assert_called_once_with()
        self.assertEqual(read, ["folders = 2\n"], "the config was written before the host started")

    def test_taking_full_access_away_waits_for_no_work(self) -> None:
        self.host.host_reports_work.return_value = True
        server.active_task_runners.add("task")
        server.restart_remote_control(now=True)
        self.supervisor.stop_keeping_choice.assert_called_once_with()
        self.supervisor.resume.assert_called_once_with()

    def test_a_handoff_that_did_not_finish_is_tried_again(self) -> None:
        cases = (  # label, handoff, host's state, allowed, the host starts, the handoff starts, another try is planned
            ("the host is ready", "retry", "ready", True, False, True, False),
            ("the host is in error", "retry", "error", True, True, True, False),
            ("Remote Control may not run now", "retry", "ready", False, False, False, True),
            ("a stop came meanwhile", "stopping", "ready", True, False, False, False),
        )
        for label, handoff, state, allowed, *expected in cases:
            with self.subTest(label=label), patch.object(server, "schedule_shared_retry") as planned, \
                    patch.object(server, "remote_control_allowed", return_value=allowed):
                self.supervisor.reset_mock()
                self.handoff.reset_mock()
                self.supervisor.snapshot.return_value = {"state": state}
                server.shared_handoff = handoff
                server.retry_shared_handoff()
                self.assertEqual([self.supervisor.resume.called, self.handoff.called, planned.called], expected)


if __name__ == "__main__":
    unittest.main()
