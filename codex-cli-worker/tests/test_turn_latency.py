"""Turn latency and per-session exchange_info caching tests.

Replays a two-turn device command ("Turn on the office overhead light") with per-step timings
recorded for exchange_info, verify, call, and checking changes, verifying that exchange_info is
cached once per session and that post-approval execution stays well under five seconds.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app_server_fixture import StubAppServer
from test_server import server
import tool_threads

SESSION_ID = "019fc242-910a-7c92-a17d-54c014e1aaaa"
OTHER_SESSION_ID = "019fc242-910a-7c92-a17d-54c014e1bbbb"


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


class TurnLatencyTests(unittest.TestCase):
    """Per-session exchange_info caching, per-step timing measurement, and manifest scan pruning."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.config_root = self.root / "config"
        self.config_root.mkdir()
        (self.config_root / "configuration.yaml").write_text("homeassistant:\n  name: Test\n", encoding="utf-8")
        (self.config_root / "automations.yaml").write_text("[]\n", encoding="utf-8")
        self.agents_path = self.root / "addon_config" / "AGENTS.md"
        self.agents_path.parent.mkdir(parents=True)
        self.agents_path.write_text("# Workspace notes\n", encoding="utf-8")

        self.stack.enter_context(patch.dict(server.tasks, clear=True))
        self.stack.enter_context(patch.dict(server.exchange_info_cache, clear=True))
        self.stack.enter_context(patch.object(tool_threads, "CHATS", tool_threads.ChatThreads()))
        self.stack.enter_context(patch.object(server, "manifest_cache", {"root": "", "scanned_ns": 0, "files": {}}))
        self.stack.enter_context(patch.object(server, "task_activity", {}))
        self.stack.enter_context(patch.object(server, "running_processes", {}))
        self.stack.enter_context(patch.object(server, "approval_sessions", {}))
        self.stack.enter_context(patch.object(server, "message_queue", []))
        saved_runners = set(server.active_task_runners)
        server.active_task_runners.clear()
        self.addCleanup(lambda: (server.active_task_runners.clear(), server.active_task_runners.update(saved_runners)))

        self.stack.enter_context(patch.object(server, "DATA_ROOT", self.root / "data"))
        self.stack.enter_context(patch.object(server, "CONFIG_ROOT", self.config_root))
        self.stack.enter_context(patch.object(server, "AGENTS_PATH", self.agents_path))
        self.stack.enter_context(patch.object(server, "ATTACHMENTS_ROOT", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server, "TASK_STATE_FILE", self.root / "index.json"))
        self.stack.enter_context(patch.object(server, "MESSAGE_QUEUE_FILE", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server, "CODEX_HOME", self.root / "codex"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "ha_token", return_value="ha-test-token"))
        self.stack.enter_context(patch.object(server, "refresh_core_address", return_value={"url": "http://supervisor/core", "source": "test"}))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "notify_permission_async"))
        self.stack.enter_context(patch.object(server, "fire_ha_event", return_value=(True, "")))
        self.stack.enter_context(patch.object(server, "start_background_task"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "read_options", return_value={
            "task_timeout_seconds": 30, "task_stall_seconds": 0, "warm_start": False, "codex_sandbox": "workspace-write",
        }))
        self.logs: list[tuple[str, str, str]] = []
        self.stack.enter_context(patch.object(
            server, "write_task_log",
            side_effect=lambda task_id, stream, line: self.logs.append((task_id, stream, line)),
        ))

        session_dir = self.root / "codex" / "sessions" / "2026" / "12" / "08"
        session_dir.mkdir(parents=True)
        for sid in (SESSION_ID, OTHER_SESSION_ID):
            (session_dir / f"rollout-2026-12-08T01-00-00-{sid}.jsonl").write_text("{}\n", encoding="utf-8")

        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}

    def _create_chat(self, prompt: str) -> str:
        response = self.client.post("/tasks", json={"prompt": prompt}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["task_id"]

    def _queue_reply(self, task_id: str, message: str, *, route: str = "continue") -> None:
        key = "reply" if route == "reply" else "message"
        response = self.client.post(f"/tasks/{task_id}/{route}", json={key: message}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)

    def _finish_exchange(self, task_id: str) -> None:
        server.verification.end(task_id)
        server.ha_data.end(task_id)
        server.ha_call.end(task_id)
        tool_threads.CHATS.release(task_id)
        server.finish_activity(task_id)
        server.active_task_runners.discard(task_id)

    def test_exchange_info_cached_once_per_session_across_turns(self):
        """exchange_info builds once per session while keeping per-turn backup folders and attachments current."""
        task_id = self._create_chat("Turn on the office overhead light")
        recorded_sets: list[dict] = []
        keep_set = server.ha_data.set_exchange_info
        with (
            patch.object(server, "exchange_info", wraps=server.exchange_info) as info_spy,
            patch.object(server.ha_data, "set_exchange_info",
                         side_effect=lambda tid, info: (recorded_sets.append(dict(info)), keep_set(tid, info))),
            patch.object(server.subprocess, "Popen",
                         side_effect=[StubAppServer(SESSION_ID, {"status": "completed", "summary": "Turn 1"}),
                                      StubAppServer(SESSION_ID, {"status": "completed", "summary": "Turn 2"})]),
        ):
            server.run_task(task_id, "Turn on the office overhead light")
            turn1_dir = server.get_run_dir(task_id)
            self._finish_exchange(task_id)

            self._queue_reply(task_id, "Yes, turn it on")
            server.run_task(task_id, "Turn on the office overhead light", SESSION_ID, "Yes, turn it on")
            turn2_dir = server.get_run_dir(task_id)
            self._finish_exchange(task_id)

        self.assertEqual(info_spy.call_count, 1)
        self.assertEqual(len(recorded_sets), 2)
        self.assertIn(str(turn1_dir / "backups"), recorded_sets[0]["backups"])
        self.assertIn(str(turn2_dir / "backups"), recorded_sets[1]["backups"])
        self.assertNotEqual(recorded_sets[0]["backups"], recorded_sets[1]["backups"])
        self.assertEqual((turn2_dir / "prompt-resume.txt").read_text(encoding="utf-8"), "Yes, turn it on")

        # A second independent chat builds its own exchange_info once.
        other_id = self._create_chat("Check the kitchen light")
        with (
            patch.object(server, "exchange_info", wraps=server.exchange_info) as other_spy,
            patch.object(server.subprocess, "Popen",
                         return_value=StubAppServer(OTHER_SESSION_ID, {"status": "completed", "summary": "Done"})),
        ):
            server.run_task(other_id, "Check the kitchen light")
            self._finish_exchange(other_id)
        self.assertEqual(other_spy.call_count, 1)

    def test_exchange_info_cache_invalidates_when_owner_instructions_change(self):
        """Editing AGENTS.md invalidates the session cache and prepends EXCHANGE_INFO_CHANGED once."""
        task_id = self._create_chat("Turn on the office overhead light")
        with (
            patch.object(server, "exchange_info", wraps=server.exchange_info) as info_spy,
            patch.object(server.subprocess, "Popen", side_effect=[
                StubAppServer(SESSION_ID, {"status": "completed", "summary": "Turn 1"}),
                StubAppServer(SESSION_ID, {"status": "completed", "summary": "Turn 2"}),
                StubAppServer(SESSION_ID, {"status": "completed", "summary": "Turn 3"}),
            ]),
        ):
            server.run_task(task_id, "Turn on the office overhead light")
            self._finish_exchange(task_id)
            self.assertEqual(info_spy.call_count, 1)

            self.agents_path.write_text("# Updated workspace instructions\nAlways verify.\n", encoding="utf-8")
            future = time.time() + 10
            os.utime(self.agents_path, (future, future))

            self._queue_reply(task_id, "Turn it off")
            server.run_task(task_id, "Turn on the office overhead light", SESSION_ID, "Turn it off")
            turn2_prompt = (server.get_run_dir(task_id) / "prompt-resume.txt").read_text(encoding="utf-8")
            self._finish_exchange(task_id)

            self.assertEqual(info_spy.call_count, 2)
            self.assertTrue(turn2_prompt.startswith(server.EXCHANGE_INFO_CHANGED + "\n\n"))

            self._queue_reply(task_id, "Turn it back on")
            server.run_task(task_id, "Turn on the office overhead light", SESSION_ID, "Turn it back on")
            turn3_prompt = (server.get_run_dir(task_id) / "prompt-resume.txt").read_text(encoding="utf-8")
            self._finish_exchange(task_id)

            self.assertEqual(info_spy.call_count, 2)
            self.assertEqual(turn3_prompt, "Turn it back on")

    def test_exchange_info_cache_cleared_on_delete_chat(self):
        """Deleting a chat removes both its task_id and session_id cache entries."""
        task_id = self._create_chat("Turn on the office overhead light")
        with patch.object(server.subprocess, "Popen",
                          return_value=StubAppServer(SESSION_ID, {"status": "completed", "summary": "Done"})):
            server.run_task(task_id, "Turn on the office overhead light")
            self._finish_exchange(task_id)
        self.assertIn(task_id, server.exchange_info_cache)
        self.assertIn(SESSION_ID, server.exchange_info_cache)
        outcome, _ = server.delete_chat(task_id)
        self.assertEqual(outcome, "deleted")
        self.assertNotIn(task_id, server.exchange_info_cache)
        self.assertNotIn(SESSION_ID, server.exchange_info_cache)

    def test_replay_turn_records_step_timings_and_stays_under_five_seconds(self):
        """Replay the two-turn light request with real tool dispatch, approval, and manifest check."""
        # Populate excluded trees that build_manifest must prune so Checking the changes stays fast.
        www_dir = self.config_root / "www" / "cards"
        www_dir.mkdir(parents=True)
        for index in range(150):
            (www_dir / f"bundle_{index}.js").write_text("console.log('card');\n", encoding="utf-8")

        task_id = self._create_chat("Turn on the office overhead light")
        turn1_id = server.tasks[task_id]["current_turn_id"]
        exchange_info_results: list[dict] = []
        call_results: list[dict] = []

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
                    # Simulate a short user think delay before clicking Allow so approval_to_answer < total.
                    time.sleep(0.05)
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

    def test_build_manifest_prunes_excluded_and_symlink_directories(self):
        """build_manifest skips excluded folders, symlinks, task_root, db files, and oversized files."""
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.yaml").write_text("secret: value\n", encoding="utf-8")

        (self.config_root / "www").mkdir()
        (self.config_root / "www" / "app.js").write_text("bundle", encoding="utf-8")
        (self.config_root / "deps").mkdir()
        (self.config_root / "deps" / "pkg.py").write_text("x = 1", encoding="utf-8")
        (self.config_root / "home-assistant_v2.db-wal").write_text("wal", encoding="utf-8")
        (self.config_root / "linked_dir").symlink_to(outside)
        (self.config_root / "linked.yaml").symlink_to(outside / "secret.yaml")
        nested_tasks = self.config_root / "worker_runs"
        nested_tasks.mkdir()
        (nested_tasks / "task.json").write_text("{}", encoding="utf-8")

        with patch.object(server, "task_root", return_value=nested_tasks):
            manifest = server.build_manifest()
        self.assertEqual(sorted(manifest), ["automations.yaml", "configuration.yaml"])


if __name__ == "__main__":
    unittest.main()
