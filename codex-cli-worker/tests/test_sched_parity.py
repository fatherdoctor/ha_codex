"""A scheduled run is a normal chat with nobody there: the same tools, but a step that needs a yes is refused.

The owner's rule: a schedule wakes a chat, and that chat can do what a chat on the page can do in the same
permission mode. A scheduled run starts Codex with the page's command line, including Home Assistant MCP. The
worker handles approval requests using the run's permission mode. On the page Codex's question waits for a person. In a
scheduled run it is recorded and refused at once, so the run ends, says what needs a yes, and never holds back the next
run. In Full access no step needs a yes, on the page or in a scheduled run.

KeptDifferenceTests holds the differences that remain between a scheduled run and a chat on the page. Each one is
a limit the app makes; removing one changes a test there.
"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import hass_mcp
import policy
import scheduling
import test_backups as whole_runs
import tool_threads
from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer
from approvals import COMMAND_APPROVAL, FILE_APPROVAL, AppServerSession, decision_result
from ha_data import DataError
from test_approvals import Transport
from test_scheduling import NOW, proposal
from test_tool_card import QUESTION, tool_params

THREAD = "33333333-2222-4333-8444-555555555555"
# What a schedule's mode saves on its run's task (schedule_api.Worker.submit), by the name the page shows.
SCHEDULE_MODES = {"Ask for approval": "default", "Approve for me": "auto-review", "Read only": "read-only",
                  "Full access": "full-access"}
# What a chat on the page saves on its task for the same mode.
PAGE_CHATS = {"Ask for approval": {"permission_mode": "default"}, "Approve for me": {"permission_mode": "auto-review"},
              "Read only": {"permission_mode": "read-only"}, "Full access": {"permission_mode": "full-access"}}
# The modes in which Codex's question goes to a person.
PERSON_MODES = ("default", "read-only")


def scheduled_task(background_mode="default", **fields):
    """A task as a schedule starts it: its source is the schedule, and its mode is the schedule's."""
    return {"task_id": "t", "turns": [], "status": "running", "task_source": "schedule",
            "background_mode": background_mode, "chat_settings": server.DEFAULT_CHAT_SETTINGS, **fields}


def page_task(**fields):
    """A task as the chat page starts it."""
    return {"task_id": "t", "turns": [], "status": "running", "chat_settings": server.DEFAULT_CHAT_SETTINGS,
            **fields}


class Launched(BaseException):
    """Stops run_task at the moment it starts Codex, so the test can read what it would have started."""


class LaunchParityTests(unittest.TestCase):
    """run_task starts a scheduled run with the command line of a chat on the page."""

    def launch(self, task_source):
        """Run run_task up to the moment it starts Codex; return the command line, the environment and the exchange."""
        task = {"task_id": "t", "turns": [], "status": "queued", "task_source": task_source,
                "chat_settings": server.DEFAULT_CHAT_SETTINGS}
        started = {}

        def popen(args, env, **_):
            started.update(args=args, env=env)
            raise Launched

        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        replaced = {
            "tasks": {"t": task}, "get_run_dir": temp,
            "read_options": {}, "task_options": {}, "codex_backup_dir": None, "model_pin_error": "",
            "sandbox_readiness": {"required": False, "ready": True},
        }
        quiet = ("record_diagnostic", "write_task_log", "update_task", "note_task_sign_in", "start_activity",
                 "start_phase")
        with ExitStack() as stack:
            # Beginning an exchange saves the chat through the store, so the store's folders are the test's own.
            stack.enter_context(isolated_app_folders(server, temp))
            for name, value in replaced.items():
                if name == "tasks":
                    stack.enter_context(patch.dict(server.state.tasks, value, clear=True))
                else:
                    stack.enter_context(patch.object(server, name, return_value=value))
            for name in quiet:
                stack.enter_context(patch.object(server, name))
            # Switching the documentation copy is one method of the worker's documentation object.
            stack.enter_context(patch.object(server.ha_docs, "prepare"))
            stack.enter_context(patch.object(server.ha_data, "set_exchange_info"))
            stack.enter_context(patch.object(server.subprocess, "Popen", side_effect=popen))
            with self.assertRaises(Launched):
                server.run_task("t", "Turn off the kitchen ceiling.")
            # run_task began this chat's data exchange before it started Codex.
            started["begun"] = "t" in server.ha_data.capabilities
        # The worker's data service is one instance for every chat, so this exchange ends with the test.
        self.addCleanup(server.ha_data.end, task["task_id"])
        return started

    def test_a_scheduled_run_starts_with_the_page_chats_command_line(self):
        self.assertEqual(self.launch("schedule")["args"], self.launch("page")["args"])

    def test_a_scheduled_run_is_begun_and_holds_no_key(self):
        started = self.launch("schedule")
        self.assertTrue(started["begun"])
        self.assertNotIn("HA_CALL_CAPABILITY", started["env"])
        self.assertNotIn("CAPABILITY", " ".join(started["args"]))


class WorkerGateTests(unittest.TestCase):
    """The data socket serves a scheduled run's exchange_info under the same conditions as a page chat's."""

    def setUp(self):
        patcher = patch.dict(server.state.tasks, {"run": scheduled_task(task_id="run", current_turn_id="turn")}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        server.ha_data.begin("run")
        self.addCleanup(server.ha_data.end, "run")
        server.ha_data.set_exchange_info("run", {"backup_folder": "example-folder"})
        tool_threads.CHATS.bind("run", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "run")

    def exchange(self):
        """One exchange_info request of a scheduled run. The worker's data socket answers a request of a chat with no
        running exchange (ha_data.HomeAssistantData.serve) with one "unavailable" line."""
        try:
            return server.ha_data.dispatch({"operation": "exchange_info", "thread_id": THREAD})
        except DataError as error:
            self.assertEqual(str(error), "No running exchange for this chat")
            return {"status": "unavailable", "message": "Invalid or expired data request"}

    def test_a_running_scheduled_run_reads_its_exchange_info(self):
        answer = self.exchange()
        self.assertEqual((answer["status"], answer["operation"]), ("observed", "exchange_info"))
        self.assertEqual(answer["backup_folder"], "example-folder")

    def test_a_scheduled_run_that_ended_reads_nothing(self):
        server.ha_data.end("run")
        self.assertEqual(self.exchange(), {"status": "unavailable", "message": "Invalid or expired data request"})

    def test_a_cancelled_scheduled_run_reads_nothing(self):
        server.state.tasks["run"]["cancellation_requested"] = True
        self.assertEqual(self.exchange(), {"status": "unavailable", "message": "Invalid or expired data request"})


class ModeTestCase(unittest.TestCase):
    """Reads the Codex settings the worker would start a task's exchange with."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.full_access = self.enterContext(patch.object(server.full_access, "is_on", return_value=False))

    def session_arguments(self, task, app_options=None):
        """Return the named arguments create_approval_session gives the session of this task."""
        process = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.dict(server.state.tasks, {"t": task}, clear=True), \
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
        self.full_access.return_value = True
        for name, background_mode in SCHEDULE_MODES.items():
            with self.subTest(mode=name):
                scheduled = self.mode_of(scheduled_task(background_mode))
                self.assertEqual(scheduled, self.mode_of(page_task(**PAGE_CHATS[name])))
                self.assertEqual(scheduled, policy.MODES[background_mode])

    def test_only_approve_for_me_leaves_the_question_to_a_reviewer_model(self):
        """The others run on-request with the user as reviewer. In Full access the worker itself allows each step, and
        only a tool's own question is for a person; the sandbox tells that mode from the other two."""
        self.full_access.return_value = True
        for name, background_mode in SCHEDULE_MODES.items():
            with self.subTest(mode=name):
                settings = self.mode_of(scheduled_task(background_mode))
                asks = (settings["approval_policy"], settings["approvals_reviewer"])
                self.assertEqual(settings, policy.MODES[background_mode])
                self.assertEqual(asks, ("on-request", "auto_review" if background_mode == "auto-review" else "user"))
                self.assertEqual(settings["sandbox"] == "danger-full-access", background_mode == "full-access")

    def test_a_persons_message_in_a_chat_a_schedule_opened_runs_in_the_chats_mode(self):
        """The schedule's mode is for its run only: a wider or a narrower one does not change the person's message."""
        self.full_access.return_value = True
        for background_mode in SCHEDULE_MODES.values():
            turns = [{"turn_id": "run", "task_source": "schedule", "background_mode": background_mode},
                     {"turn_id": "own"}]
            run = scheduled_task(background_mode, turns=turns[:1], current_turn_id="run")
            self.assertEqual(self.mode_of(run), policy.MODES[background_mode])
            for name, saved in PAGE_CHATS.items():
                with self.subTest(schedule=background_mode, chat=name):
                    after = scheduled_task(background_mode, turns=turns, current_turn_id="own", **saved)
                    self.assertEqual(self.mode_of(after), policy.MODES[saved["permission_mode"]])


def codex_requests(thread, turn):
    """Codex's three requests that need a yes, by kind: the messages it sends for each, the request itself last."""
    context = {"threadId": thread, "turnId": turn}
    return {
        "tool": [{"id": 71, "method": "mcpServer/elicitation/request", "params": {
            **context, "serverName": hass_mcp.SERVER_NAME, "mode": "form",
            "message": QUESTION, "requestedSchema": {"type": "object", "properties": {}},
            # A write tool is in the approval mode "prompt", so Codex offers no session answer.
            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": tool_params()}}}],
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


# Codex's question before a call of a write tool of the bundled Home Assistant MCP server.
RESTART_QUESTION = f'Allow the {hass_mcp.SERVER_NAME} MCP server to run tool "restart_ha"?'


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
    "a service call with no domain or service": (
        asking("tool", _meta=tool_meta({"note": "Porch", "level": 4})),
        [f"{hass_mcp.SERVER_NAME}.call_service_tool", '"note": "Porch"', '"level": 4'], ["shown below"]),
    "a restart of the host": (
        asking("tool", message=RESTART_QUESTION, _meta=tool_meta({})),
        ["Restart Home Assistant."], ["shown below"]),
    "a dashboard tool": (
        asking("tool", serverName=hass_mcp.SERVER_NAME,
               message=f'Allow the {hass_mcp.SERVER_NAME} MCP server to run tool "add_card"?',
               _meta=tool_meta({"url_path": "dashboard-test", "card": {"type": "markdown"}})),
        [f"{hass_mcp.SERVER_NAME}.add_card", '"type": "markdown"'], ["shown below"]),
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

    def test_a_scheduled_run_in_full_access_is_allowed_every_step_at_once(self):
        """Full access asks for no step, so nothing is recorded, nothing waits and the run goes on."""
        self.full_access.return_value = True
        saved = []
        session = self.start(scheduled_task("full-access"), saved.append)
        steps = {**codex_requests("thread", "turn"), "restart": asking("tool", message=RESTART_QUESTION, _meta=tool_meta({}))}
        for name, messages in steps.items():
            with self.subTest(step=name):
                for message in messages:
                    session.receive(message)
                kind = "tool" if name == "restart" else name
                self.assertEqual(self.answers()[-1],
                                 {"id": messages[-1]["id"], "result": decision_result(kind, "allow")})
                self.assertFalse(session.waiting_for_user())
        self.assertEqual((len(self.answers()), saved), (len(steps), []))

    def test_a_scheduled_run_is_refused_every_step_at_once(self):
        """In each mode but Full access, for a request that reaches the worker."""
        for name, background_mode in SCHEDULE_MODES.items():
            if background_mode == "full-access":
                continue  # The test above holds that mode.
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

    def test_a_scheduled_run_is_refused_a_restart_at_once(self):
        """A question about another write tool that reaches the worker is refused like the service call's."""
        message = asking("tool", message=RESTART_QUESTION, _meta=tool_meta({}))[-1]
        for name, background_mode in SCHEDULE_MODES.items():
            if background_mode == "full-access":
                continue  # Allowed at once there, as each other step.
            with self.subTest(mode=name):
                saved = []
                session = self.start(scheduled_task(background_mode), saved.append)
                session.receive(message)
                self.assertEqual(self.answers(), [{"id": message["id"], "result": decision_result("tool", "deny")}])
                self.assertFalse(session.waiting_for_user())
                record = saved[-1][-1]
                self.assertEqual((record["tool"], record["status"]), (f"{hass_mcp.SERVER_NAME}.restart_ha", "needs_yes"))
                self.assertEqual(record["confirmation"]["what"], "Restart Home Assistant.")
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
    """A whole scheduled run with refused steps or a question, from the scheduler's pass to the next run."""

    def setUp(self):
        whole_runs.RunTests.setUp(self)
        server.state.tasks.clear()
        worker = server.schedule_service.worker
        for target, name, value in (
                (scheduling, "SCHEDULED_RUNS", True), (worker, "schedule_timezone", lambda: "UTC"),
                (worker, "read_options", lambda: dict(self.options)), (worker, "start_background_task", Mock())):
            self.stack.enter_context(patch.object(target, name, value))

    def test_the_run_ends_says_so_once_and_the_next_one_starts(self):
        engine = server.schedule_service.engine()
        engine.store.save(proposal(name="Evening check"), owner=True, now=NOW)
        engine.tick(NOW + 3601)
        (task_id, task), = server.state.tasks.items()
        # Codex ends with a question; with a refused step that must not leave the run waiting either.
        codex = AskingAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", {
            "status": "needs_input", "summary": "Three steps are left.", "question": "Shall I do them?", "details": ""})
        with patch.object(server.subprocess, "Popen", return_value=codex):
            server.run_task(task_id, task["prompt"])
        server.state.active_task_runners.discard(task_id)  # The runner thread does this after run_task.
        engine.tick(NOW + 7300)

        task = server.state.tasks[task_id]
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

    def test_a_run_with_only_a_question_ends_says_so_once_and_the_next_one_starts(self):
        """No step is refused here: the ask_owner question alone must not hold back the schedule."""
        engine = server.schedule_service.engine()
        engine.store.save(proposal(name="Evening check"), owner=True, now=NOW)
        engine.tick(NOW + 3601)
        (task_id, task), = server.state.tasks.items()
        question = "Which door shall I check?"
        codex = StubAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", {
            "status": "completed", "summary": "Two doors are open.", "question": "", "details": ""}, items=[{
                "id": "ask", "type": "mcpToolCall", "server": "home_assistant_data", "tool": "ask_owner",
                "status": "completed", "arguments": {"question": question, "choices": ["Front", "Back"]}}])
        with patch.object(server.subprocess, "Popen", return_value=codex):
            server.run_task(task_id, task["prompt"])
        server.state.active_task_runners.discard(task_id)  # The runner thread does this after run_task.
        engine.tick(NOW + 7300)

        task = server.state.tasks[task_id]
        self.assertEqual((task["status"], task["question"], task["choices"]), ("completed", "", []))
        self.assertIn(question, task["details"])  # The chat shows it as text.
        runs = {run["task_id"]: run["status"] for run in engine.store.runs()}
        self.assertEqual(runs.pop(task_id), "completed")
        self.assertEqual(len(runs), 1)
        self.assertEqual(server.schedule_service.worker.start_background_task.call_count, 2)
        server.notify.assert_called_once()
        for text in ("Evening check", question):
            self.assertIn(text, server.notify.call_args.args[1])
        self.assertNotIn("stopped early", server.notify.call_args.args[1])

    def test_a_saved_full_access_schedule_follows_the_switch_at_each_run(self):
        engine = server.schedule_service.engine()
        engine.store.save(proposal(mode="full-access"), owner=True, now=NOW)
        for now, switch, expected in ((NOW + 3601, False, "default"), (NOW + 7300, True, "full-access")):
            with self.subTest(switch=switch), patch.object(server.full_access, "is_on", return_value=switch):
                engine.tick(now)
                (task_id,) = [key for key, task in server.state.tasks.items() if task["status"] == "queued"]
                self.assertEqual(server.task_mode_settings(task_id), policy.MODES[expected])
                self.assertEqual(engine.store.schedules()[0]["mode"], "full-access")
                server.update_task(task_id, status="completed")
                server.state.active_task_runners.discard(task_id)


class KeptDifferenceTests(ModeTestCase):
    """What still differs between a scheduled run and a chat on the page; each is a limit the app makes."""

    def test_the_owner_saves_each_mode_and_codex_only_the_two_narrow_ones(self):
        """A wakeup that Codex sets runs with no person's yes, so Codex cannot name one of the two wider modes."""
        for mode in SCHEDULE_MODES.values():
            with self.subTest(mode=mode):
                self.assertEqual(scheduling.validate(proposal(mode=mode), NOW, owner=True)["mode"], mode)
                if mode in PERSON_MODES:
                    self.assertEqual(scheduling.validate(proposal(mode=mode), NOW)["mode"], mode)
                else:
                    with self.assertRaisesRegex(ValueError, "Mode must be default or read-only"):
                        scheduling.validate(proposal(mode=mode), NOW)

    def test_a_scheduled_run_never_takes_the_wider_mode_of_its_chat(self):
        """The run uses the schedule's mode, here Ask for approval, also with the Full access switch on.

        The chat's own mode, saved on the task, is for the messages of a person. Only the owner can give a run a wider
        mode, by saving it on the schedule.
        """
        self.full_access.return_value = True
        for mode in ("full-access", "auto-review"):
            with self.subTest(mode=mode):
                self.assertEqual(self.mode_of(page_task(permission_mode=mode)), policy.MODES[mode])
                self.assertEqual(self.mode_of(scheduled_task(permission_mode=mode)), policy.MODES["default"])

    def test_a_scheduled_runs_question_sends_a_notice_that_waits_for_no_answer(self):
        """A page chat's question waits, with its choices (notify_question). A run has ended: one plain notice."""
        for name, task, waits in (("schedule", scheduled_task(), False), ("page", page_task(), True)):
            with self.subTest(task=name), patch.dict(server.state.tasks, {"t": task}, clear=True), \
                    patch.object(server, "schedule_name", return_value="Evening check"), \
                    patch.object(server.notices_engine, "schedule_name", return_value="Evening check"), \
                    patch.object(server, "notify") as notice, patch.object(server, "notify_question") as question:
                server.notify_task_outcome("t", "needs_input", "", question="Which door?", choices=["Front", "Back"])
                self.assertEqual((question.call_count, notice.call_count), (1, 0) if waits else (0, 1))


if __name__ == "__main__":
    unittest.main()
