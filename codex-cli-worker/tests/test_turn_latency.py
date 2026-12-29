"""Turn latency and per-session exchange_info caching tests.

TurnLatencyCase holds the setup both parts share. test_turn_latency_more.py takes it from here and replays a
two-turn device command ("Turn on the office overhead light") with the per-step timings it records, so that no test
runs twice. Here: exchange_info cached once per session, the notice a changed AGENTS.md carries in the next
message, the phase timings, and the manifest scan pruning.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from app_server_fixture import StubAppServer
from test_server import server
from chat_stores import fresh_data, fresh_verification
import relay_reads
import tool_threads
import verification

SESSION_ID = "019fc242-910a-7c92-a17d-54c014e1aaaa"
OTHER_SESSION_ID = "019fc242-910a-7c92-a17d-54c014e1bbbb"


class TurnLatencyCase:
    """The setup both parts share: the patched worker, the two session files, and the ways to run a chat.

    It holds no test of its own, so no test runs from it, and none runs twice.
    """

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


class TurnLatencyTests(TurnLatencyCase, unittest.TestCase):
    """Per-session exchange_info caching, per-step timing measurement, and manifest scan pruning."""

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
                         side_effect=[self._reading_stub("Turn 1"), self._reading_stub("Turn 2")]),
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

    def _reading_stub(self, summary: str, *, turn_error: str | None = None) -> StubAppServer:
        """A turn in which Codex calls exchange_info, as the page rules ask before it acts."""
        return StubAppServer(
            SESSION_ID, {"status": "completed", "summary": summary}, turn_error=turn_error,
            on_turn=lambda: server.ha_data.dispatch({"operation": "exchange_info", "thread_id": SESSION_ID}),
        )

    def _silent_stub(self, summary: str, *, turn_error: str | None = None) -> StubAppServer:
        """A turn that ends without an exchange_info call: a direct answer, or a failure before any tool call."""
        return StubAppServer(SESSION_ID, {"status": "completed", "summary": summary}, turn_error=turn_error)

    def _resume(self, task_id: str, reply: str, stub: StubAppServer) -> str:
        """Run one resumed message on the session and return the prompt text Codex received."""
        self._queue_reply(task_id, reply)
        with patch.object(server.subprocess, "Popen", return_value=stub):
            server.run_task(task_id, "Turn on the office overhead light", SESSION_ID, reply)
        prompt = (server.get_run_dir(task_id) / "prompt-resume.txt").read_text(encoding="utf-8")
        self._finish_exchange(task_id)
        return prompt

    def _first_turn(self, stub: StubAppServer) -> str:
        task_id = self._create_chat("Turn on the office overhead light")
        with patch.object(server.subprocess, "Popen", return_value=stub):
            server.run_task(task_id, "Turn on the office overhead light")
        self._finish_exchange(task_id)
        return task_id

    def _edit_owner_file_in_the_same_instant(self, text: str) -> None:
        """Change AGENTS.md to text of the same length and give it back its old time stamp."""
        before = self.agents_path.stat()
        self.assertEqual(len(text.encode("utf-8")), before.st_size)
        self.agents_path.write_text(text, encoding="utf-8")
        os.utime(self.agents_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.agents_path.stat().st_mtime_ns, before.st_mtime_ns)

    def test_owner_edit_in_the_same_second_tells_the_chat_once(self):
        """An edit that keeps the file's size and time is still a change: the next message carries the notice."""
        task_id = self._first_turn(self._reading_stub("Turn 1"))
        first_note = server.exchange_info(task_id, None)["owner_instructions"]

        self._edit_owner_file_in_the_same_instant("# Workspace NOTES\n")
        self.assertNotEqual(server.exchange_info(task_id, None)["owner_instructions"], first_note)

        turn2_prompt = self._resume(task_id, "Turn it off", self._reading_stub("Turn 2"))
        self.assertTrue(turn2_prompt.startswith(server.EXCHANGE_INFO_CHANGED + "\n\n"))
        turn3_prompt = self._resume(task_id, "Turn it back on", self._reading_stub("Turn 3"))
        self.assertEqual(turn3_prompt, "Turn it back on")

    def test_a_restart_keeps_what_the_chat_was_told(self):
        """After a restart the worker compares with the saved record, not with its empty memory."""
        task_id = self._first_turn(self._reading_stub("Turn 1"))
        self.assertTrue(server.tasks[task_id].get("told_exchange_info"))

        server.clear_exchange_info_cache()  # a restart: the in-memory cache is gone, task.json stays
        self.assertEqual(self._resume(task_id, "Nothing changed", self._reading_stub("Turn 2")), "Nothing changed")

        server.clear_exchange_info_cache()
        self._edit_owner_file_in_the_same_instant("# Workspace NOTES\n")
        turn3_prompt = self._resume(task_id, "Turn it off", self._reading_stub("Turn 3"))
        self.assertTrue(turn3_prompt.startswith(server.EXCHANGE_INFO_CHANGED + "\n\n"))

    def test_a_turn_that_fails_before_reading_the_details_tells_the_next_message_again(self):
        """A failed turn is not a delivery: the notice repeats until Codex calls exchange_info."""
        task_id = self._first_turn(self._reading_stub("Turn 1"))
        told = server.tasks[task_id]["told_exchange_info"]
        self._edit_owner_file_in_the_same_instant("# Workspace NOTES\n")

        failed_prompt = self._resume(task_id, "Turn it off", self._silent_stub("Turn 2", turn_error="model failed"))
        self.assertTrue(failed_prompt.startswith(server.EXCHANGE_INFO_CHANGED + "\n\n"))
        self.assertEqual(server.tasks[task_id]["told_exchange_info"], told)

        retry_prompt = self._resume(task_id, "Turn it off", self._reading_stub("Turn 3"))
        self.assertTrue(retry_prompt.startswith(server.EXCHANGE_INFO_CHANGED + "\n\n"))
        self.assertNotEqual(server.tasks[task_id]["told_exchange_info"], told)
        self.assertEqual(self._resume(task_id, "Thanks", self._silent_stub("Turn 4")), "Thanks")

    def test_a_thread_that_never_read_the_details_gets_no_notice(self):
        """Direct answers add no notice: a thread with no record calls exchange_info before it acts, by the rules."""
        task_id = self._first_turn(self._silent_stub("Hello"))
        self.assertNotIn("told_exchange_info", server.tasks[task_id])
        self._edit_owner_file_in_the_same_instant("# Workspace NOTES\n")
        self.assertEqual(self._resume(task_id, "Hi again", self._silent_stub("Hi")), "Hi again")
        self.assertNotIn("told_exchange_info", server.tasks[task_id])
        self.assertEqual(self._resume(task_id, "Turn it on", self._reading_stub("Turn 3")), "Turn it on")
        self.assertTrue(server.tasks[task_id]["told_exchange_info"])

    def test_exchange_info_cache_cleared_on_delete_chat(self):
        """Deleting a chat removes its cache entry."""
        task_id = self._create_chat("Turn on the office overhead light")
        with patch.object(server.subprocess, "Popen",
                          return_value=StubAppServer(SESSION_ID, {"status": "completed", "summary": "Done"})):
            server.run_task(task_id, "Turn on the office overhead light")
            self._finish_exchange(task_id)
        self.assertIn(task_id, server.exchange_info_cache)
        outcome, _ = server.delete_chat(task_id)
        self.assertEqual(outcome, "deleted")
        self.assertNotIn(task_id, server.exchange_info_cache)

    def test_phase_boundaries(self):
        task_id = self._create_chat("Check the worker clock")
        turn_id = server.tasks[task_id]["current_turn_id"]

        def item(item_id, status, kind="tool_call"):
            server.append_activity_step(task_id, {"id": item_id, "kind": kind, "status": status, "text": ""})

        def approvals(*statuses):
            server.note_activity_approvals(task_id, turn_id, [{"status": status} for status in statuses], False)

        actions = {
            "snapshot": lambda: server.start_phase(task_id, "snapshot", ""),
            "snapshot done": lambda: server.finish_phase(task_id, "snapshot"),
            "launch": lambda: server.start_phase(task_id, "launch", ""),
            "thread": lambda: server.record_activity_event(task_id, {"type": "thread.started"}),
            "turn": lambda: server.record_activity_event(task_id, {"type": "turn.started"}),
            "think done": lambda: server.finish_phase(task_id, "think"),
            "worker command": lambda: server.start_phase(task_id, "command", ""),
            "first item": lambda: server.record_activity_event(task_id, {
                "type": "item.completed", "item": {"type": "agent_message", "phase": "final_answer", "text": "Done"},
            }),
            "command": lambda: item("shell", "running", "command"),
            "command done": lambda: item("shell", "done", "command"),
            "tool": lambda: item("tool", "running"),
            "tool done": lambda: item("tool", "done"),
            "pending": lambda: approvals("pending"),
            "two pending": lambda: approvals("pending", "pending"),
            "denied": lambda: approvals("denied", "pending"),
            "expired": lambda: approvals("denied", "expired"),
            "answer": lambda: server.set_activity_base(task_id, "answer_processing"),
        }
        cases = [
            ("snapshot returns to preparation", [(0.125, "snapshot"), (0.375, "snapshot done")], 0.5,
             {"preparation": 250, "snapshot": 250}),
            ("overlap and duplicate events", [(0, "launch"), (0.125, "thread"), (0.25, "turn"),
             (0.375, "think done"), (0.5, "command"), (0.625, "tool"), (0.75, "tool"),
             (0.875, "command done"), (1, "command"), (1.125, "tool done"), (1.25, "answer")], 1.5,
             {"preparation": 0, "launch": 125, "session_setup": 125, "thinking": 125,
              "other_turn": 250, "execution": 625, "answer_processing": 250}),
            ("denial then expiration", [(0, "launch"), (0, "thread"), (0, "turn"), (0, "think done"),
             (0.125, "tool"), (0.25, "pending"), (0.375, "two pending"), (0.5, "denied"),
             (0.625, "tool done"), (0.75, "expired")], 1,
             {"preparation": 0, "launch": 0, "session_setup": 0, "thinking": 0,
              "other_turn": 375, "execution": 125, "approval_wait": 500}),
            ("first item ends setup", [(0, "launch"), (0.125, "thread"), (0.25, "first item")], 0.5,
             {"preparation": 0, "launch": 125, "session_setup": 125, "other_turn": 250}),
            ("open launch at failure", [(0.125, "launch")], 0.5, {"preparation": 125, "launch": 375}),
            ("open command at cancellation", [(0, "launch"), (0.125, "thread"), (0.25, "worker command")],
             0.5, {"preparation": 0, "launch": 125, "session_setup": 125, "execution": 250}),
            ("fractional boundaries", [(0.0006, "snapshot"), (0.0012, "snapshot done")], 0.0018,
             {"preparation": 0, "snapshot": 1}),
        ]
        for name, events, end, phases in cases:
            with self.subTest(case=name), patch.object(server.time, "monotonic", return_value=0) as clock:
                server.start_activity(task_id, turn_id)
                for instant, action in events:
                    clock.return_value = instant
                    actions[action]()
                clock.return_value = end
                status = {"open launch at failure": "failed", "open command at cancellation": "cancelled"}
                server.tasks[task_id]["status"] = status.get(name, "completed")
                server.finish_activity(task_id)
                timings = server.load_stored_activity(task_id, turn_id)["timings"]
                self.assertEqual(timings["phases_ms"], phases)
                self.assertEqual(sum(phases.values()), timings["total_ms"])

    def test_repeated_completion_keeps_the_first_post_approval_duration(self):
        task_id = self._create_chat("Check the call duration")
        turn_id = server.tasks[task_id]["current_turn_id"]
        item = {"id": "call", "type": "mcp_tool_call", "server": "home_assistant_call", "tool": "call"}
        with patch.object(server.time, "monotonic", return_value=0) as clock:
            server.start_activity(task_id, turn_id)
            server.start_phase(task_id, "launch", "")
            server.record_activity_event(task_id, {"type": "turn.started"})
            server.record_activity_event(task_id, {
                "type": "item.started", "item": {**item, "status": "in_progress"},
            })
            clock.return_value = 0.25
            server.note_activity_approvals(task_id, turn_id, [{"status": "allowed"}], True)
            for instant in (0.5, 1):
                clock.return_value = instant
                server.record_activity_event(task_id, {
                    "type": "item.completed", "item": {**item, "status": "completed"},
                })
            server.finish_activity(task_id)
        timings = server.load_stored_activity(task_id, turn_id)["timings"]
        self.assertEqual(timings["steps"]["call"], {"count": 1, "duration_ms": 500, "after_approval_ms": 250})
        self.assertEqual(timings["phases_ms"]["execution"], 500)

    def test_one_house_reference_replaces_repeated_full_reads(self):
        """The same three searches find the same IDs with one full read, and local command time counts as execution.

        The clock is scripted: a full state read takes 500 ms and a local search 125 ms. The totals show what the
        worker counts for each way, not how fast a real home answers.
        """
        task_id = self._create_chat("Which lights and fans do I have?")
        turn_id = server.tasks[task_id]["current_turn_id"]
        searches = ("kitchen ceiling", "desk lamp", "hall fan")
        house = [{"entity_id": entity_id, "state": "on", "attributes": {"friendly_name": name}} for entity_id, name in (
            ("light.kitchen_ceiling", "Kitchen Ceiling"), ("light.desk", "Desk Lamp"), ("switch.desk", "Desk Lamp"),
            ("fan.hall", "Hall Fan"), ("sensor.porch", "Porch"))]
        script = ("import json, sys\n"
                  "for row in json.load(open(sys.argv[1], encoding='utf-8'))['entities']:\n"
                  "    text = (row['name'] + ' ' + row['entity_id']).lower()\n"
                  "    if all(word in text for word in sys.argv[2].split()):\n"
                  "        print(row['entity_id'])\n")
        checks = fresh_verification(server)
        data = fresh_data(server, self.root / "exports")
        checks.ha_token = data.ha_token = lambda: "synthetic"
        server.tasks[task_id]["status"] = "running"
        checks.begin(task_id)
        data.begin(task_id)
        self.addCleanup(data.end, task_id)
        tool_threads.CHATS.bind(task_id, SESSION_ID)
        clock = self.stack.enter_context(patch.object(server.time, "monotonic", return_value=0))

        def read_house(*_args):
            clock.return_value += 0.5
            return house

        reads = Mock(side_effect=read_house)
        self.stack.enter_context(patch.object(verification, "fetch_states", reads))
        self.stack.enter_context(patch.object(relay_reads, "fetch_states", reads))

        def step(kind, text, action, *args):
            item = {"id": f"{text} {args}", "kind": kind, "text": text}
            server.append_activity_step(task_id, {**item, "status": "running"})
            result = action(*args)
            server.append_activity_step(task_id, {**item, "status": "done"})
            return result

        def find(name):
            answer = checks.dispatch({"operation": "find", "name": name, "thread_id": SESSION_ID})
            return sorted(row["entity_id"] for row in answer["matches"])

        def search_file(path, name):
            clock.return_value += 0.125
            output = subprocess.run([sys.executable, "-c", script, path, name], capture_output=True, text=True, check=True)
            return sorted(output.stdout.split())

        def before():
            return [step("tool_call", "home_assistant · verify", find, name) for name in searches]

        def after():
            receipt = step("tool_call", "home_assistant_data · house_reference", data.dispatch,
                           {"operation": "house_reference", "thread_id": SESSION_ID})
            return [step("command", "search", search_file, receipt["file"]["path"], name) for name in searches]

        found, counts, phases = {}, {}, {}
        for way, run in (("before", before), ("after", after)):
            reads.reset_mock()
            server.tasks[task_id]["status"] = "running"
            server.start_activity(task_id, turn_id)
            server.start_phase(task_id, "launch", "")
            server.record_activity_event(task_id, {"type": "turn.started"})
            found[way] = run()
            server.tasks[task_id]["status"] = "completed"
            server.finish_activity(task_id)
            timings = server.load_stored_activity(task_id, turn_id)["timings"]
            self.assertEqual(sum(timings["phases_ms"].values()), timings["total_ms"])
            counts[way] = {"full_reads": reads.call_count, "verify": timings["steps"]["verify"]["count"]}
            phases[way] = timings["phases_ms"]["execution"]

        self.assertEqual(found["before"], [["light.kitchen_ceiling"], ["light.desk", "switch.desk"], ["fan.hall"]])
        self.assertEqual(found["after"], found["before"])
        self.assertEqual(counts, {"before": {"full_reads": 3, "verify": 3}, "after": {"full_reads": 1, "verify": 0}})
        self.assertEqual(phases, {"before": 1500, "after": 875})

    def test_capped_activity_flags_partial_phase_coverage(self):
        task_id = self._create_chat("Check the activity limit")
        turn_id = server.tasks[task_id]["current_turn_id"]
        server.start_activity(task_id, turn_id)
        with patch.object(server, "ACTIVITY_MAX_STEPS", 1):
            server.start_phase(task_id, "launch", "")
            server.record_activity_event(task_id, {"type": "turn.started"})
        server.finish_activity(task_id)
        timings = server.load_stored_activity(task_id, turn_id)["timings"]
        self.assertFalse(timings["phases_complete"])
        self.assertEqual(sum(timings["phases_ms"].values()), timings["total_ms"])

    def test_activity_saved_before_phase_timing_still_opens(self):
        task_id = self._create_chat("Open an earlier turn")
        turn_id = server.tasks[task_id]["current_turn_id"]
        path = server.activity_file(task_id, turn_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        old_timings = {"total_ms": 250, "approval_to_answer_ms": None, "steps": {}}
        path.write_text(json.dumps({"turn_id": turn_id, "seq": 0, "running": False, "total": 0,
                                    "steps": [], "timings": old_timings}), encoding="utf-8")
        self.assertEqual(server.load_stored_activity(task_id, turn_id)["timings"], old_timings)

    def test_config_entries_leaves_out_excluded_and_symlink_directories(self):
        """The walk for a full snapshot skips excluded folders, symlinks, task_root, db files, and oversized files."""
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

        entries = server.config_entries(self.config_root, str(nested_tasks))
        self.assertEqual(sorted(rel for rel, _path, _stat in entries), ["automations.yaml", "configuration.yaml"])


if __name__ == "__main__":
    unittest.main()
