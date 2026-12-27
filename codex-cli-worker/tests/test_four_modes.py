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
from typing import ClassVar
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import approvals
import codex_host
import full_access
import github_mcp
import ha_call
import tool_threads
import policy
import test_approvals as approval_tests
import test_attachments as attachments
import test_cx_pair_f as admin
import test_ha_call as ha_calls
from app_folders import isolated_app_folders
from test_server import server

SHIPPED = ROOT / "gate" / "requirements.toml"

# The table of plan section 3, written out again here so that a change to policy.MODES fails a test.
EXPECTED_MODES = {
    "default": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "auto-review": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "auto_review"},
    "read-only": {"sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "full-access": {"sandbox": "danger-full-access", "approval_policy": "never", "approvals_reviewer": "user"},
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
        with server.admin_cache_lock:
            server.admin_cache.clear()
        self.task_id = self.create()
        server.tasks[self.task_id]["status"] = "completed"
        server.active_task_runners.clear()

    def choose(self, mode):
        return self.client.post(f"/tasks/{self.task_id}/settings", json={"permission_mode": mode},
                                headers=self.headers)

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
                self.assertEqual(server.tasks[self.task_id]["permission_mode"], mode)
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
        server.tasks[self.task_id]["status"] = "running"
        self.stack.enter_context(patch.object(server.live_codex, "process", proc))
        session = server.create_approval_session(self.task_id, None, "Explain", self.root / "final", None, {},
                                                 server.task_options(self.task_id),
                                                 open_thread=lambda params: (ha_calls.THREAD, proc))
        session.thread_id, session.turn_id = ha_calls.THREAD, "turn"
        return session

    def test_a_declined_app_tool_names_the_setting_that_declined_it(self):
        cases = (("read-only", "workspace-write", False), ("default", "read-only", True), ("read-only", "read-only", True))
        for mode, option, option_named in cases:
            with self.subTest(mode=mode, option=option), \
                    patch.object(server, "read_options", return_value={"codex_sandbox": option}):
                server.tasks[self.task_id]["permission_mode"] = mode
                session, events = self.live_session(), []
                session.on_event = events.append
                session.receive({"id": 7, "method": "mcpServer/elicitation/request", "params": {
                    "threadId": ha_calls.THREAD, "turnId": "turn", "serverName": "codex_apps", "mode": "form",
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
            "threadId": ha_calls.THREAD, "turnId": "turn", "itemId": "item", "command": "ls", "cwd": "/homeassistant"}})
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
        self.assertEqual(server.tasks[self.task_id]["permission_mode"], "default")
        server.tasks[self.task_id]["permission_mode"] = "full-access"  # As a chat saved before the switch went off.
        self.assertEqual(self.launch()[0], EXPECTED_MODES["default"])

    def test_scheduled_work_runs_with_default(self):
        server.tasks[self.task_id]["task_source"] = "schedule"
        server.tasks[self.task_id]["permission_mode"] = "auto-review"
        self.assertEqual(self.launch()[0], EXPECTED_MODES["default"])

    def run_schedule(self, mode, chat_id=""):
        """Start a scheduled run in this mode, in a chat of its own or as the next exchange of chat_id."""
        worker = server.schedule_service.worker
        with patch.object(worker, "read_options", return_value=dict(server.DEFAULT_OPTIONS)), \
                patch.object(worker, "start_background_task"), \
                patch.object(worker, "session_available", return_value=True):
            placed = server.schedule_service.runner.submit(
                f"{mode}-run", "Check the porch", mode, "Porch check", "sample-schedule", chat_id=chat_id)
        self.assertEqual(placed.task_id, chat_id or f"{mode}-run")
        self.task_id = placed.task_id

    def finish(self):
        server.update_task(self.task_id, status="completed", session_id=attachments.SESSION_ID)
        server.active_task_runners.discard(self.task_id)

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
                    server.tasks.clear()
                    server.active_task_runners.clear()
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
        thread = {"sandbox": "danger-full-access", "approvalPolicy": "never", "approvalsReviewer": "user"}
        turn = {"input": [], "sandboxPolicy": {"type": "dangerFullAccess"}, "approvalPolicy": "never",
                "approvalsReviewer": "user"}
        session = self.session(thread, turn)
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}, "approvalPolicy": "never",
                                                      "approvalsReviewer": "user"}})
        methods = [message.get("method") for message in self.sent()]
        self.assertEqual(methods, ["initialize", "initialized", "thread/start", "turn/start"])
        self.assertEqual(self.sent()[2]["params"]["sandbox"], "danger-full-access")
        self.assertEqual(self.sent()[3]["params"]["approvalPolicy"], "never")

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


class SwitchTests(unittest.TestCase):
    """What turning the switch on or off does beside the setting file: waiting messages, the requirements,
    remote control and the start of the app."""

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = LaunchTests.switch
    choose = LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress

    def setUp(self):
        self.setUp_launch()
        self.queue = []
        self.stack.enter_context(patch.object(server, "message_queue", self.queue))
        self.stack.enter_context(patch.object(server, "MESSAGE_QUEUE_FILE", self.root / "message_queue.json"))
        self.requirements = self.root / "etc" / "requirements.toml"

    def allows_full_access(self):
        return "danger-full-access" in tomllib.loads(self.requirements.read_text(encoding="utf-8"))["allowed_sandbox_modes"]

    def test_a_waiting_message_returns_to_default_when_the_switch_goes_off(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.queue.append({"task_id": self.task_id, "prompt": "Clean up the logs", "permission_mode": "full-access"})
        self.assertEqual(self.switch({"enabled": False}).status_code, 200)
        self.assertEqual(self.queue[0]["permission_mode"], "default")

    def test_a_failed_write_when_turning_on_leaves_it_off(self):
        real_text = full_access.requirements_text

        def refuse_when_on(enabled, shipped):
            if enabled:
                raise ValueError("The shipped requirements do not hold the expected sandbox modes line.")
            return real_text(enabled, shipped)

        with patch.object(full_access, "requirements_text", side_effect=refuse_when_on):
            response = self.switch({"enabled": True, "confirm": full_access.WARNING_ID})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "Could not change Full access. It is off.")
        self.assertFalse(full_access.is_on())
        self.assertFalse(self.allows_full_access())

    def test_a_failed_write_when_turning_off_does_not_say_it_is_off(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        self.assertTrue(self.allows_full_access())
        with patch.object(full_access, "write_requirements", side_effect=OSError("disk full")):
            response = self.switch({"enabled": False})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], server.FULL_ACCESS_STILL_ALLOWED)
        self.assertNotIn("It is off", response.get_json()["error"])
        self.assertIn(server.PERMISSION_NAMES["default"], response.get_json()["error"])
        # Chats on the page are off at once; the requirements file still allows it, as the answer says.
        self.assertFalse(full_access.is_on())
        self.assertTrue(self.allows_full_access())

    def test_a_retried_write_after_a_failure_puts_the_shipped_file_back(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        real_write = full_access.write_requirements
        calls = []

        def fail_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("busy")
            return real_write(*args, **kwargs)

        with patch.object(full_access, "write_requirements", side_effect=fail_once):
            response = self.switch({"enabled": False})
        self.assertEqual(response.get_json()["error"], "Could not change Full access. It is off.")
        self.assertEqual(self.requirements.read_text(encoding="utf-8"), SHIPPED.read_text(encoding="utf-8"))

    def test_remote_control_restarts_on_each_change(self):
        supervisor = server.remote_control_supervisor
        for body in ({"enabled": True, "confirm": full_access.WARNING_ID}, {"enabled": False}):
            with self.subTest(body=body), patch.object(supervisor, "enabled", return_value=True), \
                    patch.object(supervisor, "stop") as stop, patch.object(supervisor, "start") as start:
                self.assertEqual(self.switch(body).status_code, 200)
                stop.assert_called_once_with()
                start.assert_called_once_with()

    def test_remote_control_that_is_off_stays_off(self):
        supervisor = server.remote_control_supervisor
        with patch.object(supervisor, "enabled", return_value=False), patch.object(supervisor, "start") as start:
            self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        start.assert_not_called()

    def test_the_start_of_the_app_writes_the_requirements_for_the_saved_setting(self):
        full_access.set_enabled(True, "admin-fixture")
        self.requirements.write_text(SHIPPED.read_text(encoding="utf-8"), encoding="utf-8")  # As a new image ships it.
        server.write_full_access_requirements_at_start()
        self.assertTrue(self.allows_full_access())
        source = (ROOT / "server.py").read_text(encoding="utf-8")
        main = source[source.index("\ndef main() -> None:"):]
        main = main[:main.index("\nif __name__")]
        self.assertIn("write_full_access_requirements_at_start()", main)
        self.assertLess(main.index("write_full_access_requirements_at_start()"), main.index("load_task_index()"))

    def test_a_failed_write_at_start_turns_the_setting_off(self):
        full_access.set_enabled(True, "admin-fixture")
        real_text = full_access.requirements_text

        def refuse_when_on(enabled, shipped):
            if enabled:
                raise ValueError("The shipped requirements do not hold the expected sandbox modes line.")
            return real_text(enabled, shipped)

        with patch.object(full_access, "requirements_text", side_effect=refuse_when_on):
            server.write_full_access_requirements_at_start()
        self.assertFalse(full_access.is_on())
        self.assertFalse(self.allows_full_access())


class StandInCodex:
    """What Codex 0.166.0 does before it runs the call tool, for the device-call contract tests.

    A test double, not Codex. It follows the pinned source, codex-rs/core/src/mcp_tool_call.rs at rust-v0.166.0
    (the step-0 check of the plan): with approval policy "never" and the danger-full-access sandbox, a tool runs with
    no question (mcp_permission_prompt_is_auto_approved). With the reviewer auto_review, the reviewer answers and
    the client sees only its two events. Otherwise Codex sends mcpServer/elicitation/request and runs the tool once
    only when the answer is "accept" (request_mcp_tool_user_approval, parse_mcp_tool_approval_elicitation_response).
    Running the tool is a real request through the worker's call service, so the fake Home Assistant records it.
    """

    # The tool of the home_assistant_call server that is asked about and run: "call", or "app" for a change of an app.
    tool = "call"
    server_name = "home_assistant_call"
    # A tool in the approval mode "auto": the question offers the session answer, and that answer ends the questions
    # (session_mcp_tool_approval_key and normalize_approval_decision_for_mode, at rust-v0.179.0).
    auto = remembered = False

    def __init__(self, session, transport, calls, key, thread):
        self.session, self.transport, self.calls, self.key, self.thread = session, transport, calls, key, thread
        self.asked = None

    def run(self, arguments):
        return self.calls.dispatch({"tool": self.tool, "thread_id": ha_calls.THREAD, "arguments": arguments})

    def call(self, arguments, review_status=None):
        """Ask to run the tool. Return the tool's result when it ran now, else None."""
        if self.thread["approvalPolicy"] == "never" and self.thread["sandbox"] == "danger-full-access":
            return self.run(arguments)
        if self.remembered:
            return self.run(arguments)
        if self.thread["approvalsReviewer"] == "auto_review":
            review = {"threadId": "thread", "turnId": "turn", "reviewId": "review-1", "targetItemId": "call-1",
                      "action": {"type": "mcpToolCall", "server": self.server_name, "toolName": self.tool}}
            self.session.receive({"method": "item/autoApprovalReview/started",
                                  "params": {**review, "review": {"status": "inProgress"}}})
            self.session.receive({"method": "item/autoApprovalReview/completed",
                                  "params": {**review, "review": {"status": review_status, "riskLevel": "high"}}})
            return self.run(arguments) if review_status == "approved" else None
        self.asked = arguments
        self.session.receive({"id": "call-1", "method": "mcpServer/elicitation/request", "params": {
            "threadId": "thread", "turnId": "turn", "serverName": self.server_name, "mode": "form",
            "message": f'Allow the {self.server_name} MCP server to run tool "{self.tool}"?', "requestedSchema": {},
            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": arguments,
                      **({"persist": ["session", "always"]} if self.auto else {})}}})
        return None

    def answered(self):
        """Run the asked call when the client's answer to it is accept; return the tool's result, or None."""
        replies = [message for message in self.transport.messages() if message.get("id") == "call-1"]
        if replies and replies[-1].get("result", {}).get("action") == "accept":
            self.remembered = self.auto and (replies[-1]["result"].get("_meta") or {}).get("persist") == "session"
            return self.run(self.asked)
        return None


class DeviceCallContractTests(unittest.TestCase):
    """Plan sections 3 and 6: in each mode, what reaches a fake Home Assistant from one device call, and when.

    The mode's settings are the ones the page starts Codex with, the tool's approval mode is the launch's own,
    the exchange is the worker's AppServerSession, and the request is the worker's call service; only Codex is a
    stand-in (StandInCodex).
    """

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = LaunchTests.switch
    choose = LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    REQUEST: ClassVar[dict] = {"service": "light.turn_off", "target": {"entity_id": "light.kitchen_ceiling"}}

    def setUp(self):
        self.setUp_launch()
        self.fake = ha_calls.FakeHomeAssistant(answer=[])
        self.stack.enter_context(patch.object(ha_call.requests, "post", self.fake.post))
        self.stack.enter_context(patch.object(ha_call, "fetch_states", lambda path, token, timeout=None: {
            "entity_id": path[8:], "state": "off", "attributes": {}}))
        self.calls = ha_calls.chat_calls()
        tool_threads.CHATS.bind("t1", ha_calls.THREAD)
        self.addCleanup(tool_threads.CHATS.release, "t1")
        self.key = self.calls.begin("t1")
        prefix = "mcp_servers.home_assistant_call.tools.call.approval_mode="
        modes = [value.removeprefix(prefix) for value in server.call_mcp_args() if value.startswith(prefix)]
        self.assertEqual(modes, ['"prompt"'])

    def codex(self, mode):
        """Start the chat's exchange in this mode as the page does, with a stand-in Codex in front of it."""
        self.assertEqual(self.choose(mode).status_code, 200)
        options = server.task_options(self.task_id)
        proc = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.object(server, "AppServerSession") as made:
            server.create_approval_session(self.task_id, proc, "Turn off the kitchen light", self.root / "final",
                                           None, {}, options)
        kwargs = made.call_args.kwargs
        self.transport = approval_tests.Transport()
        self.events, self.records = [], []
        session = approvals.AppServerSession(
            self.transport, lock=threading.RLock(), thread_params=kwargs["thread_params"],
            turn_params=kwargs["turn_params"], on_event=self.events.append, on_approvals=self.records.append,
            on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text)
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread"}}})
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})
        self.session = session
        return StandInCodex(session, self.transport, self.calls, self.key, kwargs["thread_params"])

    def sent(self):
        """Return (path, body) of each request the fake Home Assistant received."""
        return [(item["url"].removeprefix("http://supervisor/core"), item["json"]) for item in self.fake.requests]

    def card(self):
        return self.records[-1][-1]

    def test_read_only_sends_nothing_while_the_question_waits(self):
        codex = self.codex("read-only")
        self.assertIsNone(codex.call(self.REQUEST))
        self.assertEqual(self.card()["status"], "pending")
        self.assertEqual(self.sent(), [])
        self.session.close()  # The exchange ends with no answer, so the request expires.
        self.assertIsNone(codex.answered())
        self.assertEqual(self.sent(), [])

    def test_read_only_sends_nothing_after_a_denial(self):
        codex = self.codex("read-only")
        codex.call(self.REQUEST)
        self.session.decide(self.card()["approval_id"], "deny")
        self.assertIsNone(codex.answered())
        self.assertEqual(self.sent(), [])

    def test_read_only_sends_the_exact_request_after_a_yes(self):
        codex = self.codex("read-only")
        codex.call(self.REQUEST)
        self.assertEqual(self.sent(), [])
        self.session.decide(self.card()["approval_id"], "allow")
        self.assertEqual(codex.answered()["status"], "ok")
        self.assertEqual(self.sent(), [("/api/services/light/turn_off", {"entity_id": "light.kitchen_ceiling"})])

    def test_full_access_sends_the_exact_request_with_no_question(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        codex = self.codex("full-access")
        self.assertEqual(codex.call(self.REQUEST)["status"], "ok")
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent(), [("/api/services/light/turn_off", {"entity_id": "light.kitchen_ceiling"})])

    def test_auto_review_sends_nothing_after_a_denied_review(self):
        codex = self.codex("auto-review")
        self.assertIsNone(codex.call(self.REQUEST, review_status="denied"))
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent(), [])
        reviews = [event for event in self.events if event["type"] == "auto_review"]
        self.assertEqual([event["status"] for event in reviews], ["inProgress", "denied"])
        self.assertEqual(server.auto_review_step(reviews[-1])["status"], "failed")


class AppChangeContractTests(unittest.TestCase):
    """The same contract for one change of an app: what reaches a stand-in Supervisor in each mode, and when.

    The tool is "app" of the same server, with the launch's own approval mode; the request is the worker's own.
    """

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = LaunchTests.switch
    choose = LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    start_codex = DeviceCallContractTests.codex
    card = DeviceCallContractTests.card
    REQUEST: ClassVar[dict] = {"action": "restart", "slug": "example_app"}
    SENT: ClassVar[list] = [("POST", "/addons/example_app/restart"), ("GET", "/addons/example_app/info")]

    def setUp(self):
        self.setUp_launch()
        self.sent = []

        def supervisor(method):
            def answer(url, **options):
                self.sent.append((method, url.removeprefix("http://supervisor")))
                data = ({"addons": [{"slug": "example_app", "installed": False}]}  # A removal reads the store back.
                        if url.endswith("/store/addons") else {"slug": "example_app", "state": "started"})
                return Mock(status_code=200, text="", json=Mock(return_value={"result": "ok", "data": data}))
            return answer

        for method, name in (("POST", "post"), ("GET", "get")):
            self.stack.enter_context(patch.object(ha_call.requests, name, supervisor(method)))
        self.calls = ha_calls.chat_calls()
        tool_threads.CHATS.bind("t1", ha_calls.THREAD)
        self.addCleanup(tool_threads.CHATS.release, "t1")
        self.key = self.calls.begin("t1")
        self.assertIn('mcp_servers.home_assistant_call.tools.app.approval_mode="prompt"', server.call_mcp_args())

    def codex(self, mode):
        """The stand-in Codex of the device-call tests, asking about and running the app tool."""
        codex = self.start_codex(mode)
        codex.tool = "app"
        return codex

    def test_the_owner_is_asked_and_nothing_is_sent_before_a_yes(self):
        for mode in ("default", "read-only"):
            with self.subTest(mode=mode):
                self.sent.clear()
                codex = self.codex(mode)
                self.assertIsNone(codex.call(self.REQUEST))
                self.assertEqual((self.card()["status"], self.card()["tool"]), ("pending", "home_assistant_call.app"))
                self.assertEqual(self.sent, [])
                self.session.decide(self.card()["approval_id"], "allow")
                self.assertEqual(codex.answered()["status"], "ok")
                self.assertEqual(self.sent, self.SENT)

    def test_nothing_is_sent_after_a_denial_or_when_the_exchange_ends_unanswered(self):
        for ending in ("deny", "close"):
            with self.subTest(ending=ending):
                codex = self.codex("default")
                codex.call(self.REQUEST)
                if ending == "deny":
                    self.session.decide(self.card()["approval_id"], "deny")
                else:
                    self.session.close()
                self.assertIsNone(codex.answered())
                self.assertEqual(self.sent, [])

    def test_full_access_sends_the_request_with_no_question(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        codex = self.codex("full-access")
        self.assertEqual(codex.call(self.REQUEST)["status"], "ok")
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent, self.SENT)

    def test_the_owner_is_asked_for_every_action_and_the_other_two_modes_run_it_at_once(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        for mode in ("default", "read-only", "auto-review", "full-access"):
            for action in ("install", "update", "start", "stop", "restart", "uninstall"):
                with self.subTest(mode=mode, action=action):
                    self.sent.clear()
                    codex = self.codex(mode)
                    answer = codex.call({"action": action, "slug": "example_app"}, review_status="approved")
                    if answer is None:  # Ask for approval and Read only: one card, nothing sent before the yes.
                        self.assertEqual((self.card()["status"], self.card()["tool"], self.sent),
                                         ("pending", "home_assistant_call.app", []))
                        self.session.decide(self.card()["approval_id"], "allow")
                        answer = codex.answered()
                    else:  # Approve for me with an approved review, and Full access: the tool runs at once.
                        self.assertEqual(self.records, [])  # No card at all.
                    self.assertEqual(answer["status"], "ok")

    def test_auto_review_sends_nothing_after_a_denied_review_and_makes_no_card(self):
        codex = self.codex("auto-review")
        self.assertIsNone(codex.call(self.REQUEST, review_status="denied"))
        self.assertEqual(self.records, [])
        self.assertEqual(self.sent, [])


class GitHubPushContractTests(unittest.TestCase):
    """The same contract for a push and a text for GitHub: what reaches the worker's GitHub service, and when."""

    setUp_base = attachments.AttachmentTests.setUp
    setUp_launch = LaunchTests.setUp
    create = attachments.AttachmentTests.create
    switch = LaunchTests.switch
    choose = LaunchTests.choose
    ingress = admin.AdministratorPairingTests.ingress
    start_codex = DeviceCallContractTests.codex
    card = DeviceCallContractTests.card
    # The tool, its arguments, and what its card names.
    REQUESTS = (
        ("github_push", {"path": "/share/house", "repository": "example-owner/house", "branch": "porch"},
         ("Push", "example-owner/house", "porch")),
        ("github_write", {"operation": "pr_open", "repository": "example-owner/house", "head": "porch", "base": "main",
                          "title": "Porch", "body": "A lamp."},
         ("Open a pull request", "example-owner/house", "porch", "main")),
    )

    def setUp(self):
        self.setUp_launch()
        self.calls = self.key = None
        self.sent = []

        def worker(request, seconds):
            self.sent.append(request["operation"])
            return {"ok": True, "text": "done"}

        self.stack.enter_context(patch.object(github_mcp, "ask", worker))

    def codex(self, mode, tool):
        """The stand-in Codex, asking about a GitHub tool in the launch's own approval mode."""
        prefix = f"mcp_servers.codex_github.tools.{tool}.approval_mode="
        modes = [value.removeprefix(prefix) for value in server.build_app_server_args() if value.startswith(prefix)]
        self.assertEqual(modes, ['"auto"'])
        self.sent.clear()
        codex = self.start_codex(mode)
        codex.server_name, codex.tool, codex.auto = "codex_github", tool, True
        codex.run = lambda arguments: github_mcp.fetch(tool, arguments, ha_calls.THREAD)
        return codex

    def test_ask_for_approval_shows_a_card_first_and_one_answer_can_hold_for_the_chat(self):
        for tool, arguments, named in self.REQUESTS:
            for decision, asked_again in (("allow", True), ("allow_chat", False), ("deny", True)):
                with self.subTest(tool=tool, decision=decision):
                    codex = self.codex("default", tool)
                    self.assertIsNone(codex.call(arguments))
                    self.assertEqual((self.card()["status"], self.card()["can_allow_chat"], self.sent), ("pending", True, []))
                    for text in named:
                        self.assertIn(text, self.card()["confirmation"]["what"])
                    self.session.decide(self.card()["approval_id"], decision)
                    codex.answered()
                    self.assertEqual(len(self.sent), 0 if decision == "deny" else 1)
                    self.assertEqual(codex.call(arguments) is None, asked_again)

    def test_the_other_modes_show_no_card(self):
        self.assertEqual(self.switch({"enabled": True, "confirm": full_access.WARNING_ID}).status_code, 200)
        cases = (("auto-review", "approved", 1), ("auto-review", "denied", 0), ("full-access", None, 1),
                 ("read-only", None, 0))
        for tool, arguments, _ in self.REQUESTS:
            for mode, review, sent in cases:
                with self.subTest(tool=tool, mode=mode, review=review):
                    codex = self.codex(mode, tool)
                    codex.call(arguments, review_status=review)
                    self.assertIsNone(codex.answered())
                    self.assertEqual((self.records, len(self.sent)), ([], sent))
                    if mode == "read-only":
                        self.assertEqual(self.transport.messages()[-1]["result"]["action"], "decline")

    def test_the_tool_that_never_asks_takes_no_push_and_no_text(self):
        for operation in ("push", *github_mcp.WRITING):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                github_mcp.fetch("github_git", {"operation": operation}, ha_calls.THREAD)
        github_mcp.fetch("github_git", {"operation": "fetch", "path": "/share/house"}, ha_calls.THREAD)
        self.assertEqual(self.sent, ["fetch"])


class ReviewEventTypeTests(unittest.TestCase):
    """A review event whose status or risk is not text reads as unknown and does not stop the turn."""

    def test_a_list_or_an_object_reads_as_unknown(self):
        for value in (["approved"], {"status": "approved"}):
            with self.subTest(value=value):
                event = approvals.auto_review_event("item/autoApprovalReview/completed", {
                    "reviewId": "r", "review": {"status": value, "riskLevel": value}, "action": {}}, lambda text: text)
                self.assertEqual((event["status"], event["risk_level"]), ("unknown", ""))
                self.assertEqual(server.auto_review_step(event)["status"], "failed")


class PageTests(unittest.TestCase):
    """The Permissions button offers the four modes, in the app's order and with its names."""

    def test_the_dialog_lists_the_four_modes(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        start = html.index('id="permissions-dialog"')
        dialog = html[start:html.index("</dialog>", start)]
        modes = [part.split('"', 1)[0] for part in dialog.split('data-mode="')[1:]]
        self.assertEqual(modes, ["default", "auto-review", "read-only", "full-access"])
        self.assertNotIn("Coming", dialog)
        self.assertIn("It does not ask you.", dialog)
        self.assertNotIn("Administrators only", dialog)

    def test_the_guide_and_the_page_say_what_the_sandbox_hides_and_what_not(self):
        """Each text names the hidden files first, then the ones that codex-bwrap leaves readable."""
        wrapper = (ROOT / "codex-bwrap").read_text(encoding="utf-8")
        hidden = [path for name in ("DIRS", "FILES") for path in wrapper.split(f'HIDDEN_{name}="', 1)[1].split('"', 1)[0].split()]
        for path in ("/data/github", "/data/options.json", "/data/codex-home/app-server-control"):
            self.assertIn(path, hidden)
        for path in ("/data", "/data/codex-home", "/data/codex-home/auth.json", "/data/remote_control.json"):
            self.assertNotIn(path, hidden)
        guide = (ROOT / "DOCS.md").read_text(encoding="utf-8").split("## What the sandbox still keeps back", 1)[1]
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8").split('id="remote-control-note"', 1)[1]
        for name, text in (("guide", guide.split("\n## ", 1)[0]), ("page", page.split("</p>", 1)[0])):
            with self.subTest(text=name):
                before, marker, after = " ".join(text.split()).partition("not hidden")
                self.assertTrue(marker)
                for words in ("GitHub sign-in", "API token", "schedule database"):
                    self.assertIn(words, before)
                for words in ("ChatGPT sign-in", "saved state of remote control"):
                    self.assertNotIn(words, before)
                    self.assertIn(words, after)

    def test_the_button_names_each_mode(self):
        script = (ROOT / "web" / "assets" / "studio.js").read_text(encoding="utf-8")
        for name in ('"auto-review": "Approve for me"', '"full-access": "Full access"'):
            self.assertIn(name, script)


if __name__ == "__main__":
    unittest.main()
