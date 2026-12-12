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
import tool_threads
import verification
from app_folders import isolated_app_folders
from app_server_fixture import StubAppServer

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


class _WorkerDouble:
    """Minimal worker double passed to standalone HomeAssistantCall unit tests."""

    def __init__(self, tasks):
        self.tasks = tasks
        self.lock = threading.RLock()

    @staticmethod
    def ha_token():
        return "mock-token"

    @staticmethod
    def task_cancellation_requested(_task_id):
        return False


class ExpectedStateTests(unittest.TestCase):
    """Unit tests for deterministic expected_state_for mapping and read_back polling."""

    def test_expected_state_for_covers_deterministic_and_non_deterministic_services(self):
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
            ("select.select_option", {"option": "Eco"}, "select.mode", "Eco"),
        ]
        for service, body, entity_id, expected in cases:
            with self.subTest(service=service, entity_id=entity_id):
                self.assertEqual(ha_call.expected_state_for(service, body, entity_id), expected)

    def test_read_back_returns_without_sleeping_when_first_read_matches(self):
        calls = ha_call.HomeAssistantCall(_WorkerDouble({"t1": {"status": "running"}}))
        with patch.object(ha_call, "fetch_states", return_value={"entity_id": ENTITY_ID, "state": "on",
                                                                  "attributes": {"friendly_name": FRIENDLY_NAME}}), \
             patch.object(ha_call.time, "sleep") as sleep_mock:
            rows = calls.read_back(ENTITY_ID, expected_for={ENTITY_ID: "on"})
        self.assertEqual(rows, [{"entity_id": ENTITY_ID, "state": "on", "attributes": {"friendly_name": FRIENDLY_NAME}}])
        sleep_mock.assert_not_called()

    def test_read_back_polls_until_state_changes_then_stops_early(self):
        calls = ha_call.HomeAssistantCall(_WorkerDouble({"t1": {"status": "running"}}))
        sequence = iter(["off", "off", "on", "on"])
        clock = [100.0]

        def fake_monotonic():
            return clock[0]

        def fake_sleep(seconds):
            clock[0] += seconds

        def fake_fetch(_path, _token):
            return {"entity_id": ENTITY_ID, "state": next(sequence), "attributes": {"friendly_name": FRIENDLY_NAME}}

        with patch.object(ha_call, "fetch_states", side_effect=fake_fetch), \
             patch.object(ha_call.time, "monotonic", side_effect=fake_monotonic), \
             patch.object(ha_call.time, "sleep", side_effect=fake_sleep) as sleep_mock:
            rows = calls.read_back(ENTITY_ID, expected_for={ENTITY_ID: "on"})
        self.assertEqual(rows[0]["state"], "on")
        self.assertEqual(sleep_mock.call_count, 2)
        self.assertLess(clock[0] - 100.0, 1.0)

    def test_dispatch_stops_polling_after_three_seconds_and_warns_on_mismatch(self):
        tasks = {"t1": {"status": "running"}}
        recorded = []
        calls = ha_call.HomeAssistantCall(
            _WorkerDouble(tasks),
            on_readback=lambda tid, svc, rows, exp: recorded.append((tid, svc, rows, exp)),
        )
        calls.begin("t1")
        tool_threads.CHATS.bind("t1", THREAD_ID)
        self.addCleanup(lambda: tool_threads.CHATS.release("t1"))
        clock = [50.0]

        def fake_monotonic():
            return clock[0]

        def fake_sleep(seconds):
            clock[0] += seconds

        with patch.object(ha_call.requests, "post", return_value=_FakeHttpResponse(200, [])), \
             patch.object(ha_call, "fetch_states", return_value={"entity_id": ENTITY_ID, "state": "off",
                                                                  "attributes": {"friendly_name": FRIENDLY_NAME}}), \
             patch.object(ha_call.time, "monotonic", side_effect=fake_monotonic), \
             patch.object(ha_call.time, "sleep", side_effect=fake_sleep):
            result = calls.dispatch({
                "thread_id": THREAD_ID,
                "arguments": {"service": "light.turn_on", "target": {"entity_id": ENTITY_ID}},
            })
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["readback"][0]["state"], "off")
        self.assertIn("did not match", result["message"])
        self.assertIn("off", result["message"])
        self.assertAlmostEqual(clock[0] - 50.0, ha_call.READBACK_TIMEOUT_SECONDS, places=3)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][3], {ENTITY_ID: "on"})

    def test_read_back_repolls_only_pending_entities(self):
        calls = ha_call.HomeAssistantCall(_WorkerDouble({"t1": {"status": "running"}}))
        reads = []
        second_states = iter(["off", "on"])

        def fake_fetch(path, _token):
            reads.append(path)
            if path == "/states/light.already_on":
                return {"entity_id": "light.already_on", "state": "on", "attributes": {}}
            return {"entity_id": "light.delayed", "state": next(second_states), "attributes": {}}

        with patch.object(ha_call, "fetch_states", side_effect=fake_fetch), \
             patch.object(ha_call.time, "sleep"):
            rows = calls.read_back(
                ["light.already_on", "light.delayed"],
                expected_for={"light.already_on": "on", "light.delayed": "on"},
            )
        self.assertEqual([(r["entity_id"], r["state"]) for r in rows],
                         [("light.already_on", "on"), ("light.delayed", "on")])
        self.assertEqual(reads, ["/states/light.already_on", "/states/light.delayed", "/states/light.delayed"])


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
        self.assertEqual(task["summary"], "The office overhead light is on.")
        call_checks = [c for c in task["verification"] if c.get("expected_state") == "on"]
        self.assertEqual(len(call_checks), 1)
        self.assertEqual(call_checks[0]["status"], "passed")
        self.assertEqual(call_checks[0]["state"], "on")

    def test_never_flips_polls_about_3s_and_overrides_contradicting_summary(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)
        outcomes, task = self._run_turn(mock_ha, "The office overhead light is on.")
        self.assertGreaterEqual(outcomes["call_elapsed"], 2.8)
        self.assertLess(outcomes["call_elapsed"], 4.2)
        self.assertEqual(outcomes["call"]["status"], "ok")
        self.assertEqual(outcomes["call"]["readback"][0]["state"], "off")
        self.assertIn("did not match", outcomes["call"]["message"])
        self.assertEqual(task["status"], "completed")
        self.assertNotEqual(task["summary"], "The office overhead light is on.")
        self.assertIn("off", task["summary"].lower())
        self.assertIn("expected on", task["summary"].lower())
        self.assertEqual(task["turns"][-1]["summary"], task["summary"])
        call_checks = [c for c in task["verification"] if c.get("expected_state") == "on"]
        self.assertEqual(len(call_checks), 1)
        self.assertEqual(call_checks[0]["status"], "failed")
        self.assertEqual(call_checks[0]["state"], "off")
        self.assertEqual(call_checks[0]["expected_state"], "on")

    def test_never_flips_keeps_truthful_summary_when_codex_reports_off(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)
        honest = "I sent light.turn_on for Office Overhead Light, but the readback is still off."
        with patch.object(ha_call, "READBACK_TIMEOUT_SECONDS", 0.08), \
             patch.object(ha_call, "READBACK_POLL_INTERVAL_SECONDS", 0.02):
            _outcomes, task = self._run_turn(mock_ha, honest)
        self.assertEqual(task["summary"], honest)

    def test_trailing_unexpected_verify_still_catches_stale_off_readback(self):
        mock_ha = _MockHomeAssistant(flip_delay_seconds=None)

        def after_call(outcomes):
            outcomes["verify_after"] = server.verification.dispatch({
                "operation": "entity", "entity_id": ENTITY_ID, "thread_id": THREAD_ID,
            })

        with patch.object(ha_call, "READBACK_TIMEOUT_SECONDS", 0.08), \
             patch.object(ha_call, "READBACK_POLL_INTERVAL_SECONDS", 0.02):
            _outcomes, task = self._run_turn(mock_ha, "The office overhead light is on.", extra_steps=after_call)
        self.assertIn("off", task["summary"].lower())
        self.assertNotIn("is on", task["summary"].lower())


class ReadbackInstructionTests(unittest.TestCase):
    """Ensure prompt instructions explain the 3s readback wait and honest reporting rule."""

    def test_page_and_remote_instructions_state_readback_honesty(self):
        page_text = server.build_page_instructions()
        remote_text = server.remote_control_instructions({})
        self.assertIn("3 s", page_text)
        self.assertIn("must match the readback", page_text)
        self.assertIn("3 s", remote_text)
        self.assertIn("stayed off", remote_text)
