"""More of the page on the Remote Control host's connection: a chat that another client loaded, a chat that nobody has
loaded, a due restart, another client's turn, changed rules, Turn on, no process beside the host, and a review's mode.
No Codex runs.
"""
from __future__ import annotations

import json
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import codex_host
import remote_host
import tool_threads
import worker_constants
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
                    self.assertEqual(sent[0]["params"], {**LOAD, "threadId": THREAD, "excludeTurns": True})

    def test_the_settings_reach_the_host_after_the_line_broke(self) -> None:
        self.connect()
        self.peers[-1].end()
        self.assertTrue(self.host.apply_settings(THREAD, shared.READ_ONLY, LOAD))
        self.assertEqual(len(self.peers), 2, "the update went over a new line")
        self.assertIn("thread/settings/update", [message.get("method") for message in self.peers[-1].served])


class DueRestartOutlivesTheLineTests(shared.SharedHostBase):
    """Only a restart of the host settles what is due: a new line to the same host does not."""

    def test_a_due_restart_outlives_the_line(self) -> None:
        cases = (  # label, how the line ends, the page joins again by itself
            ("the line broke", lambda: self.peers[-1].end(), True),
            ("the page's side was taken", lambda: self.host.stop("fixture"), False),
        )
        for label, end, joins in cases:
            with self.subTest(label=label):
                self.setUp()
                self.connect()
                self.host.request_restart("fixture")
                end()
                deadline = time.monotonic() + 5
                while joins and len(self.peers) < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(self.peers), 2 if joins else 1)
                self.assertFalse(self.host.ready_for_message(), "no message starts, with a line or without one")
                self.assertTrue(self.host.join(), "the line itself comes back")
                self.assertEqual((self.host.restart_due, self.host.ready_for_message()), (True, False))

    def test_a_join_is_not_tried_again_after_a_wanted_leave(self) -> None:
        attempts = []

        def connector(_path: Path) -> remote_host.HostLine:
            attempts.append(1)
            self.host.close_line()
            raise OSError("no socket")

        self.hosts.append(shared.build_host(connector))
        self.assertFalse(self.host.join())
        self.assertEqual(len(attempts), 1)


class StartingSession(shared.RecordingSession):
    """A session whose turn has no name until the reply to its start arrives."""

    def __init__(self) -> None:
        super().__init__(turn_id="")

    def owns_request(self, request_id) -> bool:
        return request_id == "start"

    def receive(self, message: dict) -> None:
        super().receive(message)
        if message.get("id") == "start":
            self.turn_id = shared.PAGE_TURN


class TurnNoticeTests(shared.SharedHostBase):
    """What the page knows of its own turn changes only with the notices of that turn."""

    def turn_notice(self, method: str, turn_id: str) -> None:
        """Send a turn notice of the chat's thread and wait until the page has read it."""
        self.peers[-1].notice(method, {"threadId": THREAD, "turn": {"id": turn_id, "status": "completed"}})
        self.host.host_reports_work()  # Its replies follow the notice on the same socket.

    def test_another_clients_turn_does_not_change_the_pages_own(self) -> None:
        cases = (  # label, the page's session, whose turn, the page follows the turn
            ("the page's own turn", shared.RecordingSession(), shared.PAGE_TURN, True),
            ("another turn while the page's session is attached", shared.RecordingSession(), shared.OTHER_TURN, False),
            ("unidentified turn while a page session is attached", shared.RecordingSession(), "", False),
            ("another turn while no page session is attached", None, shared.OTHER_TURN, True),
        )
        for label, session, turn_id, follows in cases:
            with self.subTest(label=label):
                self.setUp()
                self.connect()
                self.host.wake("task", dict(LOAD), [])
                chat = self.host.chat("task")
                if session is not None:
                    self.host.attach("task", session)
                self.turn_notice("turn/started", turn_id)
                self.assertEqual(chat.turn_running, follows)
                chat.turn_running = True
                self.turn_notice("turn/completed", turn_id)
                self.assertEqual((chat.turn_running, chat.turn_done.is_set()), (not follows, follows))

    def test_a_notice_before_the_start_reply_counts_once_the_turn_has_its_name(self) -> None:
        peer = self.connect()
        self.host.wake("task", dict(LOAD), [])
        self.host.attach("task", StartingSession())
        self.turn_notice("turn/started", shared.PAGE_TURN)
        self.assertFalse(self.host.chat("task").turn_running, "nobody knows yet whose turn this is")
        peer.reply("start", {"turn": {"id": shared.PAGE_TURN}})
        self.host.host_reports_work()
        self.assertTrue(self.host.chat("task").turn_running)


class NewRulesTests(shared.SharedHostBase):
    """A live chat loads a changed working folder or changed page instructions at its next message."""

    def message(self, changed: dict) -> list[str]:
        """Prepare the chat's thread for a message as the worker does; return the load steps the host saw."""
        served = self.peers[-1].served
        before = len(served)
        server.live_thread("task", {**LOAD, **changed, "threadId": THREAD}, host=self.host)
        return [message["method"] for message in served[before:]
                if message.get("method") in ("thread/unsubscribe", "thread/resume")]

    def test_the_next_message_loads_the_new_rules(self) -> None:
        reload = ["thread/unsubscribe", "thread/resume"]
        self.enterContext(patch.object(server, "live_tool_programs", return_value=[]))
        self.enterContext(patch.object(server, "turn_command", return_value=None))
        self.enterContext(patch.object(remote_host, "UNLOAD_SECONDS", 0))
        cases = (  # label, what changed, another client holds the thread, the steps of three messages, log lines
            ("nothing changed", {}, False, [[], [], []], 0),
            ("only the mode changed", {"sandbox": "workspace-write"}, False, [[], [], []], 0),
            ("the working folder", {"cwd": "/media"}, False, [reload, [], []], 0),
            ("the page instructions", {"developerInstructions": "Other words."}, False, [reload, [], []], 0),
            # The other client lets go after the second message: the third one loads the new rules.
            ("another client holds the thread", {"cwd": "/media"}, True, [reload, reload, reload], 1),
        )
        for label, changed, held, steps, lines in cases:
            with self.subTest(label=label):
                self.setUp()
                logged: list[str] = []
                peer = self.connect(log=logged.append)
                self.host.wake("task", dict(LOAD), [])
                peer.loaded = [THREAD] if held else []
                seen = [self.message(changed), self.message(changed)]
                peer.loaded = []
                seen.append(self.message(changed))
                self.assertEqual(seen, steps)
                self.assertEqual(self.message(changed), [], "the chat runs on the new rules now")
                self.assertEqual(len([line for line in logged if "another client" in line]), lines)

    def test_a_load_waits_for_a_thread_that_is_just_unloading(self) -> None:
        peer = self.connect()
        self.host.wake("task", dict(LOAD), [])
        self.host.pause("task")
        answer, refusals = peer._answer, [1, 2]

        def closing(message: dict) -> None:
            if message.get("method") == "thread/resume" and refusals:
                refusals.pop()
                peer.reply(message["id"], error={"code": -32600, "message": (
                    f"thread {THREAD} is closing; retry thread/resume after the thread is closed")})
            else:
                answer(message)

        peer._answer = closing
        self.assertEqual(self.host.wake("task", dict(LOAD), []), THREAD)
        self.assertEqual(refusals, [])

    def test_the_host_unloads_a_chat_as_soon_as_every_client_let_go(self) -> None:
        self.assertEqual(tomllib.loads(server.runtime_config_text())["thread_unload_delay_secs"], 0)


class TurnOnTests(unittest.TestCase):
    """Turn on brings the page to the shared host, also when Remote Control was saved as on already."""

    def test_turn_on_hands_the_page_over_unless_it_is_on_the_shared_host(self) -> None:
        cases = (  # label, on before, the page's host, the live chats are released, the handoff starts
            ("off before", False, codex_host.CodexHost, True, True),
            ("on before, the page on its own process", True, codex_host.CodexHost, False, True),
            ("on before, the page on the shared host", True, remote_host.SharedHost, False, False),
        )
        for label, before, kind, releases, starts in cases:
            host = Mock(spec=kind)
            host.live_chats.return_value = ["task"]
            with self.subTest(label=label), \
                    patch.object(server.state, "shared_handoff_error", ""), \
                    patch.object(server.state, "shared_handoff", ""), \
                    patch.object(server.state, "live_codex", host), \
                    patch.object(server, "ingress_admin", return_value=({"user_id": "rivet-id"}, "")), \
                    patch.object(server, "remote_control_refusal", return_value=""), \
                    patch.object(server, "write_host_inputs"), \
                    patch.object(server, "_shared_handoff"), \
                    patch.object(server, "release_live_chat") as release, \
                    patch.object(server, "remote_control_supervisor") as supervisor:
                on = [before]
                supervisor.enabled.side_effect = lambda on=on: on[0]
                supervisor.snapshot.return_value = {"state": "ready"}
                supervisor.start.side_effect = lambda on=on: on.__setitem__(0, True) or {"state": "ready"}
                reply = server.app.test_client().post(
                    "/remote-control/start", json={}, headers={"X-Ingress-Path": "/api/hassio_ingress/test"},
                    environ_overrides={"REMOTE_ADDR": server.INGRESS_PROXY_IP})
                self.assertEqual(reply.status_code, 200)
                self.assertEqual((release.called, server.state.shared_handoff == "holding"), (releases, starts))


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

                with patch.object(server.state, "live_codex", host), patch.object(worker_constants, "SHARED_JOIN_SECONDS", 0), \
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
                with patch.object(server.state, "live_codex", host), \
                        patch.object(server, "turn_command", return_value="review"), \
                        patch.object(server, "live_tool_programs", return_value=[]), \
                        patch.object(server, "task_mode_settings", return_value={
                            "sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"}), \
                        patch.object(server, "read_options", return_value=dict(server.state.default_options)):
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
        self.enterContext(patch.object(worker_constants, "RESTART_POLL_SECONDS", 0.01))
        self.enterContext(patch.object(server.state, "live_codex", self.host))
        self.enterContext(patch.multiple(
            server,
            runtime_config_text=lambda: self.given["config"], remote_host_env=lambda: self.given["environment"]))
        self.enterContext(patch.object(server.state, "host_inputs", {}))
        self.enterContext(patch.object(server.state, "shared_handoff", ""))
        self.enterContext(patch.object(server.state, "shared_handoff_error", ""))
        self.enterContext(patch.multiple(server.paths, codex_home=self.home, codex_config_path=self.config))
        self.enterContext(patch.multiple(
            server.state, active_task_runners=set(), running_processes={}, taken_back=set()))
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
        def due_without_start_inputs() -> None:
            server.state.host_inputs = {}
            self.host.restart_due = True

        cases = (  # label, the change, the restart is due
            ("nothing changed", lambda: None, False),
            ("the page's own instructions", lambda: self.enterContext(
                patch.object(server, "build_page_instructions", return_value="Other words.")), False),
            ("the sign-in was renewed", lambda: self.sign_in("first", 2), False),
            ("another account signed in", lambda: self.sign_in("second", 1), True),
            ("the rendered config", lambda: self.given.update(config="folders = 2\n"), True),
            ("the environment", lambda: self.given.update(environment={"HA_URL": "http://two"}), True),
            ("the state of the connection", lambda: setattr(self.host, "restart_due", True), True),
            ("a pending restart without a recorded host start", due_without_start_inputs, True),
        )
        for label, change, due in cases:
            with self.subTest(label=label), patch.object(server, "await_host_restart"):
                server.state.shared_handoff = ""
                self.host.restart_due = False
                server.write_host_inputs()
                change()
                server.check_host_restart()
                self.assertEqual(server.state.shared_handoff, "restarting" if due else "")
                self.assertEqual(self.host.restart_due, due)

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
        server.state.active_task_runners.add("task")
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
                server.state.shared_handoff = handoff
                server.retry_shared_handoff()
                self.assertEqual([self.supervisor.resume.called, self.handoff.called, planned.called], expected)


if __name__ == "__main__":
    unittest.main()


class DecisionToolBindingTests(shared.SharedHostBase):
    """The decision: the page's tools belong to the thread only while the page's own turn runs, at both ends."""

    def test_the_thread_is_bound_only_while_the_pages_turn_runs(self) -> None:
        task_id = "page-turn"
        tasks = {task_id: {"task_id": task_id, "status": "running", "cancellation_requested": False}}
        self.enterContext(patch.object(server.state, "tasks", tasks))
        self.enterContext(patch.object(tool_threads, "CHATS", tool_threads.ChatThreads()))
        self.enterContext(patch.dict(server.ha_data.capabilities, {task_id: object()}))

        peer = self.connect()
        self.attach(shared.RecordingSession(), chat_id=task_id)

        def complete(turn_id: str) -> None:
            peer.notice("turn/completed", {"threadId": THREAD, "turn": {"id": turn_id, "status": "completed"}})
            self.host.host_reports_work()  # Its reply follows the completion notice on the socket.

        cases = (
            ("before the page starts", lambda: None, None),
            ("during the page turn", lambda: server.bind_chat_thread(task_id, THREAD), task_id),
            ("after a foreign completion", lambda: complete(shared.OTHER_TURN), task_id),
            ("after the page turn", lambda: complete(shared.PAGE_TURN), None),
        )
        for label, transition, expected in cases:
            with self.subTest(label=label):
                transition()
                self.assertEqual(tool_threads.CHATS.task_for(THREAD), expected)
                if expected is None:
                    with self.assertRaises(ValueError):
                        server.ha_data.dispatch({"operation": "exchange_info", "thread_id": THREAD})
