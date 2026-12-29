"""The two-turn replay on a scripted app server: step counts, durations, the approval wait, and the log line.

Cut from test_turn_latency.py, which keeps the session setup, the exchange_info caching and the phase timings. This
file takes what it needs from there, so that no test runs twice. The app-server stub and its item builder serve the
replay alone, so they stand here with it.
"""
from __future__ import annotations

import itertools
import json
import re
import threading
import time
import unittest
from unittest.mock import Mock, patch

from app_server_fixture import StubAppServer
from test_server import server
from test_turn_latency import SESSION_ID, TurnLatencyCase


def _mcp_call(item_id: str, srv: str, tool: str, status: str, arguments: dict | None = None) -> dict:
    """Build one app-server mcpToolCall item payload."""
    item: dict = {"id": item_id, "type": "mcpToolCall", "server": srv, "tool": tool, "status": status}
    if arguments is not None:
        item["arguments"] = arguments
    return item


class ReplayAppServer(StubAppServer):
    """App-server stub that runs scripted MCP tool steps, optional approval handshakes, and final text."""

    def __init__(self, session_id: str, steps, final_text: str, *, approval_params: dict | None = None) -> None:
        super().__init__(session_id, None)
        self.scripted_steps = list(steps)
        self.final_text = final_text
        self.approval_params = approval_params
        self.approval_reply = threading.Event()
        self.approval_decision: dict | None = None

    def write(self, line: str) -> int:
        message = json.loads(line)
        if message.get("id") == "call-approval" and "result" in message:
            self.approval_decision = message["result"]
            self.approval_reply.set()
            return len(line)
        return super().write(line)

    def start_turn(self, message: dict) -> None:
        turn = {"id": self.turn_id}
        self.emit(id=message["id"], result={"turn": turn})
        self.emit(method="turn/started", params={"threadId": self.session_id, "turn": turn})
        self.started.set()
        threading.Thread(target=self._run_script, daemon=True).start()

    def _run_script(self) -> None:
        context = {"threadId": self.session_id, "turnId": self.turn_id}
        for step in self.scripted_steps:
            self.emit(method="item/started", params={**context, "item": _mcp_call(
                step["id"], step["server"], step["tool"], "in_progress", step.get("arguments"),
            )})
            if step.get("approval") and self.approval_params is not None:
                self.emit(
                    id="call-approval",
                    method="mcpServer/elicitation/request",
                    params={**context, **self.approval_params},
                )
                if not self.approval_reply.wait(timeout=5):
                    self.emit(method="turn/completed", params={
                        "threadId": self.session_id,
                        "turn": {"id": self.turn_id, "status": "failed", "error": {"message": "approval timeout"}},
                    })
                    return
            action = step.get("action")
            if action is not None:
                action()
            self.emit(method="item/completed", params={**context, "item": _mcp_call(
                step["id"], step["server"], step["tool"], "completed", step.get("arguments"),
            )})
        self.emit(method="item/completed", params={**context, "item": {
            "id": "final", "type": "agentMessage", "phase": "final_answer", "text": self.final_text,
        }})
        self.emit(method="turn/completed", params={
            "threadId": self.session_id, "turn": {"id": self.turn_id, "status": "completed"},
        })


class ReplayTimingsTests(TurnLatencyCase, unittest.TestCase):
    """The replay of the two-turn light request: step counts, durations, the approval wait, and the log line."""

    def test_replay_turn_records_timings_under_five_seconds_without_adding_readback(self):
        """Replay the two-turn light request with real tool dispatch and approval."""
        task_id = self._create_chat("Turn on the office overhead light")
        turn1_id = server.tasks[task_id]["current_turn_id"]
        exchange_info_results: list[dict] = []
        call_results: list[dict] = []
        ticks = itertools.count()
        wait_offset = 0.0
        self.stack.enter_context(patch.object(server, "time", Mock(
            wraps=time, monotonic=lambda: next(ticks) / 1024 + wait_offset,
        )))

        def do_exchange_info():
            exchange_info_results.append(
                server.ha_data.dispatch({"operation": "exchange_info", "thread_id": SESSION_ID})
            )

        def do_verify_find():
            time.sleep(0.01)

        def do_call_service():
            with (
                patch.object(server.ha_call, "send", return_value={
                    "status": "ok", "service": "light.turn_on", "changed_entities": ["light.office_overhead"],
                }),
                patch.object(server.ha_call, "read_back", return_value=[
                    {"entity_id": "light.office_overhead", "state": "on", "name": "Office Overhead"},
                ]),
            ):
                call_results.append(server.ha_call.dispatch({
                    "thread_id": SESSION_ID,
                    "arguments": {"service": "light.turn_on", "target": {"entity_id": "light.office_overhead"}},
                }))

        turn1_stub = ReplayAppServer(
            SESSION_ID,
            steps=[
                {"id": "ei-1", "server": "home_assistant_data", "tool": "exchange_info", "action": do_exchange_info},
                {"id": "vf-1", "server": "home_assistant", "tool": "verify",
                 "arguments": {"operation": "find", "name": "office overhead light", "domain": "light"},
                 "action": do_verify_find},
                {"id": "ask-1", "server": "home_assistant_data", "tool": "ask_owner",
                 "arguments": {"question": "Turn on light.office_overhead?", "choices": ["Yes", "No"]}},
            ],
            final_text="Turn on light.office_overhead?",
        )

        approval_params = {
            "serverName": "home_assistant_call",
            "mode": "form",
            "message": 'Allow the home_assistant_call MCP server to run tool "call"?',
            "_meta": {
                "codex_approval_kind": "mcp_tool_call",
                "tool_params": {"service": "light.turn_on", "target": {"entity_id": "light.office_overhead"}},
            },
        }
        turn2_stub = ReplayAppServer(
            SESSION_ID,
            steps=[
                {"id": "call-1", "server": "home_assistant_call", "tool": "call",
                 "arguments": {"service": "light.turn_on", "target": {"entity_id": "light.office_overhead"}},
                 "approval": True, "action": do_call_service},
            ],
            final_text="**The office overhead light is on.**",
            approval_params=approval_params,
        )

        with patch.object(server, "exchange_info", wraps=server.exchange_info) as info_spy:
            with patch.object(server.subprocess, "Popen", return_value=turn1_stub):
                server.run_task(task_id, "Turn on the office overhead light")
            self._finish_exchange(task_id)

            self.assertEqual(server.tasks[task_id]["status"], "waiting_for_input")
            self.assertEqual(len(exchange_info_results), 1)
            self.assertEqual(exchange_info_results[0]["status"], "observed")
            turn1_activity = server.load_stored_activity(task_id, turn1_id)
            self.assertIsNotNone(turn1_activity)
            turn1_timings = turn1_activity["timings"]
            self.assertEqual(turn1_timings["steps"]["exchange_info"]["count"], 1)
            self.assertEqual(turn1_timings["steps"]["verify"]["count"], 1)
            self.assertEqual(turn1_timings["steps"]["call"]["count"], 0)
            self.assertEqual(turn1_timings["steps"]["checking_changes"]["count"], 1)
            self.assertIsNone(turn1_timings["approval_to_answer_ms"])

            # Turn 2: confirm and approve the service call without calling exchange_info again.
            self._queue_reply(task_id, "Yes", route="reply")
            turn2_id = server.tasks[task_id]["current_turn_id"]
            admin_id = "a" * 32
            ha_users = [{"id": admin_id, "name": "Test Admin", "is_active": True,
                         "system_generated": False, "group_ids": ["system-admin"]}]
            ingress_kwargs = {
                "headers": {"X-Ingress-Path": "/api/hassio_ingress/test", "X-Remote-User-Id": admin_id},
                "environ_base": {"REMOTE_ADDR": server.INGRESS_PROXY_IP},
            }
            with (
                patch.object(server, "lookup_ha_users", return_value=ha_users),
                patch.object(server, "admin_cache", {}),
                patch.object(server.subprocess, "Popen", return_value=turn2_stub),
            ):
                runner = threading.Thread(
                    target=server.run_task,
                    args=(task_id, "Turn on the office overhead light", SESSION_ID, "Yes"),
                )
                runner.start()
                try:
                    deadline = time.monotonic() + 5
                    approval_id = ""
                    while time.monotonic() < deadline:
                        approvals = server.tasks[task_id].get("approvals") or []
                        pending = [item for item in approvals if item.get("status") == "pending"]
                        if pending:
                            approval_id = pending[0]["approval_id"]
                            break
                        time.sleep(0.01)
                    self.assertTrue(approval_id, "expected pending home_assistant_call approval")
                    # The tool is already open. Advance only the worker clock while permission is pending.
                    wait_offset += 0.25
                    approved_at = time.monotonic()
                    response = self.client.post(
                        f"/tasks/{task_id}/approvals/{approval_id}",
                        json={"turn_id": turn2_id, "decision": "allow"},
                        **ingress_kwargs,
                    )
                    self.assertEqual(response.status_code, 200, response.json)
                finally:
                    turn2_stub.approval_reply.set()
                    runner.join(timeout=5)
                self.assertFalse(runner.is_alive())
                self.assertLess(time.monotonic() - approved_at, 5)
            self._finish_exchange(task_id)

        # exchange_info was built once and invoked once for the entire session.
        self.assertEqual(info_spy.call_count, 1)
        self.assertEqual(len(call_results), 1)
        self.assertEqual(call_results[0]["status"], "ok")
        self.assertEqual(server.tasks[task_id]["status"], "completed")
        self.assertEqual(server.tasks[task_id]["summary"], "**The office overhead light is on.**")

        turn2_activity = server.load_stored_activity(task_id, turn2_id)
        self.assertIsNotNone(turn2_activity)
        turn2_timings = turn2_activity["timings"]
        self.assertEqual(turn2_timings["steps"]["exchange_info"]["count"], 0)
        self.assertEqual(turn2_timings["steps"]["verify"]["count"], 0)
        self.assertEqual(turn2_timings["steps"]["call"]["count"], 1)
        self.assertIn("after_approval_ms", turn2_timings["steps"]["call"])
        self.assertEqual(turn2_timings["steps"]["checking_changes"]["count"], 1)
        self.assertIsInstance(turn2_timings["approval_to_answer_ms"], int)
        self.assertGreaterEqual(turn2_timings["approval_to_answer_ms"], 0)
        self.assertLess(turn2_timings["approval_to_answer_ms"], 5000)

        timing_lines = [line for tid, stream, line in self.logs
                        if tid == task_id and stream == "worker" and line.startswith("Turn timings: ")]
        self.assertEqual(len(timing_lines), 2)
        self.assertIn("approval_to_answer=", timing_lines[1])
        self.assertIn("exchange_info=0x/", timing_lines[1])
        self.assertIn("call=1x/", timing_lines[1])
        self.assertIn("checking_changes=1x/", timing_lines[1])

        for turn_id, timing_line, expected in zip(
            (turn1_id, turn2_id), timing_lines, (turn1_timings, turn2_timings), strict=True,
        ):
            with self.subTest(turn=turn_id):
                timings = server.load_stored_activity(task_id, turn_id)["timings"]
                self.assertEqual(timings, expected)
                phases = timings["phases_ms"]
                self.assertTrue(timings["phases_complete"])
                self.assertEqual(sum(phases.values()), timings["total_ms"])
                logged = {name: int(ms) for name, ms in re.findall(r"\b(\w+)=(\d+)ms", timing_line)}
                self.assertEqual({name: logged.get(name) for name in phases}, phases)
                self.assertEqual(logged["total"], timings["total_ms"])

        self.assertNotIn("approval_wait", turn1_timings["phases_ms"])
        self.assertGreaterEqual(turn2_timings["phases_ms"]["approval_wait"], 250)
        self.assertGreater(turn2_timings["phases_ms"]["execution"], 0)
        self.assertLess(turn2_timings["phases_ms"]["execution"], 250)
        self.assertGreaterEqual(turn2_timings["steps"]["call"]["duration_ms"], 250)
