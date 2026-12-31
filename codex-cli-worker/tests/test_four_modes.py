"""The four permission modes of the ChatGPT app: Default, Auto-review, Read only and Full access.

Each mode is only Codex's own settings, passed when the worker starts Codex for a chat turn (policy.MODES). The
worker keeps no check of its own on those settings. These tests hold the exact settings of each mode, the Full
access switch, the managed requirements written for it, and what the chat shows of each Auto-review decision.
"""
import json
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import approvals
import codex_host
import full_access
import policy
import test_approvals as approval_tests
import test_attachments as attachments
import test_cx_pair_f as admin
from app_folders import isolated_app_folders
from test_server import server

SHIPPED = ROOT / "gate" / "requirements.toml"

# The thread of a chat that these tests start, invented; each file that needs one has its own.
THREAD = "22222222-3333-4444-8555-666666666666"

# The table of plan section 3, written out again here so that a change to policy.MODES fails a test.
EXPECTED_MODES = {
    "default": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "auto-review": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "auto_review"},
    "read-only": {"sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "full-access": {"sandbox": "danger-full-access", "approval_policy": "on-request", "approvals_reviewer": "user"},
}


class ModeTableTests(unittest.TestCase):
    """Each mode is exactly three Codex settings; the app's sandbox option can narrow the sandboxed modes."""

    def test_the_table_is_the_plan(self):
        self.assertEqual(policy.MODES, EXPECTED_MODES)
        for mode, settings in EXPECTED_MODES.items():
            with self.subTest(mode=mode):
                self.assertEqual(policy.mode_settings(mode), settings)

    def test_a_read_only_app_option_narrows_default_and_auto_review(self):
        for mode in ("default", "auto-review", "read-only"):
            with self.subTest(mode=mode):
                self.assertEqual(policy.mode_settings(mode, "read-only")["sandbox"], "read-only")
        self.assertEqual(policy.mode_settings("full-access", "read-only")["sandbox"], "danger-full-access")

    def test_an_unknown_mode_gets_default(self):
        for mode in ("", "never", "danger-full-access", "Full access"):
            with self.subTest(mode=mode):
                self.assertEqual(policy.mode_settings(mode), EXPECTED_MODES["default"])

    def test_unknown_mode_error_names_the_current_choices(self):
        with self.assertRaisesRegex(ValueError, "Ask for approval, Approve for me, Read only or Full access"):
            server.parse_permission_mode({"permission_mode": "not-a-mode"})

    def test_shipped_files_do_not_use_old_mode_descriptions(self):
        repo = ROOT.parent
        result = subprocess.run(
            # A copy of the files without git holds shipped files only.
            ["git", "grep", *([] if (repo / ".git").exists() else ["--no-index"]), "-n", "-i", "-e", "four modes of the ChatGPT app",
             "-e", "Choose Default, Auto-review", "--", ":!**/CHANGELOG.md",
             ":!**/tests/**", ":!**/test_*.py"],
            cwd=repo, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 1, result.stdout or result.stderr)

    def test_the_removed_checks_are_gone(self):
        """No add-on check of its own on the mode settings is left (plan section 3)."""
        self.assertFalse(hasattr(approvals, "require_supported_policy"))
        self.assertFalse(hasattr(policy, "effective_policy"))
        source = (ROOT / "policy.py").read_text(encoding="utf-8")
        self.assertNotIn('must keep approvals_reviewer', source)
        self.assertNotIn('may not set approval_policy', source)


class RequirementsTests(unittest.TestCase):
    """Codex's managed requirements list the four modes' values; Full access's two only while the switch is on."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patcher = patch.object(full_access, "SETTING_PATH", self.root / "full_access.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def written(self):
        target = self.root / "etc" / "requirements.toml"
        target.parent.mkdir(exist_ok=True)
        self.assertTrue(full_access.write_requirements(target=target, shipped=SHIPPED))
        return target.read_text(encoding="utf-8")

    def test_off_writes_the_shipped_file_unchanged(self):
        text = self.written()
        self.assertEqual(text, SHIPPED.read_text(encoding="utf-8"))
        data = tomllib.loads(text)
        self.assertEqual(data["allowed_sandbox_modes"], ["read-only", "workspace-write"])
        self.assertEqual(data["allowed_approval_policies"], ["on-request"])
        self.assertEqual(data["allowed_approvals_reviewers"], ["user", "auto_review"])

    def test_on_adds_exactly_full_access(self):
        full_access.set_enabled(True, "admin-fixture")
        data = tomllib.loads(self.written())
        self.assertEqual(data["allowed_sandbox_modes"], ["read-only", "workspace-write", "danger-full-access"])
        self.assertEqual(data["allowed_approval_policies"], ["on-request", "never"])
        self.assertEqual(data["allowed_approvals_reviewers"], ["user", "auto_review"])

    def test_every_mode_value_is_listed_when_on(self):
        full_access.set_enabled(True, "admin-fixture")
        data = tomllib.loads(self.written())
        for mode, settings in EXPECTED_MODES.items():
            with self.subTest(mode=mode):
                self.assertIn(settings["sandbox"], data["allowed_sandbox_modes"])
                self.assertIn(settings["approval_policy"], data["allowed_approval_policies"])
                self.assertIn(settings["approvals_reviewer"], data["allowed_approvals_reviewers"])

    def test_a_setting_saved_under_another_warning_is_off(self):
        path = self.root / "full_access.json"
        path.write_text(json.dumps({"enabled": True, "warning": "full-access-warning-1", "changed_at": 1.0,
                                    "changed_by": "admin-fixture"}), encoding="utf-8")
        self.assertFalse(full_access.is_on())
        self.assertNotIn("danger-full-access", tomllib.loads(self.written())["allowed_sandbox_modes"])


class LaunchTests(unittest.TestCase):
    """The page starts Codex with the chosen mode's settings and nothing else."""

    setUp_base = attachments.AttachmentTests.setUp
    create = attachments.AttachmentTests.create
    ingress = admin.AdministratorPairingTests.ingress

    def setUp(self):
        self.setUp_base()
        self.server = server
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))  # the interaction log and others
        self.stack.enter_context(patch.object(full_access, "SETTING_PATH", self.root / "full_access.json"))
        (self.root / "etc").mkdir()
        self.stack.enter_context(patch.object(full_access, "REQUIREMENTS_PATH", self.root / "etc" / "requirements.toml"))
        self.stack.enter_context(patch.object(server, "lookup_ha_users", return_value=[
            {"id": "admin-fixture", "is_active": True, "system_generated": False, "group_ids": ["system-admin"]},
            {"id": "member-fixture", "is_active": True, "system_generated": False, "group_ids": []},
        ]))
        with server.state.admin_cache_lock:
            server.state.admin_cache.clear()
        self.task_id = self.create()
        server.state.tasks[self.task_id]["status"] = "completed"
        server.state.active_task_runners.clear()

    def choose(self, mode):
        return self.client.post(f"/tasks/{self.task_id}/settings", json={"permission_mode": mode}, headers=self.headers)

    def switch(self, body, user="admin-fixture"):
        request = self.ingress(user)
        request["headers"] = {**request["headers"], **self.headers}
        return self.client.post("/full-access", json=body, **request)

    def launch(self):
        """Return the thread and turn settings the page would start Codex with for the chat's mode."""
        options = server.task_options(self.task_id)
        proc = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.object(server, "AppServerSession") as session:
            server.create_approval_session(self.task_id, proc, "Explain", self.root / "final", None, {}, options)
        kwargs = session.call_args.kwargs
        thread, turn = kwargs["thread_params"], kwargs["turn_params"]
        # The approval settings are the same on the thread and the turn, and no other approval key is sent.
        self.assertEqual((thread["approvalPolicy"], thread["approvalsReviewer"]),
                         (turn["approvalPolicy"], turn["approvalsReviewer"]))
        self.assertEqual({key for key in thread if "pprov" in key}, {"approvalPolicy", "approvalsReviewer"})
        self.assertEqual({key for key in turn if "pprov" in key}, {"approvalPolicy", "approvalsReviewer"})
        return {"sandbox": thread["sandbox"], "approval_policy": thread["approvalPolicy"],
                "approvals_reviewer": thread["approvalsReviewer"]}, turn["sandboxPolicy"]["type"]

    def test_each_mode_starts_codex_with_exactly_its_settings(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        policy_types = {"workspace-write": "workspaceWrite", "read-only": "readOnly",
                        "danger-full-access": "dangerFullAccess"}
        for mode, settings in EXPECTED_MODES.items():
            with self.subTest(mode=mode):
                self.assertEqual(self.choose(mode).status_code, 200)
                self.assertEqual(server.state.tasks[self.task_id]["permission_mode"], mode)
                self.assertEqual(self.launch(), (settings, policy_types[settings["sandbox"]]))

    def test_read_only_leaves_every_change_to_the_persons_answer(self):
        """In Read only Codex asks the person (on-request, user) before a change, a device change included."""
        self.assertEqual(self.choose("read-only").status_code, 200)
        settings, sandbox_policy = self.launch()
        self.assertEqual(settings, EXPECTED_MODES["read-only"])
        self.assertEqual(sandbox_policy, "readOnly")

    def live_session(self):
        """The chat's real session in a running turn, on a connection that it shares when a thread is open."""
        proc = type("Process", (), {"stdin": approval_tests.Transport(), "poll": lambda _: None})()
        server.state.tasks[self.task_id]["status"] = "running"
        self.stack.enter_context(patch.object(server.state.live_codex, "process", proc))
        session = server.create_approval_session(self.task_id, None, "Explain", self.root / "final", None, {},
                                                 server.task_options(self.task_id),
                                                 open_thread=lambda params: (THREAD, proc))
        session.thread_id, session.turn_id = THREAD, "turn"
        return session

    def test_a_declined_app_tool_names_the_setting_that_declined_it(self):
        cases = (("read-only", "workspace-write", False), ("default", "read-only", True), ("read-only", "read-only", True))
        for mode, option, option_named in cases:
            with self.subTest(mode=mode, option=option), \
                    patch.object(server, "read_options", return_value={"codex_sandbox": option}):
                server.state.tasks[self.task_id]["permission_mode"] = mode
                session, events = self.live_session(), []
                session.on_event = events.append
                session.receive({"id": 7, "method": "mcpServer/elicitation/request", "params": {
                    "threadId": THREAD, "turnId": "turn", "serverName": "codex_apps", "mode": "form",
                    "message": 'Allow GitHub to run tool "create_issue"?',
                    "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {}}}})
                self.assertEqual(session.writer.messages()[-1], {"id": 7, "result": {"action": "decline"}})
                message = events[-1]["message"]
                self.assertEqual("Sandbox mode" in message, option_named)
                self.assertIn(server.PERMISSION_NAMES["default"], message)
                self.assertNotIn("Default", message)

    def test_the_card_for_the_chat_says_that_a_change_of_mode_does_not_end_the_answer(self):
        session, saved = self.live_session(), []
        session.on_approvals = saved.append
        session.receive({"id": 8, "method": approvals.COMMAND_APPROVAL, "params": {
            "threadId": THREAD, "turnId": "turn", "itemId": "item", "command": "ls", "cwd": "/homeassistant"}})
        self.assertEqual(saved[-1][-1]["chat_span"], "this chat")
        self.assertIn("change of mode", saved[-1][-1]["chat_scope"])

    def test_auto_review_needs_no_administrator_and_no_confirmation(self):
        response = self.choose("auto-review")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.launch()[0], EXPECTED_MODES["auto-review"])

    def test_full_access_is_refused_while_the_switch_is_off(self):
        response = self.choose("full-access")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Full access is off", response.get_json()["error"])

    def test_a_pick_of_full_access_is_not_kept_for_new_chats(self):
        """Full access picked in a saved chat or a new one leaves the mode picked before it for new chats."""
        (self.root / "data").mkdir(exist_ok=True)
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.assertEqual(self.choose("read-only").status_code, 200)
        self.assertEqual(self.choose("full-access").status_code, 200)
        response = self.client.post("/chat-options/new-chat", json={"permission_mode": "full-access"},
                                    headers=self.headers)
        self.assertEqual(response.status_code, 200)
        catalog = self.client.get("/chat-options", headers=self.headers).get_json()
        self.assertEqual(catalog["new_chat_permission_mode"], "read-only")

    def test_a_saved_full_access_chat_runs_as_default_once_the_switch_is_off(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.assertEqual(self.choose("full-access").status_code, 200)
        self.assertEqual(self.switch({"enabled": False}).status_code, 200)
        self.assertEqual(server.state.tasks[self.task_id]["permission_mode"], "default")
        server.state.tasks[self.task_id]["permission_mode"] = "full-access"  # As a chat saved before the switch went off.
        self.assertEqual(self.launch()[0], EXPECTED_MODES["default"])

    def test_scheduled_work_runs_with_default(self):
        server.state.tasks[self.task_id]["task_source"] = "schedule"
        server.state.tasks[self.task_id]["permission_mode"] = "auto-review"
        self.assertEqual(self.launch()[0], EXPECTED_MODES["default"])

    def run_schedule(self, mode, chat_id=""):
        """Start a scheduled run in this mode, in a chat of its own or as the next exchange of chat_id."""
        worker = server.schedule_service.worker
        with patch.object(worker, "read_options", return_value=dict(server.state.default_options)), \
                patch.object(worker, "start_background_task"), \
                patch.object(worker, "session_available", return_value=True):
            placed = server.schedule_service.runner.submit(
                f"{mode}-run", "Check the porch", mode, "Porch check", "sample-schedule", chat_id=chat_id)
        self.assertEqual(placed.task_id, chat_id or f"{mode}-run")
        self.task_id = placed.task_id

    def finish(self):
        server.update_task(self.task_id, status="completed", session_id=attachments.SESSION_ID)
        server.state.active_task_runners.discard(self.task_id)

    def send_in_shown_mode(self):
        """Send a message as the page does, with the mode the chat shows; return that mode."""
        shown = self.client.get(f"/tasks/{self.task_id}", headers=self.headers).get_json()["task"]["permission_mode"]
        with patch.object(server, "session_available", return_value=True):
            response = self.client.post(f"/tasks/{self.task_id}/continue", headers=self.headers,
                                        json={"message": "Do this step now", "permission_mode": shown})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return shown

    def test_a_message_in_a_chat_a_schedule_opened_runs_in_the_shown_mode(self):
        """The person's pick holds for the person's messages, and each scheduled run keeps the schedule's mode."""
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        for schedule_mode in EXPECTED_MODES:
            for pick in (None, *EXPECTED_MODES):
                with self.subTest(schedule=schedule_mode, pick=pick):
                    server.state.tasks.clear()
                    server.state.active_task_runners.clear()
                    self.run_schedule(schedule_mode)
                    self.assertEqual(self.launch()[0], EXPECTED_MODES[schedule_mode])
                    self.finish()
                    if pick:
                        self.assertEqual(self.choose(pick).status_code, 200)
                    shown = self.send_in_shown_mode()
                    # With no pick, only Read only is carried over from the schedule.
                    self.assertEqual(shown, pick or ("read-only" if schedule_mode == "read-only" else "default"))
                    self.assertEqual(self.launch()[0], EXPECTED_MODES[shown])
                    self.finish()
                    self.run_schedule(schedule_mode, chat_id=self.task_id)
                    # A Read only chat narrows a run in Ask for approval; no pick widens a run.
                    narrowed = schedule_mode == "default" and shown == "read-only"
                    self.assertEqual(self.launch()[0], EXPECTED_MODES["read-only" if narrowed else schedule_mode])

    def test_full_access_in_a_chat_a_schedule_opened_needs_the_switch(self):
        self.run_schedule("default")
        self.finish()
        self.assertEqual(self.choose("full-access").status_code, 400)
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.assertEqual(self.choose("full-access").status_code, 200)
        self.assertEqual(self.send_in_shown_mode(), "full-access")
        self.assertEqual(self.launch()[0], EXPECTED_MODES["full-access"])
        with patch.object(full_access, "is_on", return_value=False):
            self.assertEqual(self.launch()[0], EXPECTED_MODES["default"])

    def test_the_switch_needs_an_administrator_and_the_warning(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID},
                                     user="member-fixture").status_code, 403)
        self.assertEqual(self.switch({"enabled": True}).status_code, 400)
        self.assertEqual(self.switch({"enabled": True, "confirm": "full-access-warning-1"}).status_code, 400)
        self.assertFalse(full_access.is_on())
        response = self.switch({"enabled": True, "confirm": full_access.WARNING_ID})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["full_access"]["enabled"])
        written = tomllib.loads((self.root / "etc" / "requirements.toml").read_text(encoding="utf-8"))
        self.assertIn("danger-full-access", written["allowed_sandbox_modes"])


class SessionTests(unittest.TestCase):
    """The adapter passes any mode's settings to Codex and does not check what Codex started with."""

    def session(self, thread, turn):
        self.events = []
        self.writer = Mock()
        session = approvals.AppServerSession(
            self.writer, lock=threading.RLock(), thread_params=thread, turn_params=turn,
            on_event=self.events.append, on_approvals=lambda items: None, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text.replace("hunter2", "[redacted]"))
        session.start()
        return session

    def sent(self):
        return [json.loads(call.args[0]) for call in self.writer.write.call_args_list]

    def test_full_access_settings_reach_codex(self):
        thread = {"sandbox": "danger-full-access", "approvalPolicy": "on-request", "approvalsReviewer": "user"}
        turn = {"input": [], "sandboxPolicy": {"type": "dangerFullAccess"}, "approvalPolicy": "on-request",
                "approvalsReviewer": "user"}
        session = self.session(thread, turn)
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}, "approvalPolicy": "on-request",
                                                      "approvalsReviewer": "user"}})
        methods = [message.get("method") for message in self.sent()]
        self.assertEqual(methods, ["initialize", "initialized", "thread/start", "turn/start"])
        self.assertEqual(self.sent()[2]["params"]["sandbox"], "danger-full-access")
        self.assertEqual(self.sent()[3]["params"]["approvalPolicy"], "on-request")

    def review(self, method, thread="thread", turn="turn", **review):
        return {"method": method, "params": {
            "threadId": thread, "turnId": turn, "startedAtMs": 1, "reviewId": "review-1", "targetItemId": "item",
            "review": {"status": "inProgress", "riskLevel": None, "userAuthorization": None, "rationale": None, **review},
            "action": {"type": "command", "source": "shell", "command": "ls", "cwd": "/homeassistant"}}}

    def auto_review_session(self):
        settings = {"approvalPolicy": "on-request", "approvalsReviewer": "auto_review"}
        session = self.session({"sandbox": "workspace-write", **settings},
                               {"input": [], "sandboxPolicy": {"type": "workspaceWrite"}, **settings})
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}, **settings}})
        session.turn_id = "turn"
        return session

    def test_the_two_review_events_reach_the_chat(self):
        session = self.auto_review_session()
        session.receive(self.review("item/autoApprovalReview/started"))
        session.receive(self.review("item/autoApprovalReview/completed", status="denied", riskLevel="high",
                                    rationale="The command would send hunter2 off the machine."))
        reviews = [event for event in self.events if event["type"] == "auto_review"]
        self.assertEqual(reviews, [
            {"type": "auto_review", "review_id": "review-1", "status": "inProgress", "risk_level": "",
             "action": "command", "rationale": ""},
            {"type": "auto_review", "review_id": "review-1", "status": "denied", "risk_level": "high",
             "action": "command", "rationale": "The command would send [redacted] off the machine."},
        ])

    def test_reviews_of_another_thread_or_turn_are_ignored(self):
        session = self.auto_review_session()
        session.receive(self.review("item/autoApprovalReview/completed", thread="other", status="approved"))
        session.receive(self.review("item/autoApprovalReview/completed", turn="older", status="approved"))
        self.assertFalse([event for event in self.events if event["type"] == "auto_review"])

    def test_an_unknown_status_or_risk_is_not_read_as_allowed(self):
        for status in ("allowed", "inProgress", None, 1):
            with self.subTest(status=status):
                event = approvals.auto_review_event("item/autoApprovalReview/completed", {
                    "reviewId": "r", "review": {"status": status, "riskLevel": "none"}, "action": {}}, lambda text: text)
                self.assertEqual(event["status"], "unknown")
                self.assertEqual(event["risk_level"], "")
                self.assertEqual(server.auto_review_step(event)["status"], "failed")

    def test_a_long_reason_is_clipped(self):
        event = approvals.auto_review_event("item/autoApprovalReview/completed", {
            "reviewId": "r", "review": {"status": "approved", "rationale": "x" * 5000}, "action": {}}, lambda text: text)
        self.assertEqual(len(event["rationale"]), codex_host.AUTO_REVIEW_RATIONALE_LIMIT)


class ChatStepTests(unittest.TestCase):
    """What the chat shows of a review: checking, then allowed or not allowed, in one step per review."""

    def event(self, status, **extra):
        return {"type": "auto_review", "review_id": "review-1", "status": status, "risk_level": "",
                "action": "command", "rationale": "", **extra}

    def test_the_steps_read_plainly(self):
        cases = (
            (self.event("inProgress"), "running", "Approve for me is checking a command."),
            (self.event("approved", risk_level="low"), "done", "Approve for me allowed a command (low risk)."),
            (self.event("denied", risk_level="critical", rationale="It deletes the configuration."), "failed",
             "Approve for me did not allow a command (critical risk). It deletes the configuration."),
            (self.event("timedOut"), "failed", "Approve for me did not allow a command: it took too long."),
            (self.event("aborted", action="mcpToolCall"), "failed",
             "Approve for me did not allow a tool call: the review stopped."),
            (self.event("approved", action="somethingNew"), "done", "Approve for me allowed a request."),
        )
        for event, status, text in cases:
            with self.subTest(event=event):
                step = server.auto_review_step(event)
                self.assertEqual(step, {"id": "auto-review:review-1", "kind": "notice", "status": status, "text": text})

    def test_a_review_without_an_id_shows_nothing(self):
        self.assertIsNone(server.auto_review_step(self.event("approved", review_id="")))


class SettingFileTests(unittest.TestCase):
    """The setting counts as on only when the file holds exactly what set_enabled() writes (full_access.py)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "full_access.json"

    def saved(self, **changes):
        """Write a setting file as set_enabled() would, with the given keys changed or added."""
        data = {"enabled": True, "warning": full_access.WARNING_ID, "changed_at": 1.0, "changed_by": "admin-fixture"}
        data.update(changes)
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_the_file_set_enabled_writes_is_on(self):
        self.saved()
        self.assertTrue(full_access.is_on(self.path))

    def test_a_linked_file_is_off(self):
        self.saved()
        link = self.root / "link.json"
        link.symlink_to(self.path)
        self.assertFalse(full_access.is_on(link))

    def test_a_file_with_an_extra_key_is_off(self):
        self.saved(note="turned on by hand")
        self.assertFalse(full_access.is_on(self.path))

    def test_enabled_must_be_true_itself(self):
        for value in (1, "yes", "true", [True]):
            with self.subTest(enabled=value):
                self.saved(enabled=value)
                self.assertFalse(full_access.is_on(self.path))

    def test_changed_at_must_be_a_finite_number(self):
        for value in (True, False, "1.0", None):
            with self.subTest(changed_at=value):
                self.saved(changed_at=value)
                self.assertFalse(full_access.is_on(self.path))
        for text in ("NaN", "Infinity"):
            with self.subTest(changed_at=text):
                self.path.write_text(json.dumps({"enabled": True, "warning": full_access.WARNING_ID,
                                                 "changed_by": "admin-fixture"})[:-1] + f', "changed_at": {text}}}',
                                     encoding="utf-8")
                self.assertFalse(full_access.is_on(self.path))

    def test_set_enabled_writes_a_file_for_the_worker_only(self):
        full_access.set_enabled(True, "admin-fixture", self.path)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(full_access.is_on(self.path))


if __name__ == "__main__":
    unittest.main()
