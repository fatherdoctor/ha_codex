"""A scheduled run is a normal chat with nobody there: the same tools, but a step that needs a yes is refused.

The owner's rule: a schedule wakes a chat, and that chat can do what a chat on the page can do in the same
permission mode. So a scheduled run starts Codex with the page's command line, the home_assistant_call tool
included, and the worker answers its calls like a page chat's. Nothing runs unasked that a chat on the page would
ask about. On the page Codex's question waits for a person. In a scheduled run it is recorded and refused at once,
so the run ends, says what needs a yes, and never holds back the next run.

KeptDifferenceTests holds the differences that remain between a scheduled run and a chat on the page. Each one is
a limit the app makes; removing one changes a test there.
"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import policy
import scheduling
import test_backups as whole_runs
import test_ha_call as ha_calls
import tool_threads
from app_server_fixture import StubAppServer
from approvals import COMMAND_APPROVAL, FILE_APPROVAL, AppServerSession, decision_result
from ha_call import HomeAssistantCall
from test_approvals import Transport
from test_scheduling import NOW, proposal
from test_tool_card import QUESTION, tool_params

CALL_PREFIX = "mcp_servers.home_assistant_call."
THREAD = "33333333-2222-4333-8444-555555555555"
# What a schedule's mode saves on its run's task (schedule_api.Worker.submit), by the name the page shows.
SCHEDULE_MODES = {"Default": "default", "Read only": "read-only"}
# What a chat on the page saves on its task for the same mode.
PAGE_CHATS = {"Default": {"permission_mode": "default"}, "Read only": {"permission_mode": "read-only"}}


def scheduled_task(background_mode="default", **fields):
    """A task as a schedule starts it: its source is the schedule, and its mode is the schedule's."""
    return {"task_id": "t", "turns": [], "status": "running", "task_source": "schedule",
            "background_mode": background_mode, "chat_settings": server.DEFAULT_CHAT_SETTINGS, **fields}


def page_task(**fields):
    """A task as the chat page starts it."""
    return {"task_id": "t", "turns": [], "status": "running", "chat_settings": server.DEFAULT_CHAT_SETTINGS,
            **fields}


class LaunchParityTests(unittest.TestCase):
    """run_task starts a scheduled run with the command line of a chat on the page."""

    launch = ha_calls.RunTaskLaunchTests.launch

    def test_a_scheduled_run_starts_with_the_page_chats_command_line(self):
        self.assertEqual(self.launch("schedule")["args"], self.launch("page")["args"])

    def test_a_scheduled_run_gets_the_call_tool_and_must_ask_before_each_call(self):
        values = [value for value in ha_calls.configured(self.launch("schedule")["args"])
                  if value.startswith(CALL_PREFIX)]
        self.assertIn(CALL_PREFIX + 'tools.call.approval_mode="prompt"', values)
        # The tool that changes an app asks each time too; only app_read, which reads, is approved ahead.
        self.assertIn(CALL_PREFIX + 'tools.app.approval_mode="prompt"', values)
        self.assertEqual([value for value in values if '"approve"' in value],
                         [CALL_PREFIX + 'tools.app_read.approval_mode="approve"'])
        self.assertFalse([value for value in values if "default_tools_approval_mode" in value])

    def test_a_scheduled_run_is_begun_and_holds_no_key(self):
        started = self.launch("schedule")
        self.assertTrue(started["begun"])
        self.assertNotIn("HA_CALL_CAPABILITY", started["env"])
        self.assertNotIn("CAPABILITY", " ".join(started["args"]))

    def test_a_scheduled_run_is_told_to_change_the_house_through_the_tool(self):
        options = {"HA_TOKEN": "invented-token"}
        texts = {}
        for name, task in (("schedule", scheduled_task()), ("page", page_task())):
            with patch.dict(server.tasks, {"t": task}, clear=True), patch.object(server, "read_options", return_value=options):
                texts[name] = server.exchange_info("t", None)["home_assistant_api"]
        self.assertIn("home_assistant_call call tool", texts["schedule"])
        self.assertEqual(texts["schedule"], texts["page"])


class WorkerGateTests(ha_calls.CallTestCase):
    """Behind the socket, the worker sends a scheduled run's call under the same conditions as a page chat's."""

    def setUp(self):
        super().setUp()
        self.store.tasks["run"] = scheduled_task(task_id="run")
        tool_threads.CHATS.bind("run", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "run")
        self.addCleanup(tool_threads.CHATS.release, "t1")

    def call(self):
        return self.calls.dispatch({"thread_id": THREAD, "arguments": tool_params()})

    def test_a_running_scheduled_run_sends_its_call(self):
        self.calls.begin("run")
        self.assertEqual(self.call()["status"], "ok")
        self.assertEqual(len(self.fake.requests), 1)
        self.assertTrue(self.fake.requests[0]["url"].endswith("/light/turn_off"))

    def test_a_scheduled_run_that_ended_sends_nothing(self):
        self.calls.begin("run")
        self.calls.end("run")
        self.assertEqual(self.call()["status"], "unavailable")
        self.assertEqual(self.fake.requests, [])

    def test_a_cancelled_scheduled_run_sends_nothing(self):
        self.calls.begin("run")
        self.store.tasks["run"]["cancellation_requested"] = True
        self.assertEqual(self.call()["status"], "unavailable")
        self.assertEqual(self.fake.requests, [])


class ModeTestCase(unittest.TestCase):
    """Reads the Codex settings the worker would start a task's exchange with."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.full_access = self.enterContext(patch.object(server.full_access, "is_on", return_value=False))

    def session_arguments(self, task, app_options=None):
        """Return the named arguments create_approval_session gives the session of this task."""
        process = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.dict(server.tasks, {"t": task}, clear=True), \
                patch.object(server, "read_options", return_value=app_options or {}), \
                patch.object(server, "AppServerSession") as session:
            server.create_approval_session("t", process, "Turn off the kitchen light", self.root / "final", None, {},
                                           server.task_options("t"))
        return session.call_args.kwargs

    def mode_of(self, task, app_options=None):
        """Return the three settings that make a permission mode (policy.MODES) as Codex receives them."""
        arguments = self.session_arguments(task, app_options)
        thread, turn = arguments["thread_params"], arguments["turn_params"]
        self.assertEqual((thread["approvalPolicy"], thread["approvalsReviewer"]),
                         (turn["approvalPolicy"], turn["approvalsReviewer"]))
        return {"sandbox": thread["sandbox"], "approval_policy": thread["approvalPolicy"],
                "approvals_reviewer": thread["approvalsReviewer"]}


class ModeParityTests(ModeTestCase):
    """Each mode a schedule offers gives its run the settings of a page chat in that mode."""

    def test_each_schedule_mode_runs_with_the_page_chats_settings(self):
        for name, background_mode in SCHEDULE_MODES.items():
            with self.subTest(mode=name):
                scheduled = self.mode_of(scheduled_task(background_mode))
                self.assertEqual(scheduled, self.mode_of(page_task(**PAGE_CHATS[name])))
                self.assertEqual(scheduled, policy.MODES[background_mode])

    def test_each_schedule_mode_leaves_the_question_to_a_person(self):
        """on-request with the user as reviewer: Codex asks, and no reviewer model answers for the person."""
        for name, background_mode in SCHEDULE_MODES.items():
            with self.subTest(mode=name):
                settings = self.mode_of(scheduled_task(background_mode))
                self.assertEqual((settings["approval_policy"], settings["approvals_reviewer"]), ("on-request", "user"))


def codex_requests(thread, turn):
    """Codex's three requests that need a yes, by kind: the messages it sends for each, the request itself last."""
    context = {"threadId": thread, "turnId": turn}
    return {
        "tool": [{"id": 71, "method": "mcpServer/elicitation/request", "params": {
            **context, "serverName": "home_assistant_call", "mode": "form",
            "message": QUESTION, "requestedSchema": {"type": "object", "properties": {}},
            "_meta": {"codex_approval_kind": "mcp_tool_call", "persist": ["session", "always"],
                      "tool_params": tool_params()}}}],
        "command": [{"id": 72, "method": COMMAND_APPROVAL, "params": {
            **context, "itemId": "command", "startedAtMs": 1, "command": "touch /other/file", "cwd": "/homeassistant",
            "reason": "Make a file"}}],
        "file_change": [
            {"method": "item/started", "params": {**context, "item": {
                "id": "change", "type": "fileChange", "status": "inProgress",
                "changes": [{"path": "/other/file.yaml", "kind": {"type": "update"}, "diff": "-old\n+new"}]}}},
            {"id": 73, "method": FILE_APPROVAL, "params": {**context, "itemId": "change", "startedAtMs": 1}}],
    }


def asking(kind, changes=None, **params):
    """Codex's messages for one request of this kind, with these fields in place of the usual ones."""
    messages = codex_requests("thread", "turn")[kind]
    messages[-1]["params"].update(params)
    if changes:
        messages[0]["params"]["item"]["changes"] = changes
    return messages


def tool_meta(arguments, **fields):
    """The _meta of Codex's question before a tool call with these arguments."""
    return {"codex_approval_kind": "mcp_tool_call", "tool_params": arguments, **fields}


# Codex's question before a call of the tool that changes an app (add-on).
APP_QUESTION = 'Allow the home_assistant_call MCP server to run tool "app"?'


# Each refused step: Codex's messages, the texts its words hold, and the texts they do not hold.
REFUSED_STEPS = {
    "a command": (asking("command", command="touch /other/one"), ["touch /other/one"], ["shown below"]),
    "another command": (asking("command", command="touch /other/two"), ["touch /other/two"], ["shown below"]),
    "a long command with line ends and backticks": (
        asking("command", command="echo `date`\n" * 75), ["``echo `date` echo `date`", "…"], ["shown below"]),
    "a command with control characters": (
        asking("command", command="echo one\r\n\x1b[31m\u2028\u202etwo"), ["echo one", "two"], ["shown below"]),
    "a command with a credential": (
        asking("command", command="curl -H 'Authorization: Bearer invented-token' https://example.test"),
        ["curl", "[redacted]"], ["invented-token"]),
    "a missing command": (asking("command", command=None), ["command"], ["shown below", "`"]),
    "a tool with no service": (
        asking("tool", _meta=tool_meta({"note": "Porch", "level": 4})),
        ["home_assistant_call.call", '"note": "Porch"', '"level": 4'], ["shown below"]),
    "a change of an app": (
        asking("tool", message=APP_QUESTION, _meta=tool_meta({"action": "update", "slug": "example_app"})),
        ["Update the app example_app."], ["shown below"]),
    "a dashboard tool": (
        asking("tool", serverName="home_assistant_mcp",
               message='Allow the home_assistant_mcp MCP server to run tool "add_card"?',
               _meta=tool_meta({"url_path": "dashboard-test", "card": {"type": "markdown"}})),
        ["home_assistant_mcp.add_card", '"type": "markdown"'], ["shown below"]),
    "a tool of a ChatGPT app": (
        asking("tool", serverName="codex_apps", message='Allow GitHub to run tool "create_issue"?',
               _meta=tool_meta({"title": "Porch"}, connector_name="GitHub")),
        ["create_issue", '"title": "Porch"'], ["shown below"]),
    "a change of five files": (
        asking("file_change", changes=[{"path": f"/other/{n}.txt", "kind": {"type": "update"}, "diff": "+new"}
                                       for n in range(5)]),
        ["/other/0.txt", "/other/2.txt", "and 2 more"], ["/other/3.txt"]),
}
# A refused step that names a Home Assistant action: its words are those of the waiting card.
REFUSED_ACTIONS = {
    "a service call by command": asking(
        "command", command="curl -X POST http://supervisor/core/api/services/light/turn_off -d light.kitchen"),
    "a service call by tool": asking("tool"),
}


class NeedsYesTests(ModeTestCase):
    """A step that needs a yes: refused at once in a scheduled run, a waiting card when a person sent the message."""

    def confirmation_of(self, task, messages):
        """Return the words saved for this request in this task, with the worker's own redaction."""
        saved = []
        session = self.start(task, saved.append, redact=server.redact)
        for message in messages:
            session.receive(message)
        return saved[-1][-1]["confirmation"]

    def test_the_words_of_a_refused_step_stand_alone(self):
        for name, (messages, held, not_held) in REFUSED_STEPS.items():
            with self.subTest(step=name):
                refused = self.confirmation_of(scheduled_task(), messages)
                for text in held:
                    self.assertIn(text, refused["what"])
                for text in not_held:
                    self.assertNotIn(text, refused["what"])
                self.assertTrue(refused["what"].isprintable())
                self.assertLess(len(refused["what"]), 400)
                # Where and the effect, with its sentence about a hidden or cut action, are those of the waiting card.
                waiting = self.confirmation_of(page_task(), messages)
                self.assertEqual({**refused, "what": waiting["what"]}, waiting)
        for name, messages in REFUSED_ACTIONS.items():
            with self.subTest(step=name):
                self.assertEqual(self.confirmation_of(scheduled_task(), messages),
                                 self.confirmation_of(page_task(), messages))
        self.assertEqual(self.confirmation_of(page_task(), REFUSED_STEPS["a command"][0]), {
            "what": "Run one command outside the sandbox, shown below.", "where": "In /homeassistant.",
            "effect": "Only what that command does; it may read files and use the network."})

    def start(self, task, on_approvals, redact=lambda text: text):
        """Start a session as the worker does for this task, up to its running turn."""
        arguments = self.session_arguments(task)
        thread = arguments["thread_params"]
        self.writer = Transport()
        session = AppServerSession(
            self.writer, lock=threading.RLock(), thread_params=thread, turn_params=arguments["turn_params"],
            on_event=lambda event: None, on_approvals=on_approvals, on_final=lambda text: None,
            is_active=lambda: True, redact=redact, unattended=arguments["unattended"])
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {
            "thread": {"id": "thread"}, "approvalPolicy": thread["approvalPolicy"],
            "approvalsReviewer": thread["approvalsReviewer"]}})
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})
        return session

    def answers(self):
        """The worker's answers to Codex's requests."""
        return [message for message in self.writer.messages() if "result" in message]

    def test_a_scheduled_run_is_refused_every_step_at_once(self):
        for name, background_mode in SCHEDULE_MODES.items():
            saved = []
            session = self.start(scheduled_task(background_mode), saved.append)
            for kind, messages in codex_requests("thread", "turn").items():
                with self.subTest(mode=name, kind=kind):
                    for message in messages:
                        session.receive(message)
                    self.assertEqual(self.answers()[-1],
                                     {"id": messages[-1]["id"], "result": decision_result(kind, "deny")})
                    self.assertFalse(session.waiting_for_user())
                    record = saved[-1][-1]
                    self.assertEqual((record["kind"], record["status"]), (kind, "needs_yes"))
                    with self.assertRaises(LookupError):
                        session.decide(record["approval_id"], "allow")
            self.assertEqual(len(self.answers()), 3)

    def test_a_scheduled_run_is_refused_an_app_change_at_once(self):
        """The app tool asks like the call tool, so a scheduled run cannot change an app: nobody answers."""
        message = asking("tool", message=APP_QUESTION,
                         _meta=tool_meta({"action": "install", "slug": "example_app"}))[-1]
        for name, background_mode in SCHEDULE_MODES.items():
            with self.subTest(mode=name):
                saved = []
                session = self.start(scheduled_task(background_mode), saved.append)
                session.receive(message)
                self.assertEqual(self.answers(), [{"id": message["id"], "result": decision_result("tool", "deny")}])
                self.assertFalse(session.waiting_for_user())
                record = saved[-1][-1]
                self.assertEqual((record["tool"], record["status"]), ("home_assistant_call.app", "needs_yes"))
                self.assertEqual(record["confirmation"]["what"], "Install the app example_app.")
                with self.assertRaises(LookupError):
                    session.decide(record["approval_id"], "allow")

    def test_a_persons_message_waits_for_a_card(self):
        turns = [{"turn_id": "run", "task_source": "schedule", "background_mode": "default"}, {"turn_id": "own"}]
        after_run = {"turns": turns, "current_turn_id": "own"}
        chats = {"a page chat": page_task(), "a page chat after a run": page_task(**after_run),
                 "a chat a schedule opened, after its run": scheduled_task(**after_run)}
        for name, task in chats.items():
            for kind, messages in codex_requests("thread", "turn").items():
                with self.subTest(chat=name, kind=kind):
                    saved = []
                    session = self.start(task, saved.append)
                    for message in messages:
                        session.receive(message)
                    self.assertEqual((saved[-1][-1]["kind"], saved[-1][-1]["status"]), (kind, "pending"))
                    self.assertTrue(session.waiting_for_user())
                    self.assertEqual(self.answers(), [])

    def test_a_step_that_cannot_be_saved_gets_no_answer(self):
        for kind, messages in codex_requests("thread", "turn").items():
            with self.subTest(kind=kind):
                session = self.start(scheduled_task(), Mock(side_effect=OSError("disk full")))
                session.read(io.StringIO("".join(json.dumps(message) + "\n" for message in messages)))
                self.assertEqual(self.answers(), [])
                self.assertTrue(session.error)
                self.assertTrue(session.finished.is_set())


class AskingAppServer(StubAppServer):
    """Codex asks for the three steps in one turn, and ends the turn when each has an answer."""

    def start_turn(self, message):
        self.hold = True
        super().start_turn(message)
        self.waiting = set()
        for messages in codex_requests(self.session_id, self.turn_id).values():
            self.waiting.add(messages[-1]["id"])
            for request in messages:
                self.emit(**request)

    def write(self, line):
        message = json.loads(line)
        if "result" in message:
            self.waiting.discard(message["id"])
            if not self.waiting:
                self.emit(method="item/completed", params={
                    "threadId": self.session_id, "turnId": self.turn_id, "item": {
                        "id": "final", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(self.final)}})
                self.emit(method="turn/completed", params={
                    "threadId": self.session_id, "turn": {"id": self.turn_id, "status": "completed"}})
        return super().write(line)


class StoppedEarlyTests(unittest.TestCase):
    """A whole scheduled run with refused steps, from the scheduler's pass to the next run."""

    def setUp(self):
        whole_runs.RunTests.setUp(self)
        server.tasks.clear()
        worker = server.schedule_service.worker
        for target, name, value in (
                (scheduling, "SCHEDULED_RUNS", True), (worker, "schedule_timezone", lambda: "UTC"),
                (worker, "read_options", lambda: dict(self.options)), (worker, "start_background_task", Mock())):
            self.stack.enter_context(patch.object(target, name, value))

    def test_the_run_ends_says_so_once_and_the_next_one_starts(self):
        engine = server.schedule_service.engine()
        engine.store.save(proposal(name="Evening check"), owner=True, now=NOW)
        engine.tick(NOW + 3601)
        (task_id, task), = server.tasks.items()
        # Codex ends with a question; with a refused step that must not leave the run waiting either.
        codex = AskingAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", {
            "status": "needs_input", "summary": "Three steps are left.", "question": "Shall I do them?", "details": ""})
        with patch.object(server.subprocess, "Popen", return_value=codex):
            server.run_task(task_id, task["prompt"])
        server.active_task_runners.discard(task_id)  # The runner thread does this after run_task.
        engine.tick(NOW + 7300)

        task = server.tasks[task_id]
        self.assertEqual(task["status"], "completed")
        steps = task["turns"][0]["needs_yes"]
        self.assertEqual([step["approval_id"] for step in steps], [item["approval_id"] for item in task["approvals"]])
        self.assertEqual({frozenset(step) for step in steps}, {frozenset({"approval_id", "what", "where", "effect"})})
        self.assertEqual(len(steps), 3)
        runs = {run["task_id"]: run["status"] for run in engine.store.runs()}
        self.assertEqual(runs.pop(task_id), "stopped_early")
        self.assertEqual(len(runs), 1)
        self.assertEqual(server.schedule_service.worker.start_background_task.call_count, 2)
        server.notify.assert_called_once()
        self.assertIn("Evening check", server.notify.call_args.args[1])
        self.assertIn("stopped early", server.notify.call_args.args[1])


class KeptDifferenceTests(ModeTestCase):
    """What still differs between a scheduled run and a chat on the page; each is a limit the app makes."""

    def test_a_schedule_offers_default_and_read_only_only(self):
        """A schedule cannot be saved in Auto-review or Full access."""
        spec = {"type": "interval", "minutes": 60}
        for mode in ("auto-review", "full-access"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "Mode must be default or read-only"):
                scheduling.validate({"name": "Evening check", "prompt": "Check the doors.", "mode": mode,
                                     "spec": spec}, 0)

    def test_a_scheduled_run_never_runs_in_full_access_or_auto_review(self):
        """Even with the Full access switch on and the mode saved on the task, the run uses Default.

        So Codex always asks before a call in a scheduled run, and the call is refused. In a Full access chat on the
        page Codex does not ask (approval policy "never"); a scheduled run cannot be put in that mode.
        """
        self.full_access.return_value = True
        for mode in ("full-access", "auto-review"):
            with self.subTest(mode=mode):
                self.assertEqual(self.mode_of(page_task(permission_mode=mode)), policy.MODES[mode])
                self.assertEqual(self.mode_of(scheduled_task(permission_mode=mode)), policy.MODES["default"])

    def test_a_scheduled_runs_question_sends_no_notification(self):
        """A scheduled run with a refused step notifies when it ends; a question alone does not."""
        for name, task, notified in (("schedule", scheduled_task(), False), ("page", page_task(), True)):
            with self.subTest(task=name), patch.dict(server.tasks, {"t": task}, clear=True), \
                    patch.object(server, "notify_question") as notify:
                server.notify_task_outcome("t", "needs_input", "", question="Which door?")
                self.assertEqual(notify.called, notified)


if __name__ == "__main__":
    unittest.main()
