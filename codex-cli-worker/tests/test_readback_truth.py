"""Tests for post-call entity readback polling and truthful final answers."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: puts codex-cli-worker on sys.path.

# isort: split
import ha_call
import ha_client
import requests
import tool_threads
import verification
from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer
from chat_stores import chat_store

THREAD_ID = "44444444-5555-4666-8777-888888888888"
ENTITY_ID = "light.office_overhead"
FRIENDLY_NAME = "Office Overhead Light"


class _FakeHttpResponse:
    """Minimal HTTP response double for mocked Home Assistant service calls."""

    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else []
        self.text = json.dumps(self._payload) if text is None else text

    def json(self):
        return self._payload


class _MockHomeAssistant:
    """Mock Home Assistant state store whose target entity can flip after a configured delay."""

    def __init__(self, flip_delay_seconds=None):
        self.flip_delay_seconds = flip_delay_seconds
        self.lock = threading.Lock()
        self.call_sent_at = None
        self.service_calls = []
        self.state_reads = []

    def current_state(self):
        with self.lock:
            sent_at = self.call_sent_at
        if sent_at is None or self.flip_delay_seconds is None:
            return "off"
        if time.monotonic() - sent_at >= self.flip_delay_seconds:
            return "on"
        return "off"

    def entity_payload(self):
        return {
            "entity_id": ENTITY_ID,
            "state": self.current_state(),
            "attributes": {"friendly_name": FRIENDLY_NAME, "supported_color_modes": ["brightness"]},
        }

    def fetch_states(self, path, _token):
        if path == "/states":
            return [self.entity_payload()]
        if path == f"/states/{ENTITY_ID}":
            row = self.entity_payload()
            with self.lock:
                self.state_reads.append((time.monotonic(), row["state"]))
            return row
        raise ValueError(f"Unexpected state path: {path}")

    def read_limited(self, _token, _method, path, **_kwargs):
        if path == f"/states/{ENTITY_ID}":
            return 200, json.dumps(self.entity_payload()).encode("utf-8")
        if path == "/states":
            return 200, json.dumps([self.entity_payload()]).encode("utf-8")
        return 404, b'{"message":"Not found"}'

    def post_service(self, url, **_kwargs):
        with self.lock:
            self.call_sent_at = time.monotonic()
            self.service_calls.append(url)
        return _FakeHttpResponse(200, [self.entity_payload()])


def calls_over(tasks=None):
    """Return a chat call tool over a store holding tasks, with an invented token."""
    return ha_call.HomeAssistantCall(chat_store(tasks or {"t1": {"status": "running"}}), lambda: "mock-token")


def light_row(state, entity_id=ENTITY_ID):
    """Return a state row as Home Assistant answers it for the office light."""
    return {"entity_id": entity_id, "state": state, "attributes": {"friendly_name": FRIENDLY_NAME}}


class FakeClock:
    """A monotonic clock that moves only when the code under test sleeps."""

    def __init__(self, start=100.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def patches(self):
        return (patch.object(ha_call.time, "monotonic", self.monotonic), patch.object(ha_call.time, "sleep", self.sleep))


class ExpectedStateTests(unittest.TestCase):
    """The state a service should leave behind, or None when it has no one outcome."""

    def test_expected_state_covers_known_outcomes_and_leaves_the_rest_alone(self):
        cases = [
            ("light.turn_on", {}, "light.office_overhead", "on"),
            ("light.turn_off", {}, "light.office_overhead", "off"),
            ("switch.turn_on", {}, "switch.desk_lamp", "on"),
            ("fan.turn_off", {}, "fan.bedroom", "off"),
            ("homeassistant.turn_on", {}, "light.hallway", "on"),
            ("homeassistant.turn_off", {}, "climate.main", "off"),
            ("homeassistant.turn_on", {}, "scene.movie_time", None),
            ("scene.turn_on", {}, "scene.movie_time", None),
            ("script.turn_on", {}, "script.bedtime", None),
            ("climate.turn_on", {}, "climate.main", None),
            ("light.toggle", {}, "light.hallway", None),
            ("text.set_value", {"value": "abc"}, "text.note", None),
            ("lock.lock", {}, "lock.front_door", "locked"),
            ("lock.unlock", {}, "lock.front_door", "unlocked"),
            ("cover.open_cover", {}, "cover.garage", "open"),
            ("cover.close_cover", {}, "cover.garage", "closed"),
            ("valve.open_valve", {}, "valve.water_main", "open"),
            ("valve.close_valve", {}, "valve.water_main", "closed"),
            ("alarm_control_panel.alarm_disarm", {}, "alarm_control_panel.home", "disarmed"),
            ("alarm_control_panel.alarm_arm_away", {}, "alarm_control_panel.home", "armed_away"),
            ("climate.set_hvac_mode", {"hvac_mode": "heat"}, "climate.main", "heat"),
            ("select.select_option", {"option": "Eco+"}, "select.mode", "Eco+"),
            ("input_select.select_option", {"option": ""}, "input_select.mode", None),
        ]
        for service, body, entity_id, expected in cases:
            with self.subTest(service=service, entity_id=entity_id):
                self.assertEqual(ha_call.expected_state(service, body, entity_id), expected)

    def test_a_light_dimmed_to_zero_is_expected_off(self):
        # Home Assistant turns a light off when turn_on sets its brightness to zero.
        for body in ({"brightness": 0}, {"brightness_pct": 0}):
            with self.subTest(body=body):
                self.assertEqual(ha_call.expected_state("light.turn_on", body, ENTITY_ID), "off")
        self.assertEqual(ha_call.expected_state("light.turn_on", {"brightness_pct": 1}, ENTITY_ID), "on")

    def test_a_media_player_turned_off_has_no_one_outcome(self):
        # A media player may settle in standby or idle, so waiting for "off" would report a healthy call as failed.
        self.assertIsNone(ha_call.expected_state("media_player.turn_off", {}, "media_player.den"))
        self.assertIsNone(ha_call.expected_state("homeassistant.turn_off", {}, "media_player.den"))


class ReadBackWaitTests(unittest.TestCase):
    """read_back waits for the expected state, and for nothing else."""

    def read(self, states, expected, task_id=None, calls=None):
        """Read the office light back while fetch_states answers each state in turn; return rows, reads, clock."""
        calls = calls or calls_over()
        answers, reads, clock = iter(states), [], FakeClock()

        def fetch(path, _token):
            reads.append(path)
            state = next(answers)
            if isinstance(state, Exception):
                raise state
            return light_row(state)

        monotonic, sleep = clock.patches()
        with patch.object(ha_call, "fetch_states", fetch), monotonic, sleep:
            rows = calls.read_back(ENTITY_ID, expected, task_id)
        return rows, reads, clock

    def test_a_first_read_that_matches_does_not_wait(self):
        rows, reads, clock = self.read(["on"], {ENTITY_ID: "on"})
        self.assertEqual(rows, [light_row("on")])
        self.assertEqual(len(reads), 1)
        self.assertEqual(clock.sleeps, [])

    def test_it_reads_again_until_the_state_changes_then_stops(self):
        rows, reads, clock = self.read(["off", "off", "on"], {ENTITY_ID: "on"})
        self.assertEqual(rows[0]["state"], "on")
        self.assertEqual(len(reads), 3)
        self.assertEqual(clock.sleeps, [ha_call.READBACK_POLL_INTERVAL_SECONDS] * 2)

    def test_a_state_that_never_comes_stops_the_wait_after_the_timeout(self):
        rows, _reads, clock = self.read(["off"] * 100, {ENTITY_ID: "on"})
        self.assertEqual(rows[0]["state"], "off")
        self.assertAlmostEqual(sum(clock.sleeps), ha_call.READBACK_TIMEOUT_SECONDS, places=6)

    def test_a_state_on_its_way_ends_the_wait_at_once(self):
        # A garage door takes longer than the wait to close; "closing" is progress, not a mismatch.
        rows, reads, clock = self.read(["closing"], {ENTITY_ID: "closed"})
        self.assertEqual(rows[0]["state"], "closing")
        self.assertEqual((len(reads), clock.sleeps), (1, []))

    def test_without_an_expected_state_it_reads_once(self):
        rows, reads, _clock = self.read(["on"], {})
        self.assertEqual((rows[0]["state"], len(reads)), ("on", 1))

    def test_a_failed_read_is_tried_again(self):
        rows, reads, _clock = self.read([requests.ConnectionError("down"), "on"], {ENTITY_ID: "on"})
        self.assertEqual(rows, [light_row("on")])
        self.assertEqual(len(reads), 2)

    def test_a_failed_read_without_an_expected_state_is_tried_again_too(self):
        rows, _reads, _clock = self.read([requests.ConnectionError("down"), "on"], {})
        self.assertEqual(rows, [light_row("on")])

    def test_a_canceled_exchange_ends_the_wait(self):
        store = chat_store({"t1": {"status": "running", "cancellation_requested": True}})
        calls = ha_call.HomeAssistantCall(store, lambda: "mock-token")
        rows, reads, clock = self.read(["off"] * 100, {ENTITY_ID: "on"}, task_id="t1", calls=calls)
        self.assertEqual((rows[0]["state"], len(reads), clock.sleeps), ("off", 1, []))

    def test_only_the_entities_still_waiting_are_read_again(self):
        reads, delayed = [], iter(["off", "on"])

        def fetch(path, _token):
            reads.append(path)
            if path == "/states/light.already_on":
                return {"entity_id": "light.already_on", "state": "on", "attributes": {}}
            return {"entity_id": "light.delayed", "state": next(delayed), "attributes": {}}

        clock = FakeClock()
        monotonic, sleep = clock.patches()
        with patch.object(ha_call, "fetch_states", fetch), monotonic, sleep:
            rows = calls_over().read_back(["light.already_on", "light.delayed"],
                                          {"light.already_on": "on", "light.delayed": "on"})
        self.assertEqual([(row["entity_id"], row["state"]) for row in rows],
                         [("light.already_on", "on"), ("light.delayed", "on")])
        self.assertEqual(reads, ["/states/light.already_on", "/states/light.delayed", "/states/light.delayed"])


class DispatchReadbackTests(unittest.TestCase):
    """What a call's answer tells Codex, and the readback line the exchange keeps."""

    def setUp(self):
        self.store = chat_store({"t1": {"status": "running", "verification": []}})
        self.calls = ha_call.HomeAssistantCall(self.store, lambda: "mock-token")
        tool_threads.CHATS.bind("t1", THREAD_ID)
        self.addCleanup(tool_threads.CHATS.release, "t1")
        self.calls.begin("t1")

    def call(self, service, states, data=None, entity_id=ENTITY_ID):
        """Send one call while each read answers the next state; return the call's answer."""
        answers, clock = iter(states), FakeClock()

        def fetch(_path, _token):
            state = next(answers)
            if isinstance(state, Exception):
                raise state
            return light_row(state, entity_id)

        arguments = {"service": service, "target": {"entity_id": entity_id}}
        if data is not None:
            arguments["data"] = data
        monotonic, sleep = clock.patches()
        with patch.object(ha_call.requests, "post", return_value=_FakeHttpResponse(200, [])), \
                patch.object(ha_call, "fetch_states", fetch), monotonic, sleep:
            return self.calls.dispatch({"thread_id": THREAD_ID, "arguments": arguments})

    def test_a_confirmed_state_adds_no_warning(self):
        result = self.call("light.turn_on", ["off", "on"])
        self.assertEqual(result["readback"][0]["state"], "on")
        self.assertNotIn("message", result)
        self.assertEqual(self.calls.readback_note("t1"), f"Readback: {FRIENDLY_NAME} ({ENTITY_ID}) is on.")

    def test_a_state_that_never_shows_warns_codex_and_the_note_says_so(self):
        result = self.call("light.turn_on", ["off"] * 100)
        self.assertIn("did not confirm the requested state", result["message"])
        self.assertIn(f"{ENTITY_ID} is off (requested on)", result["message"])
        self.assertEqual(self.calls.readback_note("t1"),
                         f"Readback: {FRIENDLY_NAME} ({ENTITY_ID}) is off, not on as requested.")

    def test_a_read_that_keeps_failing_warns_codex(self):
        # Before, a failed read gave Codex a plain "ok" with no word that nothing was confirmed.
        result = self.call("light.turn_on", [requests.ConnectionError("down")] * 100)
        self.assertEqual(result["status"], "ok")
        self.assertIn(f"{ENTITY_ID} could not be read back", result["message"])
        self.assertEqual(self.calls.readback_note("t1"), f"Readback: {ENTITY_ID} could not be read back.")

    def test_a_state_on_its_way_is_reported_as_still_changing(self):
        entity = "alarm_control_panel.home"
        result = self.call("alarm_control_panel.alarm_arm_away", ["arming"], entity_id=entity)
        self.assertIn(f"{entity} is arming (still changing toward armed_away)", result["message"])
        self.assertIn("is arming, still changing toward armed_away", self.calls.readback_note("t1"))

    def test_a_later_call_replaces_the_earlier_expectation(self):
        # turn_on read back off, then a toggle read back on: the note must not still expect "on" from before,
        # nor call the toggled state a mismatch.
        self.call("light.turn_on", ["off"] * 100)
        self.call("light.toggle", ["on"])
        self.assertEqual(self.calls.readback_note("t1"), f"Readback: {FRIENDLY_NAME} ({ENTITY_ID}) is on.")

    def test_the_turn_checks_are_left_alone(self):
        # The call's readback is kept apart from the exchange's checks, so it cannot race the check tool's writes
        # or use up its limit of checks.
        self.call("light.turn_on", ["on"])
        self.assertEqual(self.store.tasks["t1"]["verification"], [])

    def test_a_new_exchange_starts_with_no_note_and_an_ended_one_keeps_none(self):
        self.call("light.turn_on", ["on"])
        self.calls.begin("t1")
        self.assertEqual(self.calls.readback_note("t1"), "")
        self.call("light.turn_on", ["on"])
        self.calls.end("t1")
        self.assertEqual(self.calls.readback_note("t1"), "")

    def test_the_note_keeps_at_most_max_noted_entities(self):
        for number in range(ha_call.MAX_NOTED + 3):
            self.call("switch.turn_on", ["on"], entity_id=f"switch.sample_{number}")
        note = self.calls.readback_note("t1")
        self.assertEqual(note.count(" is on"), ha_call.MAX_NOTED)
        self.assertNotIn("(switch.sample_0)", note)
        self.assertIn(f"(switch.sample_{ha_call.MAX_NOTED + 2})", note)


class ReadbackNoteTests(unittest.TestCase):
    """The worker adds its line after Codex's answer and never rewrites the answer."""

    def test_the_answer_is_kept_word_for_word(self):
        answers = [
            "Kitchen light is on, but Office Overhead Light still read back as off.",
            "Office Overhead Light (which is on the upstairs circuit) read back as off.",
            "Set the mode to Eco+ and the fan to 100%.",
        ]
        for answer in answers:
            with self.subTest(answer=answer):
                self.assertEqual(ha_call.with_readback_note(answer, "Readback: x is off."),
                                 f"{answer}\n\nReadback: x is off.")

    def test_no_note_leaves_the_answer_and_an_empty_answer_gets_the_note(self):
        self.assertEqual(ha_call.with_readback_note("Done.", ""), "Done.")
        self.assertEqual(ha_call.with_readback_note("", "Readback: x is on."), "Readback: x is on.")
        self.assertEqual(ha_call.with_readback_note(None, "Readback: x is on."), "Readback: x is on.")


class ReplayOfficeLightTests(unittest.TestCase):
    """End-to-end turn replays of 'turn on the office overhead light' via run_task."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))
        self.stack.enter_context(patch.dict(server.tasks, clear=True))
        for name, value in (("task_activity", {}), ("active_task_runners", set()), ("running_processes", {})):
            self.stack.enter_context(patch.object(server, name, value))
        self.stack.enter_context(patch.object(server, "manifest_cache", {"root": "", "scanned_ns": 0, "files": {}}))
        self.options = {"task_timeout_seconds": 30, "auto_save_lovelace": False, "config_check": False}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.stack.enter_context(patch.object(server, "ha_token", return_value="mock-ha-token"))
        # The worker's tools keep the token function they were built with, so each gets the invented token here.
        for tool in (server.ha_call, server.verification, server.ha_data):
            if hasattr(tool, "ha_token"):
                self.stack.enter_context(patch.object(tool, "ha_token", lambda: "mock-ha-token"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "codex_env", return_value={}))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.events = []
        self.stack.enter_context(patch.object(
            server, "fire_ha_event", side_effect=lambda _event, data: (self.events.append(data) or True, ""),
        ))
        self.task_id = "20261208T140100Z-readback"
        turn_id = "11111111222243338444555555555555"
        self.addCleanup(tool_threads.CHATS.release, self.task_id)
        server.tasks[self.task_id] = {
            "task_id": self.task_id,
            "current_turn_id": turn_id,
            "status": "running",
            "prompt": "turn on the office overhead light",
            "turns": [{"turn_id": turn_id, "message": "turn on the office overhead light", "status": "running"}],
            "chat_settings": dict(server.DEFAULT_CHAT_SETTINGS),
        }

    def _run_turn(self, mock_ha, final_summary, extra_steps=None):
        """Replay exchange_info -> verify -> ha_call.dispatch -> finish inside run_task."""
        outcomes = {}

        def on_turn():
            outcomes["exchange_info"] = server.ha_data.dispatch({
                "operation": "exchange_info", "thread_id": THREAD_ID,
            })
            outcomes["verify_before"] = server.verification.dispatch({
                "operation": "entity", "entity_id": ENTITY_ID, "thread_id": THREAD_ID,
            })
            started = time.monotonic()
            outcomes["call"] = server.ha_call.dispatch({
                "thread_id": THREAD_ID,
                "arguments": {"service": "light.turn_on", "name": "office overhead light"},
            })
            outcomes["call_elapsed"] = time.monotonic() - started
            if extra_steps is not None:
                extra_steps(outcomes)

        process = StubAppServer(
            THREAD_ID,
            {"status": "completed", "summary": final_summary, "question": "", "details": ""},
            on_turn=on_turn,
        )
        with patch.object(ha_call, "fetch_states", side_effect=mock_ha.fetch_states), \
             patch.object(verification, "fetch_states", side_effect=mock_ha.fetch_states), \
             patch.object(ha_client, "read_limited", side_effect=mock_ha.read_limited), \
             patch.object(ha_call.requests, "post", side_effect=mock_ha.post_service), \
             patch.object(server.subprocess, "Popen", return_value=process):
            server.run_task(self.task_id, "turn on the office overhead light")
        return outcomes, dict(server.tasks[self.task_id])

    def note(self, text):
        return f"\n\nReadback: {FRIENDLY_NAME} ({ENTITY_ID}) {text}."

    def test_delayed_flip_after_400ms_polls_until_on_and_reports_on(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=0.4)
        outcomes, task = self._run_turn(mock_ha, "The office overhead light is on.")
        self.assertGreaterEqual(outcomes["call_elapsed"], 0.35)
        self.assertLess(outcomes["call_elapsed"], 2.0)
        self.assertEqual(outcomes["call"]["status"], "ok")
        self.assertEqual(outcomes["call"]["readback"][0]["state"], "on")
        self.assertNotIn("message", outcomes["call"])
        self.assertGreaterEqual(len(mock_ha.state_reads), 3)
        self.assertEqual(mock_ha.state_reads[0][1], "off")
        self.assertEqual(mock_ha.state_reads[-1][1], "on")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["summary"], "The office overhead light is on." + self.note("is on"))
        self.assertEqual(task["turns"][-1]["summary"], task["summary"])

    def test_never_flips_polls_about_3s_and_the_answer_ends_with_the_real_state(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)
        outcomes, task = self._run_turn(mock_ha, "The office overhead light is on.")
        self.assertGreaterEqual(outcomes["call_elapsed"], 2.8)
        self.assertLess(outcomes["call_elapsed"], 4.2)
        self.assertEqual(outcomes["call"]["status"], "ok")
        self.assertEqual(outcomes["call"]["readback"][0]["state"], "off")
        self.assertIn("did not confirm the requested state", outcomes["call"]["message"])
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["summary"],
                         "The office overhead light is on." + self.note("is off, not on as requested"))
        self.assertEqual(task["turns"][-1]["summary"], task["summary"])

    def test_an_answer_that_names_both_states_still_gets_the_real_one(self):
        # The light stayed off; "from off to on" mentions "off" only as the state it started in.
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)
        with patch.object(ha_call, "READBACK_TIMEOUT_SECONDS", 0.08), \
             patch.object(ha_call, "READBACK_POLL_INTERVAL_SECONDS", 0.02):
            _outcomes, task = self._run_turn(mock_ha, "I switched the light from off to on.")
        self.assertEqual(task["summary"],
                         "I switched the light from off to on." + self.note("is off, not on as requested"))

    def test_an_answer_that_says_off_after_the_light_came_on_gets_the_real_state(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=0.1)
        _outcomes, task = self._run_turn(mock_ha, "The light is still off.")
        self.assertEqual(task["summary"], "The light is still off." + self.note("is on"))

    def test_checks_before_and_after_the_call_do_not_change_the_note(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)

        def after_call(outcomes):
            outcomes["verify_after"] = server.verification.dispatch({
                "operation": "entity", "entity_id": ENTITY_ID, "thread_id": THREAD_ID,
            })

        with patch.object(ha_call, "READBACK_TIMEOUT_SECONDS", 0.08), \
             patch.object(ha_call, "READBACK_POLL_INTERVAL_SECONDS", 0.02):
            _outcomes, task = self._run_turn(mock_ha, "The office overhead light is on.", extra_steps=after_call)
        self.assertTrue(task["summary"].endswith(self.note("is off, not on as requested")))
        # The call's readback is not stored among the exchange's checks.
        self.assertFalse(any(check.get("expected_state") for check in task.get("verification") or []))


class ReadbackInstructionTests(unittest.TestCase):
    """The instructions say the call waits for the readback and the answer must match it."""

    def test_page_and_remote_instructions_state_readback_honesty(self):
        page_text = server.build_page_instructions()
        remote_text = server.remote_control_instructions({})
        self.assertIn("3 s", page_text)
        self.assertIn("must match the readback", page_text)
        self.assertIn("adds the last readback", page_text)
        self.assertIn("3 s", remote_text)
        self.assertIn("did not change", remote_text)
