"""A scheduled run may send a short list of read-only actions without a card, and each exchange names its real mode.

Nobody watches the page during a scheduled run, so a card before a read (a calendar's events, a forecast) stalled the
run until someone opened the chat. unattended_reads.UNATTENDED_READS lists the actions an unattended exchange may send
through home_assistant_call without a card; each only answers with data. Everything else still waits for a person,
and an exchange a person started is unchanged. The page also shows the mode each exchange really ran in: a scheduled
run in a Full access chat runs in Ask for approval, and before this nothing said so.
"""
from __future__ import annotations

import io
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import hass_mcp
import unattended_reads
from approvals import AppServerSession
from test_approvals import Transport
from test_tool_card import QUESTION


def calendar_read(**overrides):
    """An invented calendar read as Codex sends it to the call tool."""
    arguments = {"service": "calendar.get_events", "target": {"entity_id": "calendar.family"},
                 "data": {"duration": {"hours": 24}}}
    arguments.update(overrides)
    return arguments


class SessionCase(unittest.TestCase):
    """One live exchange, attended or not, that receives Codex's question before a tool call."""

    def start(self, *, unattended):
        self.writer = Transport()
        self.saved = []
        self.session = AppServerSession(
            self.writer, lock=threading.RLock(),
            thread_params={"sandbox": "workspace-write", "approvalPolicy": "on-request", "approvalsReviewer": "user"},
            turn_params={"input": [{"type": "text", "text": "Summarize the day"}]},
            on_event=lambda event: None, on_approvals=self.saved.append, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text.replace("hidden-secret", "[redacted]"),
            unattended=unattended,
        )
        self.session.start()
        self.session.receive({"id": "worker-1", "result": {}})
        self.session.receive({"id": "worker-2", "result": {
            "thread": {"id": "thread"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
        self.session.receive({"id": "worker-3", "result": {"turn": {"id": "turn"}}})

    def ask(self, arguments, *, server_name="home_assistant_call", message=QUESTION):
        """Send Codex's question before a tool call; return the worker's answers and its log text."""
        before = len(self.writer.messages())
        log = io.StringIO()
        with redirect_stdout(log):
            self.session.receive({"id": 7, "method": "mcpServer/elicitation/request", "params": {
                "threadId": "thread", "turnId": "turn", "serverName": server_name, "mode": "form",
                "message": message, "requestedSchema": {"type": "object", "properties": {}},
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": arguments}}})
        return self.writer.messages()[before:], log.getvalue()

    def record(self):
        return self.saved[-1][-1]

    def assert_card_waits(self, answers):
        self.assertEqual(answers, [])  # Codex has no answer, so the call has not run.
        self.assertEqual(self.record()["status"], "pending")
        self.assertTrue(self.session.waiting_for_user())


class UnattendedReadTests(SessionCase):
    """In an unattended exchange a listed read runs at once; anything else still gets its card."""

    def setUp(self):
        self.start(unattended=True)

    def test_the_list_is_the_two_reads_and_nothing_else(self):
        """A new entry needs its own review: what it can return, and why it changes nothing."""
        self.assertEqual(unattended_reads.UNATTENDED_READS, frozenset({"calendar.get_events", "weather.get_forecasts"}))

    def test_each_listed_read_is_allowed_once_without_a_card(self):
        for arguments in (calendar_read(), {"service": "weather.get_forecasts",
                                            "target": {"entity_id": "weather.home"}, "data": {"type": "hourly"}}):
            with self.subTest(service=arguments["service"]):
                self.start(unattended=True)
                answers, log = self.ask(arguments)
                self.assertEqual(answers, [{"id": 7, "result": {"action": "accept", "content": None, "_meta": None}}])
                record = self.record()
                self.assertEqual((record["status"], record["decided_by"], record["tool"]),
                                 ("allowed", {"kind": "unattended_read"}, "home_assistant_call.call"))
                self.assertIn(arguments["service"], record["note"])
                self.assertEqual(record["allowed_for"], "Allowed without asking")
                self.assertFalse(self.session.waiting_for_user())
                self.assertEqual(log.strip(), "Tool call home_assistant_call.call allowed without a card: "
                                              f"{arguments['service']} is an unattended read.")

    def test_the_next_read_is_decided_on_its_own(self):
        """No grant carries over: a write after a listed read still waits for its card."""
        self.ask(calendar_read())
        self.start(unattended=True)
        answers, _ = self.ask({"service": "light.turn_off", "target": {"entity_id": "light.porch"}})
        self.assert_card_waits(answers)

    def test_an_action_that_changes_the_house_still_waits_for_a_person(self):
        for service in ("light.turn_off", "notify.notify", "tts.speak", "automation.reload", "homeassistant.restart",
                        "calendar.create_event", "todo.get_items", "weather.reload"):
            with self.subTest(service=service):
                self.start(unattended=True)
                self.assert_card_waits(self.ask({"service": service})[0])

    def test_a_near_spelling_of_a_listed_read_gets_a_card(self):
        for service in ("Calendar.get_events", "calendar.get_events ", " calendar.get_events", "calendar.get_events\n",
                        "calendar.get_event", "calendar.get_events_all", "weather.get_forecast", "calendar.GET_EVENTS",
                        "calendar/get_events", "calendar.get_events,light.turn_off"):
            with self.subTest(service=service):
                self.start(unattended=True)
                self.assert_card_waits(self.ask(calendar_read(service=service))[0])

    def test_a_service_that_is_not_text_gets_a_card(self):
        for service in (None, ["calendar.get_events"], {"calendar.get_events": True}, 1):
            with self.subTest(service=service):
                self.start(unattended=True)
                self.assert_card_waits(self.ask(calendar_read(service=service))[0])

    def test_a_listed_read_with_another_field_gets_a_card(self):
        """name makes the worker look up an entity first; an unknown field is refused later. Neither runs unasked."""
        for extra in ({"name": "family calendar"}, {"return_response": False}, {"path": "/api/services/light/turn_on"}):
            with self.subTest(extra=extra):
                self.start(unattended=True)
                self.assert_card_waits(self.ask(calendar_read(**extra))[0])

    def test_arguments_that_are_not_an_object_get_no_automatic_answer(self):
        for arguments in (None, "calendar.get_events", ["calendar.get_events"]):
            with self.subTest(arguments=arguments):
                self.start(unattended=True)
                answers, _ = self.ask(arguments)
                self.assertEqual(answers, [])
                self.assertFalse(self.record()["can_allow"])

    def test_a_read_whose_arguments_were_redacted_gets_a_card(self):
        """The card can only be denied when the page cannot show the whole call; that holds here too."""
        answers, _ = self.ask(calendar_read(data={"note": "hidden-secret"}))
        self.assertEqual(answers, [])
        self.assertFalse(self.record()["can_allow"])

    def test_the_same_service_through_another_tool_gets_a_card(self):
        """Only the plain call tool is listed; a write tool of the bundled Home Assistant MCP server always asks."""
        tool = sorted(hass_mcp.WRITE_TOOLS)[0]
        message = f'Allow the {hass_mcp.SERVER_NAME} MCP server to run tool "{tool}"?'
        answers, _ = self.ask(calendar_read(), server_name=hass_mcp.SERVER_NAME, message=message)
        self.assert_card_waits(answers)

    def test_a_question_that_only_looks_like_the_call_tool_is_still_declined(self):
        answers, _ = self.ask(calendar_read(), server_name="other_server",
                              message='Allow the other_server MCP server to run tool "call"?')
        self.assertEqual(answers, [{"id": 7, "result": {"action": "decline"}}])


class AttendedTests(SessionCase):
    """An exchange that a person started asks before every call, the listed reads included."""

    def test_a_listed_read_in_a_page_chat_waits_for_its_card(self):
        for unattended in (False, "yes", 1):
            with self.subTest(unattended=unattended):
                self.start(unattended=unattended)
                self.assert_card_waits(self.ask(calendar_read())[0])

    def test_the_session_is_attended_unless_told(self):
        session = AppServerSession(
            Transport(), lock=threading.RLock(), thread_params={}, turn_params={}, on_event=print,
            on_approvals=print, on_final=print, is_active=lambda: True, redact=str)
        self.assertFalse(session.unattended)


def scheduled_task(**fields):
    return {"task_id": "t", "status": "running", "task_source": "schedule", "background_mode": "default",
            "chat_settings": server.DEFAULT_CHAT_SETTINGS, "current_turn_id": "turn1",
            "turns": [{"turn_id": "turn1", "message": "Check the calendar"}], **fields}


def page_task(**fields):
    return {"task_id": "t", "status": "running", "chat_settings": server.DEFAULT_CHAT_SETTINGS,
            "current_turn_id": "turn1", "turns": [{"turn_id": "turn1", "message": "Check the calendar"}], **fields}


class ServerTests(unittest.TestCase):
    """create_approval_session tells the session whether nobody is there, and marks the mode the exchange runs in."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.switch = self.enterContext(patch.object(server.full_access, "is_on", return_value=True))

    def launch(self, task, app_options=None):
        process = type("Process", (), {"stdin": Mock(), "poll": lambda _: None})()
        with patch.object(server, "tasks", {"t": task}), \
                patch.object(server, "read_options", return_value=app_options or {}), \
                patch.object(server, "AppServerSession") as session:
            server.create_approval_session("t", process, "Check the calendar", self.root / "final", None, {},
                                           server.task_options("t"))
        return session.call_args.kwargs["unattended"], task["turns"][-1].get("run_mode")

    def test_a_scheduled_run_is_unattended_and_names_its_mode(self):
        self.assertEqual(self.launch(scheduled_task()), (True, "default"))

    def test_a_scheduled_run_in_a_full_access_chat_is_marked_as_ask_for_approval(self):
        self.assertEqual(self.launch(scheduled_task(permission_mode="full-access")), (True, "default"))

    def test_a_read_only_schedule_is_marked_read_only(self):
        self.assertEqual(self.launch(scheduled_task(background_mode="read-only")), (True, "read-only"))

    def test_a_page_chat_is_attended_and_names_its_own_mode(self):
        for mode in ("default", "auto-review", "full-access", "read-only"):
            with self.subTest(mode=mode):
                self.assertEqual(self.launch(page_task(permission_mode=mode)), (False, mode))

    def test_full_access_with_the_switch_off_is_marked_as_ask_for_approval(self):
        self.switch.return_value = False
        self.assertEqual(self.launch(page_task(permission_mode="full-access")), (False, "default"))

    def test_an_app_sandbox_of_read_only_marks_the_exchange_read_only(self):
        for mode in ("default", "auto-review"):
            with self.subTest(mode=mode):
                self.assertEqual(self.launch(page_task(permission_mode=mode), {"codex_sandbox": "read-only"}),
                                 (False, "read-only"))

    def test_the_mode_settings_themselves_are_unchanged(self):
        """Auto-review narrowed to read-only keeps its reviewer; only the page's name for the mode is new."""
        with patch.object(server, "tasks", {"t": page_task(permission_mode="auto-review")}):
            self.assertEqual(server.task_mode_settings("t", {"codex_sandbox": "read-only"}),
                             server.protected_policy.mode_settings("auto-review", "read-only"))

    def test_an_older_exchange_keeps_no_mode_it_did_not_run_in(self):
        """Only the current exchange is marked; a stale current_turn_id marks nothing."""
        task = page_task(current_turn_id="gone")
        self.assertEqual(self.launch(task), (False, None))


if __name__ == "__main__":
    unittest.main()
