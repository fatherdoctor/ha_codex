"""The proofs that run the pinned Codex CLI on workbooks, the memory folder and the chat threads.

test_live_proofs.py says what each proof checks and how to run them; its helpers and stand-ins are used here.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_proofs import (
    CODEX,
    PINNED_VERSION,
    THREAD,
    WAIT,
    AppServer,
    ScriptedModel,
    allow_local_sockets,
    end_processes,
    needs_cli,
    needs_network_namespace,
    pid_alive,
    process_table,
    process_tree,
    tool_calls,
    tool_processes,
    wait_ready,
    worker_app_server_args,
)

# The seconds end_processes waits after each signal before the next one follows (test_live_proofs.py, end_processes).
# Zero leaves no wait at all after the SIGKILL, and the check that follows then raises on a process the kernel has
# not yet taken out of the process table; the end of a proof has work to do, so it needs the wait.
END_WAIT = 0.5


@needs_cli
@needs_network_namespace
class MemoryFolder(unittest.TestCase):
    def test_the_memory_folder_is_writable_and_codex_settings_are_not(self) -> None:
        import memory_home

        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ha-memory-proof-", dir=cache) as folder:
            root = Path(folder)
            config, workdir, home = root / "homeassistant", root / "media" / ".agents" / "codex", root / "codex-home"
            for path in (config / "memory", workdir, home):
                path.mkdir(parents=True)
            (config / "memory" / memory_home.INDEX_NAME).write_text("index", encoding="utf-8")
            memory_home.prepare(config)
            memory_home.move_old(config, workdir)
            before = [str(config), str(root / "media"), str(workdir.parent)]  # the order of TASK_WRITABLE_ROOTS
            memory = memory_home.home(config)

            def write(path: Path, roots: list[str]) -> bool:
                """Write one file from a sandboxed command; return whether it is there."""
                subprocess.run(
                    [CODEX, "sandbox", "--config", 'sandbox_mode="workspace-write"',
                     "--config", "sandbox_workspace_write.writable_roots=" + json.dumps(roots),
                     "--", "sh", "-c", 'echo note > "$1"', "sh", str(path)],
                    cwd=workdir, env={**os.environ, "CODEX_HOME": str(home)}, capture_output=True, text=True, timeout=30,
                    check=False)
                return path.exists()

            roots = [*before, *memory_home.root(config)]
            for path, extra, expected in (
                (config / "control.md", before, True),
                (memory / "refused.md", before, False),
                (memory / "own.md", roots, True),
                (config / "memory" / "old-config.md", roots, True),
                (workdir / "memory" / "old-media.md", roots, True),
                (config / ".codex" / "config.toml", roots, False),
            ):
                with self.subTest(path=path.relative_to(root).as_posix(), roots=len(extra)):
                    self.assertEqual(write(path, extra), expected)


@needs_cli
class LiveProofs(unittest.TestCase):
    """Each test starts its own app-server with the worker's tool programs and a scripted model."""

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="ha-live-proofs-", dir=cache)
        self.root = Path(self.temporary.name)
        (self.root / "workspace").mkdir()
        self.model = ScriptedModel()
        self.tool_args, self.names = worker_app_server_args(self.root)
        self.apps: list[AppServer] = []

    def tearDown(self) -> None:
        for app in self.apps:
            app.close()
        self.model.close()
        # Codex fetches its plugins in the background, and a helper of that fetch can still work in the test folder
        # after the last process of the proof is closed. End what works in it, so that one removal is enough and an
        # error from that removal stays an error.
        end_processes(processes_in(self.root), timeout=END_WAIT)
        self.temporary.cleanup()

    def start(self, extra_args: list[str] | None = None, home: Path | None = None,
              tools: bool = True) -> AppServer:
        """Start and initialize one app-server; keep it for tearDown."""
        app = AppServer(self.root, self.model, extra_args, self.tool_args if tools else [], home)
        self.apps.append(app)
        app.initialize()
        return app

    def thread(self, app: AppServer, **overrides: Any) -> str:
        """Start one thread in the workspace and return its id."""
        params = {**THREAD, "cwd": str(self.root / "workspace"), **overrides}
        return app.request("thread/start", params)["thread"]["id"]

    def required_names(self) -> list[str]:
        """Return the tool programs the worker marks required."""
        return [name for name in self.names if name != "codex_github"]

    # P1 -------------------------------------------------------------------------------------------------------
    def test_tool_programs_start_and_report_ready(self) -> None:
        app = self.start()
        mark = app.mark()
        thread_id = self.thread(app)
        wait_ready(app, self.names, mark)
        running = tool_processes(self.root, self.names)
        self.assertTrue(all(len(pids) == 1 and pid_alive(pids[0]) for pids in running.values()), running)
        # Codex writes the session file at the first turn; a thread with no turn cannot be resumed.
        self.model.scripts["p1"] = [{"final": "one"}]
        app.turn(thread_id, "[script:p1] one turn")
        # Resume in a second process (a restart) starts them again and reports them again.
        app.close()
        again = self.start()
        mark = again.mark()
        resumed = again.request("thread/resume", {"threadId": thread_id, "cwd": str(self.root / "workspace")})
        self.assertEqual(resumed["thread"]["id"], thread_id)
        wait_ready(again, self.names, mark)
        self.assertTrue(all(len(pids) == 2 for pids in tool_processes(self.root, self.names).values()))
        print(f"\nP1 holds: {len(self.names)} tool programs ({', '.join(self.names)}) start and report ready "
              "after thread/start and after thread/resume.")

    # P2 -------------------------------------------------------------------------------------------------------
    def test_unsubscribe_unloads_and_stops_tool_programs(self) -> None:
        app = self.start(["-c", "thread_unload_delay_secs=0"])
        mark = app.mark()
        thread_id = self.thread(app)
        wait_ready(app, self.names, mark)
        self.model.scripts["p2"] = [{"final": "first"}]
        app.turn(thread_id, "[script:p2] one turn")
        pids = [pids[0] for pids in tool_processes(self.root, self.names).values()]
        mark = app.mark()
        app.request("thread/unsubscribe", {"threadId": thread_id})
        app.wait_for(lambda m: m.get("method") == "thread/closed"
                     and (m.get("params") or {}).get("threadId") == thread_id, mark)
        deadline = time.monotonic() + 10
        while any(pid_alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse([pid for pid in pids if pid_alive(pid)], "tool programs still run after thread/closed")
        print("\nP2 holds: thread/unsubscribe with thread_unload_delay_secs=0 sends thread/closed and stops "
              f"all {len(pids)} tool programs.")

    # P3 -------------------------------------------------------------------------------------------------------
    def test_paused_chat_wakes_with_its_history(self) -> None:
        app = self.start(["-c", "thread_unload_delay_secs=0"])
        thread_id = self.thread(app)
        self.model.scripts["p3a"] = [{"final": "remember the word heron"}]
        app.turn(thread_id, "[script:p3a] first turn")
        mark = app.mark()
        app.request("thread/unsubscribe", {"threadId": thread_id})
        app.wait_for(lambda m: m.get("method") == "thread/closed"
                     and (m.get("params") or {}).get("threadId") == thread_id, mark)
        mark = app.mark()
        resumed = app.request("thread/resume", {"threadId": thread_id, "cwd": str(self.root / "workspace")})
        self.assertEqual(resumed["thread"]["id"], thread_id)
        # Codex may leave a program that is not required unstarted until the chat calls it (see P10), so it may never
        # report ready here.
        wait_ready(app, self.required_names(), mark)
        turns = resumed["thread"].get("turns") or []
        self.assertGreaterEqual(len(turns), 1, resumed)
        self.model.scripts["p3b"] = [{"final": "second"}]
        app.turn(thread_id, "[script:p3b] second turn")
        seen = json.dumps(self.model.requests_for("p3b")[-1]["input"])
        self.assertIn("first turn", seen)
        self.assertIn("remember the word heron", seen)
        print(f"\nP3 holds: the resumed thread keeps its id, thread/resume returns {len(turns)} earlier turn(s), "
              "and the next request to the model holds the earlier turn.")

    def test_a_chat_of_codex_0_179_0_goes_on(self) -> None:
        """The update: the session file has the lines that 0.179.0 writes (codex-rs/rollout), with invented content."""
        thread_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        workspace, when = str(self.root / "workspace"), "2026-12-18T10:00:00.000Z"
        lines = (
            ("session_meta", {"session_id": thread_id, "id": thread_id, "timestamp": when, "cwd": workspace,
                              "originator": "codex", "cli_version": "0.179.0", "source": "vscode",
                              "model_provider": "fixture", "base_instructions": None}),
            ("response_item", {"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": "remember the word heron"}]}),
            ("event_msg", {"type": "user_message", "message": "remember the word heron", "kind": "plain"}),
            ("response_item", {"type": "message", "role": "assistant",
                               "content": [{"type": "output_text", "text": "the word is kept"}]}),
        )
        folder = self.root / "codex-home" / "sessions" / "2026" / "12" / "18"
        folder.mkdir(parents=True)
        (folder / f"rollout-2026-12-18T10-00-00-{thread_id}.jsonl").write_text("".join(
            json.dumps({"timestamp": when, "type": kind, "payload": payload}) + "\n" for kind, payload in lines),
            encoding="utf-8")
        app = self.start(tools=False)
        resumed = app.request("thread/resume", {"threadId": thread_id, "cwd": workspace})
        self.assertEqual(resumed["thread"]["id"], thread_id)
        self.model.scripts["old"] = [{"final": "heron"}]
        done = app.turn(thread_id, "[script:old] which word?")
        self.assertEqual(done["params"]["turn"]["status"], "completed", done)
        seen = json.dumps(self.model.requests_for("old")[-1]["input"])
        self.assertIn("remember the word heron", seen)
        self.assertIn("the word is kept", seen)

    # P4 -------------------------------------------------------------------------------------------------------
    @needs_network_namespace
    def test_turn_with_another_mode_starts_no_tool_program(self) -> None:
        app = self.start()
        mark = app.mark()
        thread_id = self.thread(app)  # Default: workspace-write, on-request, the person reviews
        wait_ready(app, self.names, mark)
        before = tool_processes(self.root, self.names)
        workspace = str(self.root / "workspace")
        modes = [
            ("Read only", {"sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                           "approvalPolicy": "on-request", "approvalsReviewer": "user"}),
            ("Auto-review", {"sandboxPolicy": {"type": "workspaceWrite", "networkAccess": False,
                                               "writableRoots": [workspace]},
                             "approvalPolicy": "on-request", "approvalsReviewer": "auto_review"}),
            ("Default", {"sandboxPolicy": {"type": "workspaceWrite", "networkAccess": False,
                                           "writableRoots": [workspace]},
                         "approvalPolicy": "on-request", "approvalsReviewer": "user"}),
        ]
        target = self.root / "workspace" / "p4.txt"
        for label, settings in modes:
            name = "p4" + label.replace(" ", "").replace("-", "")
            self.model.scripts[name] = [{"shell": f"echo {name} > {target}"}, {"final": label}]
            mark = app.mark()
            app.turn(thread_id, f"[script:{name}] mode {label}", **settings)
            self.assertFalse([n for n in app.notices("mcpServer/startupStatus/updated", mark)
                              if (n.get("params") or {}).get("status") == "starting"], label)
            self.assertEqual(tool_processes(self.root, self.names), before, label)
            if label == "Read only":
                self.assertFalse(target.exists(), "a Read only turn wrote a file")
            else:
                self.assertEqual(target.read_text().strip(), name, label)
            target.unlink(missing_ok=True)
        print("\nP4 holds: turns in Read only, Auto-review and Default on one thread apply each mode (Read only "
              "cannot write) and start no tool program again: no new starting notice, the same process ids.")

    # P6 -------------------------------------------------------------------------------------------------------
    def test_interrupt_completes_the_turn_and_the_thread_goes_on(self) -> None:
        app = self.start()
        thread_id = self.thread(app)
        release = threading.Event()
        self.model.scripts["p6a"] = [{"hold": release}, {"final": "late"}]
        mark = app.mark()
        turn = app.turn(thread_id, "[script:p6a] a long turn", wait=False)
        deadline = time.monotonic() + WAIT
        while not self.model.requests_for("p6a") and time.monotonic() < deadline:
            time.sleep(0.1)
        app.request("turn/interrupt", {"threadId": thread_id, "turnId": turn["id"]})
        done = app.wait_for(lambda m: m.get("method") == "turn/completed"
                            and m["params"]["turn"]["id"] == turn["id"], mark, timeout=10)
        release.set()
        status = done["params"]["turn"].get("status")
        self.assertEqual(status, "interrupted", done)
        self.model.scripts["p6b"] = [{"final": "after"}]
        after = app.turn(thread_id, "[script:p6b] the next turn")
        self.assertEqual(after["params"]["turn"].get("status"), "completed", after)
        print("\nP6 holds: after turn/interrupt, turn/completed arrives within 10 s with status interrupted, and "
              "the thread completes a new turn.")

    # P7 -------------------------------------------------------------------------------------------------------
    def test_a_second_process_adds_a_turn_to_a_live_thread(self) -> None:
        here = self.start()
        thread_id = self.thread(here)
        self.model.scripts["p7a"] = [{"final": "one"}]
        here.turn(thread_id, "[script:p7a] here first")
        # Remote control is a second Codex process on the same Codex home folder.
        other = self.start(home=here.home, tools=False)
        answer = other.call("thread/resume", {"threadId": thread_id, "cwd": str(self.root / "workspace")})
        refused = "error" in answer
        if refused:
            outcome = f"refuses the resume: {answer['error'].get('message')}"
        else:
            self.model.scripts["p7b"] = [{"final": "two"}]
            other.turn(thread_id, "[script:p7b] from the other process")
            outcome = "accepts the resume and runs a turn"
        self.model.scripts["p7c"] = [{"final": "three"}]
        third = here.turn(thread_id, "[script:p7c] here again")
        self.assertEqual(third["params"]["turn"].get("status"), "completed", third)
        sees_other = "from the other process" in json.dumps(self.model.requests_for("p7c")[-1]["input"])
        # After the live process lets the thread go, the second process can take it, and the file is whole.
        here.request("thread/unsubscribe", {"threadId": thread_id})
        here.close()
        turns = other.request("thread/resume", {"threadId": thread_id,
                                                "cwd": str(self.root / "workspace")})["thread"].get("turns") or []
        self.assertGreaterEqual(len(turns), 2 if refused else 3, "the session file lost turns")
        print(f"\nP7 recorded: while the thread is live in one process, a second process on the same Codex home "
              f"{outcome}. The live process {'sees' if sees_other else 'does not see'} a foreign turn. After the "
              f"live process closes, the second process resumes the thread with {len(turns)} turns: the file is "
              "whole.")

    # P9 -------------------------------------------------------------------------------------------------------
    def every_tool_call_names_its_thread(self) -> list[str]:
        """Call one tool of each tool program in one turn; assert each call names the thread. Return the servers."""
        app = self.start()
        mark = app.mark()
        thread_id = self.thread(app)
        wait_ready(app, self.names, mark)
        # A new chat's id is known from the thread/start answer, before any tool call.
        self.assertFalse(tool_calls(self.root, self.names))
        steps: list[dict[str, Any]] = [
            {"tool": ("home_assistant_data", "exchange_info"), "arguments": {}},
            {"tool": ("codex_github", "github_git"), "arguments": {}},
        ]
        if "codex_scheduling" in self.names:
            steps.append({"tool": ("codex_scheduling", "list_schedules"), "arguments": {}})
        self.model.scripts["p9"] = [*steps, {"final": "called"}]
        app.turn(thread_id, "[script:p9] call each tool")
        calls = tool_calls(self.root, self.names)
        by_server = {name: params for name, params in calls}
        self.assertEqual(set(by_server), set(self.names), calls)
        for name, params in calls:
            self.assertEqual((params.get("_meta") or {}).get("threadId"), thread_id, (name, params))
        return sorted(by_server)

    def test_every_tool_call_names_its_thread(self) -> None:
        servers = self.every_tool_call_names_its_thread()
        print(f"\nP9 holds: each of the {len(servers)} tool programs received _meta.threadId equal to the thread id "
              f"of thread/start ({servers}); scheduled runs are off by default, so the scheduling tool is not offered.")

    def test_a_sub_agent_names_its_own_thread(self) -> None:
        """Review F2 of the design: a sub-agent is its own thread, so its tool calls carry its own id."""
        app = self.start()
        thread_id = self.thread(app)
        self.model.scripts["p9sub"] = [{"spawn": "[script:p9child] read the exchange info"}, {"final": "parent"}]
        self.model.scripts["p9child"] = [{"tool": ("home_assistant_data", "exchange_info"), "arguments": {}},
                                         {"final": "child"}]
        mark = app.mark()
        parent_turn = app.turn(thread_id, "[script:p9sub] start a helper")
        parent_done = app.messages.index(parent_turn)
        call = app.wait_for(lambda m: m.get("method") == "item/completed"
                            and m["params"]["item"].get("type") == "mcpToolCall", mark)
        child_id = call["params"]["threadId"]
        spawned = [m["params"]["item"] for m in app.notices("item/completed", mark)
                   if m["params"]["item"].get("type") == "collabAgentToolCall"]
        calls = tool_calls(self.root, self.names)
        self.assertEqual([(params.get("_meta") or {}).get("threadId") for _name, params in calls], [child_id])
        self.assertNotEqual(child_id, thread_id, "the sub-agent's call named the parent thread")
        # The parent's spawn item is the only link from the child's id to the chat.
        self.assertEqual([(item["senderThreadId"], item["receiverThreadIds"]) for item in spawned],
                         [(thread_id, [child_id])])
        child_turn = app.wait_for(lambda m: m.get("method") == "turn/started"
                                  and m["params"]["threadId"] == child_id, mark)
        after_parent = app.messages.index(call) > parent_done
        print(f"\nP9 (sub-agent) recorded: the sub-agent's tool call names its own thread, not the chat's; the "
              "parent's collabAgentToolCall item (senderThreadId, receiverThreadIds) links the two, and the "
              f"child's turn has rootTurnId {'equal to' if child_turn['params']['turn'].get('rootTurnId') == parent_turn['params']['turn']['id'] else 'unlike'} "
              f"the parent's turn. The child's tool call came {'after' if after_parent else 'before'} the "
              "parent's turn/completed. Its tool programs start lazily, only the one it used.")

    # P10 ------------------------------------------------------------------------------------------------------
    def test_two_threads_run_at_once_and_interrupt_one(self) -> None:
        app = self.start()
        mark = app.mark()
        first = self.thread(app)
        # Codex shares no program of ours between chats. It keeps each program's tool list for the whole process, and
        # a new chat does not start a program that is not required while that list is known: it starts its own at its
        # first call. A chat that starts before the list is known rightly gets its own without a call. So wait until
        # the first chat's programs are ready (Codex keeps the list before it says ready), and only then start the
        # second. The next proof holds that window open and counts two. (codex-rs at rust-v0.179.0: the policy
        # DeferCachedStdio in core/src/session/mcp_runtime.rs, can_defer_stdio_startup in config/src/mcp_types.rs,
        # defer_startup in codex-mcp/src/connection_manager.rs, publish_if_newest in codex-mcp/src/rmcp_client.rs.)
        wait_ready(app, self.names, mark)
        mark = app.mark()
        second = self.thread(app)
        wait_ready(app, self.required_names(), mark)
        release = threading.Event()
        self.model.scripts["p10a"] = [{"hold": release}, {"final": "first done"}]
        self.model.scripts["p10b"] = [{"hold": release}, {"final": "second done"}]
        mark = app.mark()
        turn_a = app.turn(first, "[script:p10a] first chat", wait=False)
        turn_b = app.turn(second, "[script:p10b] second chat", wait=False)
        deadline = time.monotonic() + WAIT
        while self.model.most_in_flight < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.model.most_in_flight, 2, "the two turns did not reach the model at the same time")
        app.request("turn/interrupt", {"threadId": first, "turnId": turn_a["id"]})
        done_a = app.wait_for(lambda m: m.get("method") == "turn/completed"
                              and m["params"]["turn"]["id"] == turn_a["id"], mark, timeout=10)
        release.set()
        done_b = app.wait_for(lambda m: m.get("method") == "turn/completed"
                              and m["params"]["turn"]["id"] == turn_b["id"], mark)
        self.assertEqual(done_a["params"]["turn"]["status"], "interrupted")
        self.assertEqual(done_b["params"]["turn"]["status"], "completed")
        unnamed = [m["method"] for m in app.messages[mark:]
                   if m.get("method", "").startswith(("turn/", "item/")) and "id" not in m
                   and (m.get("params") or {}).get("threadId") not in {first, second}]
        self.assertFalse(unnamed, unnamed)
        programs = tool_processes(self.root, self.names)
        expected = {**dict.fromkeys(self.required_names(), 2), "codex_github": 1}
        self.assertEqual({name: len(pids) for name, pids in programs.items()}, expected, programs)
        print("\nP10 holds: two threads of one process were at the model at the same time; every turn and item "
              "notice names its thread; each thread has its own required tool programs (2 of each); the second thread, "
              "started when the first was ready, called no GitHub tool and did not start another GitHub program; turn/interrupt of one left the other to complete.")

    def test_threads_that_start_before_the_tool_lists_are_known_each_start_their_own(self) -> None:
        """The other side of the count above: in this window two programs are right, one for each chat."""
        optional = [name for name in self.names if name not in self.required_names()]
        self.assertTrue(optional, self.names)
        holds = [self.root / f"tool-{name}.log.hold" for name in optional]
        for hold in holds:
            hold.touch()
        app = self.start()
        mark = app.mark()

        def both_report(status: str) -> bool:
            """Return True when each of these programs has reported this status twice, once for each chat."""
            names = [notice["params"]["name"] for notice in app.notices("mcpServer/startupStatus/updated", mark)
                     if notice["params"]["status"] == status]
            return all(names.count(name) >= 2 for name in optional)

        # No program that is not required answers yet, so Codex cannot know its tool list at either start.
        self.thread(app)
        self.thread(app)
        # Wait for the two "starting" notices, not for two processes. The second chat first waits for the answer of the
        # first chat's program, because a program of the newest protocol can serve both. Ours answer with an older one,
        # and only then does the second chat start its own. A hold until two processes run would thus last until the
        # start limit; Codex then ends the silent program and starts it again, and the log shows three starts.
        # (codex-rs at rust-v0.179.0: connect and SharingNegotiation::finish in codex-mcp/src/connection_pool.rs,
        # connect_pending_transport in rmcp-client/src/rmcp_client.rs.)
        app.wait_for(lambda _message: both_report("starting"), mark)
        for hold in holds:
            hold.unlink()
        app.wait_for(lambda _message: both_report("ready"), mark)
        programs = tool_processes(self.root, optional)
        self.assertEqual({name: len(pids) for name, pids in programs.items()}, dict.fromkeys(optional, 2), programs)
        self.assertTrue(all(pid_alive(pid) for pids in programs.values() for pid in pids), programs)
        print(f"\nP10 (window) holds: two threads that start before {', '.join(optional)} answered each start their "
              "own, and both stay in use (2 of each).")

    # P11 ------------------------------------------------------------------------------------------------------
    def test_the_session_answer_covers_the_same_command_only(self) -> None:
        """The page's "Allow for this chat" on a plain command (approvals.py, _chat_offer).

        Codex lists acceptForSession for a network request only, and the worker sends it for a plain command too.
        This proves that the pinned Codex takes it there: the same command, run again in the same thread, does not
        ask again, and a different command still asks.
        """
        app = self.start(tools=False)
        asked: list[dict[str, Any]] = []

        def allow_for_the_chat(method: str, params: dict[str, Any]) -> dict[str, Any]:
            from approvals import COMMAND_APPROVAL, decision_result

            asked.append(params)
            return decision_result("command" if method == COMMAND_APPROVAL else "tool",
                                   "allow_chat" if method == COMMAND_APPROVAL else "deny")

        app.approve = allow_for_the_chat
        thread_id = self.thread(app)
        target = self.root / "workspace" / "p11.txt"
        escalate = {"sandbox_permissions": "require_escalated", "justification": "Append one letter"}
        same, other = f"printf x >> {target}", f"printf y >> {target}"
        self.model.scripts["p11"] = [{"shell": same, **escalate}, {"shell": same, **escalate},
                                     {"shell": other, **escalate}, {"final": "P11"}]
        done = app.turn(thread_id, "[script:p11] run the command twice, then another")
        self.assertEqual(done["params"]["turn"]["status"], "completed", done)
        self.assertEqual(target.read_text(), "xxy", "a command did not run")
        # One question for each command: the second run of the same command took the session answer.
        self.assertEqual(len(asked), 2, asked)
        self.assertIn("printf x", str(asked[0].get("command")), asked)
        self.assertIn("printf y", str(asked[1].get("command")), asked)
        print("\nP11 holds: after acceptForSession on a plain command, the same command ran again without a "
              "question and a different command asked. Codex listed for it: "
              f"{json.dumps(asked[0].get('availableDecisions'))}.")


# A stdio tool server with two tools, for a chat that gets it from config.toml alone.
TWO_TOOLS = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    params, result = message.get("params") or {}, {}
    if message["method"] == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "rivet", "version": "1"}}
    elif message["method"] == "tools/list":
        result = {"tools": [{"name": name, "description": name, "inputSchema": {"type": "object", "properties": {}}}
                            for name in ("look", "change")]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class HostClient:
    """A client on the host's Unix socket. It speaks WebSocket, as the ChatGPT app's side of the host does."""

    def __init__(self, path: Path) -> None:
        import websocket

        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(WAIT)
        raw.connect(str(path))
        self.connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=WAIT)
        self.next_id = 0
        self.request("initialize", {"clientInfo": {"name": "live-proofs", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        self.connection.send(json.dumps({"method": "initialized"}))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its result; fail on an error answer."""
        answer = self.call(method, params)
        assert "error" not in answer, (method, answer)
        return answer["result"]

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its whole answer, which holds a `result` or an `error`."""
        self.next_id += 1
        self.connection.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            answer = json.loads(self.connection.recv())
            if answer.get("id") == self.next_id and "method" not in answer:
                return answer
        raise AssertionError(f"no answer to {method}")


def processes_in(folder: Path) -> set[tuple[int, str]]:
    """Return (pid, start time) of every live process that works in `folder`.

    A process counts in two ways. Its command line names `folder`, which is the rule the end of a proof already had.
    Or its working folder (`/proc/<pid>/cwd`) is `folder` or lies under it: Codex fetches its plugins in the
    background, and a helper of that fetch can work inside the test folder with a command line that does not name
    it, so it goes on writing into the folder after the proof has ended it. The children of every process the search
    finds belong to it too, wherever they work.
    """
    table = process_table()
    root = folder.resolve()
    named = str(folder).encode()
    found: set[int] = set()
    for pid, (_parent, _group, _started) in table.items():
        try:
            line = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            line = b""
        if named in line:
            found.add(pid)
        try:
            here = Path(os.readlink(f"/proc/{pid}/cwd")).resolve()
        except OSError:
            continue
        if here == root or root in here.parents:
            found.add(pid)
    # The children of what the search found belong to it too, however far down the tree and whatever folder they
    # work in: a helper of the plugin fetch starts processes of its own.
    children: set[int] = set()
    pending = list(found)
    while pending:
        parent = pending.pop()
        for pid, (parent_pid, _group, _started) in table.items():
            if parent_pid == parent and pid not in found and pid not in children:
                children.add(pid)
                pending.append(pid)
    return {(pid, table[pid][2]) for pid in found | children}


# A stand-in for a helper of the plugin fetch: it stays and now and then writes a file where it is, as the clone
# does under codex-home/.tmp, and its command line names no folder of the test.
WRITER = """\
import itertools, time
for number in itertools.count():
    open(f"{number}.work", "w").close()
    time.sleep(0.05)
"""

# A helper's child: it works outside the test folder (KEEP_WORKING says where) and stays, so the search of the end
# has to reach it through its parent.
PARENT_OF_A_CHILD = """\
import os, subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "import time\\nwhile True:\\n    time.sleep(0.05)\\n"],
                 cwd=os.environ["KEEP_WORKING"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(120)
"""

# A helper that lets SIGTERM pass, as a busy clone can: the end has to stop it with SIGKILL and not raise on the
# way, which it does not when each signal gets END_WAIT seconds.
STUBBORN = """\
import itertools, signal, time
signal.signal(signal.SIGTERM, lambda _number, _frame: None)
for number in itertools.count():
    open(f"{number}.work", "w").close()
    time.sleep(0.05)
"""


class RemoteControlFolder(unittest.TestCase):
    """The empty Codex home of the remote-control proofs, and the end that runs before its folder goes.

    The end stops what is still in the folder: the processes that name it on their command line, the processes that
    work in it, and the children of each. Codex fetches its plugins in the background, and a helper of that fetch
    can have its working folder inside the test folder while its command line does not name it; ending only what
    names the folder left such a helper to write into the folder while it was removed, which fails with
    "Directory not empty" under codex-home/.tmp. The search needs no Codex; RemoteControlFolderSearch proves it.
    """

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        with contextlib.suppress(OSError):
            cache.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=cache if os.access(cache, os.W_OK | os.X_OK) else None)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "codex-home"
        state = self.home / "app-server-daemon"
        state.mkdir(parents=True, mode=0o700)
        # Codex's updater is a second process that stays after `stop`. Off, as the app wants it: a new Codex comes
        # with a new image.
        (state / "settings.json").write_text(json.dumps({"updater": {"autoUpdateEnabled": False}}), encoding="utf-8")
        self.socket = self.home / "app-server-control" / "app-server-control.sock"
        # Runs before the folder goes, also after a failed test.
        self.addCleanup(self.end)

    def processes(self, word: str = "") -> set[tuple[int, str]]:
        """Return (pid, start time) of every live process that names this test's folder, and the word when given.

        The proofs use this for their own checks of which processes run; it reads command lines only. The end of the
        test ends what `search` finds, which also reads the working folder.
        """
        table, found = process_table(), set()
        for pid, (_parent, _group, started) in table.items():
            with contextlib.suppress(OSError):
                line = Path(f"/proc/{pid}/cmdline").read_bytes()
                if str(self.root).encode() in line and word.encode() in line:
                    found.add((pid, started))
        return found

    def search(self) -> set[tuple[int, str]]:
        """Return what the end of the test stops: every process that names this test's folder, every process that
        works in it, and the children of each."""
        return processes_in(self.root)

    def end(self) -> None:
        """End what the search finds, so that nothing is left writing in the folder when it goes."""
        end_processes(self.search(), timeout=END_WAIT)


class RemoteControlFolderSearch(RemoteControlFolder):
    """The search of the end, proved without the pinned Codex.

    The remote-control proofs run only in the built worker image, so this one runs everywhere: it starts a process
    for each row of one table and asks both searches what they find. The rows that work in the folder are what the
    end has to catch and what the command lines alone miss: a helper of the plugin fetch works in the folder while
    its command line does not name it, whether it works in the folder itself or in a folder under it, and the
    process such a helper starts belongs to the end too.
    """

    def test_the_end_ends_what_works_in_the_folder_and_its_children(self) -> None:
        helper = self.root / "codex-home" / ".tmp" / "plugins-clone-1"
        helper.mkdir(parents=True)
        with tempfile.TemporaryDirectory(prefix="ha-remote-control-outside-") as elsewhere:
            outside = Path(elsewhere).resolve()
            # Each row: what the process is, where it works, its command line, how many the command-line check finds,
            # how many the search of the end finds. The process itself counts as one, a child it starts as another.
            for label, working, arguments, by_lines, by_search in (
                ("a helper of the plugin fetch, working in a folder under the test folder", helper,
                 [sys.executable, "-c", WRITER], 0, 1),
                ("a helper whose working folder is the test folder itself", self.root,
                 [sys.executable, "-c", WRITER], 0, 1),
                ("a helper that starts a child working outside the folder", helper,
                 [sys.executable, "-c", PARENT_OF_A_CHILD], 0, 2),
                ("a process that works outside the folder", outside,
                 [sys.executable, "-c", WRITER], 0, 0),
                ("a process whose command line names the folder", outside,
                 [sys.executable, "-c", WRITER, str(self.root)], 1, 1),
            ):
                with self.subTest(case=label):
                    started = self.keep(arguments, cwd=working, environment={"KEEP_WORKING": str(outside)})
                    try:
                        # A child that the helper starts needs a moment; wait until the search has found all it
                        # will find.
                        deadline = time.monotonic() + WAIT
                        while len(self.search()) < by_search and time.monotonic() < deadline:
                            time.sleep(0.05)
                        lines = {pid for pid, _started in self.processes()}
                        self.assertEqual(len(lines), by_lines, label)
                        search = {pid for pid, _started in self.search()}
                        self.assertEqual(len(search), by_search, f"{label}: {sorted(search)}")
                        self.assertEqual(started[0] in lines, bool(by_lines), label)
                        self.assertEqual(started[0] in search, bool(by_search), label)
                        if by_search == 2:
                            [child] = search - {started[0]}
                            self.assertEqual(process_table()[child][0], started[0],
                                             "the search did not follow the child")
                    finally:
                        # End the row while its helper still runs, so the search finds the helper's child too.
                        end_processes(self.search() | {started}, timeout=END_WAIT)
        # The end of the test itself: it ends what the search finds, so no writer is left in the folder. This helper
        # lets SIGTERM pass, so the end has to stop it with SIGKILL and still not raise.
        with self.subTest(case="the end of the test"):
            clone = self.root / "codex-home" / ".tmp" / "plugins-clone-2"
            clone.mkdir(parents=True)
            started = self.keep([sys.executable, "-c", STUBBORN], cwd=clone)
            deadline = time.monotonic() + WAIT
            while not self.search() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.end()
            self.assertFalse(pid_alive(started[0]), "the end of the test left a process that works in the folder")
            # Nothing works in the folder any more, so the cleanup that removes the folder after the test needs no
            # retry and hides nothing.
            self.assertFalse(self.search(), "the search of the end still finds a process that works in the folder")

    def keep(self, arguments: list[str], cwd: Path,
             environment: dict[str, str] | None = None) -> tuple[int, str]:
        """Start one process that stays for the check and return (pid, start time); the caller ends it."""
        child = subprocess.Popen(arguments, cwd=cwd, env={**os.environ, **(environment or {})},
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Wait until the process is in the process table, so the checks below do not race its start.
        deadline = time.monotonic() + WAIT
        while child.pid not in process_table() and time.monotonic() < deadline:
            time.sleep(0.05)
        return child.pid, process_table()[child.pid][2]


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class RemoteControlCommands(RemoteControlFolder):
    """`codex remote-control start|pair|stop` in an empty home: no account, and no Home Assistant name.

    Without an account the host runs and answers on its socket, but it cannot reach the ChatGPT service.
    """

    def codex(self, *arguments: str) -> tuple[int, dict[str, Any] | None]:
        """Run one command; return its exit code and its one JSON object, or None when it printed nothing."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        done = subprocess.run([CODEX, *arguments], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90, check=False)
        self.errors = "\n".join(line for line in done.stderr.splitlines() if not line.startswith("{"))
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else None

    def start(self) -> None:
        """Start the host. Exit code 1 says that it is not connected, not that it does not run: ask `version`."""
        code, answer = self.codex("remote-control", "start", "--json")
        if code == 0:
            self.assertLessEqual({"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}, set(answer))
            self.assertIn(answer["status"], ("connecting", "errored"))
        else:
            self.assertEqual((code, answer), (1, None), self.errors)
        self.assertEqual(self.version(), "running", self.errors)

    def version(self) -> str:
        """Return `running`, or `down` for the exit code 1 with nothing on stdout that means no host."""
        started_errors = getattr(self, "errors", "")
        code, answer = self.codex("app-server", "daemon", "version")
        if code == 0:
            self.assertEqual((answer["status"], answer["appServerVersion"]), ("running", PINNED_VERSION))
            return "running"
        self.assertEqual((code, answer), (1, None), self.errors)
        self.errors = f"{started_errors}\n{self.errors}"
        return "down"

    def test_start_pair_and_stop_answer_what_the_worker_reads(self) -> None:
        start, pair, stop = (("remote-control", name, "--json") for name in ("start", "pair", "stop"))
        version = ("app-server", "daemon", "version")
        common = {"status", "managedCodexPath", "socketPath", "cliVersion"}
        ready = {"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}
        # Exit code 1 of `start` does not say whether the host runs, so `version` follows each one.
        started = {(0, "connecting"), (0, "errored"), (1, None)}
        # Each row: the command, each (exit code, status) it may give, the fields of its JSON object, and what the
        # worker uses. The status is None when stdout is empty.
        steps = (
            (version, {(1, None)}, set(), "exit code: no host"),
            (stop, {(0, "notRunning")}, common, "exit code: no host is left"),
            (start, started, ready, "status and serverName, with exit code 0 only"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (start, started, ready, "the same; the running host stays"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (pair, {(1, None)}, set(), "exit code: no account, so no code"),
            (stop, {(0, "stopped")}, common, "exit code: no host is left"),
            (version, {(1, None)}, set(), "exit code: no host"),
        )
        hosts: set[tuple[int, str]] = set()
        said = ""
        for number, (command, outcomes, fields, use) in enumerate(steps, 1):
            code, answer = self.codex(*command)
            said += f"\n{number}. {' '.join(command)} ({use}): {code} {self.errors}"
            self.assertIn((code, None if answer is None else answer["status"]), outcomes, said)
            self.assertLessEqual(fields if code == 0 else set(), set(answer or {}), said)
            if command != version:
                continue
            # Codex also starts `git` for its plugin list, so count only the host and its updater.
            found = self.processes("app-server")
            self.assertEqual(len(found), 1 if code == 0 else 0, f"one host and no updater, or nothing{said}")
            if code == 0:
                self.assertEqual(answer["appServerVersion"], PINNED_VERSION)
                self.assertEqual(stat.S_IMODE(self.socket.parent.stat().st_mode), 0o700)
                self.assertEqual(found, hosts or found, f"a second start leaves the running host alone{said}")
            hosts = found

    def test_start_works_after_the_host_was_killed(self) -> None:
        self.start()
        [(host, _started)] = self.processes("app-server")
        os.kill(host, signal.SIGKILL)
        end_processes(self.processes())
        records = [path.read_text(encoding="utf-8") for path in (self.home / "app-server-daemon").glob("*.pid")]
        self.assertTrue(any(re.search(rf'"pid":\s*{host}\b', record) for record in records),
                        "the killed host's process number is still on file")
        # A new container has an empty /tmp, where the socket itself is; the link to it is in the kept folder.
        self.socket.resolve().unlink(missing_ok=True)
        self.assertTrue(self.socket.is_symlink())
        self.assertEqual(self.version(), "down")
        self.start()

    def test_a_chat_gets_its_tools_folders_and_sandbox_from_the_app(self) -> None:
        tool = self.root / "two_tools.py"
        tool.write_text(TWO_TOOLS, encoding="utf-8")
        extra = self.root / "extra"
        extra.mkdir()
        (self.home / "config.toml").write_text(textwrap.dedent(f"""\
            sandbox_mode = "workspace-write"
            [sandbox_workspace_write]
            writable_roots = ["{extra}"]
            [mcp_servers.rivet]
            command = "{sys.executable}"
            args = ["{tool}"]
            required = false
            [mcp_servers.rivet.tools.look]
            approval_mode = "approve"
            [mcp_servers.rivet.tools.change]
            approval_mode = "prompt"
            """), encoding="utf-8")
        self.start()
        client = HostClient(self.socket)
        self.addCleanup(client.connection.close)
        chat = client.request("thread/start", {"cwd": str(self.root)})
        self.assertIn(str(extra), chat["sandbox"]["writableRoots"])
        servers = client.request("mcpServerStatus/list", {"threadId": chat["thread"]["id"]})["data"]
        self.assertEqual([(server["name"], set(server["tools"])) for server in servers],
                         [("rivet", {"look", "change"})])
        self.assertEqual(client.request("remoteControl/status/read", {})["serverName"], socket.gethostname())
        # The programs between the host and a running command show which bwrap started it.
        with ThreadPoolExecutor(1) as pool:
            command = pool.submit(client.request, "command/exec",
                                  {"command": ["sleep", "3"], "cwd": str(extra)})
            programs: set[str] = set()
            while not command.done():
                for pid, _started in {found for host, _ in self.processes() for found in process_tree(host)}:
                    with contextlib.suppress(OSError):
                        programs.add(os.readlink(f"/proc/{pid}/exe"))
                time.sleep(0.1)
            self.assertEqual(command.result()["exitCode"], 0, command.result())
        self.assertEqual({name for name in programs if "bwrap" in name}, {"/opt/codex-sandbox/bwrap.real"})

    def test_a_session_gets_write_access_but_no_more_than_the_managed_rules_allow(self) -> None:
        """Why server.py starts no host while the app option is read-only: a session over its socket may write."""
        rules = tomllib.loads(Path("/etc/codex/requirements.toml").read_text(encoding="utf-8"))
        sandboxes = {"readOnly": "read-only", "workspaceWrite": "workspace-write",
                     "dangerFullAccess": "danger-full-access"}
        work = self.root / "work"
        work.mkdir()
        # The sandbox that ensure_runtime_files() writes, whatever the option says.
        (self.home / "config.toml").write_text('sandbox_mode = "workspace-write"\n', encoding="utf-8")
        self.start()
        client = HostClient(self.socket)
        self.addCleanup(client.connection.close)
        full, never = {"sandbox": "danger-full-access"}, {"approvalPolicy": "never"}
        cases = (  # name, what the session asks for, the sandbox it must get, or None for any that the rules allow
            ("nothing", {}, "workspaceWrite"),
            ("Full access", full, None),
            ("another approval policy", never, None),
            ("another reviewer", {"approvalsReviewer": "auto_review"}, None),
            ("all three", {**full, **never, "approvalsReviewer": "auto_review"}, None),
        )
        for name, asked, sandbox in cases:
            with self.subTest(name):
                answer = client.call("thread/start", {"cwd": str(work), **asked})
                if sandbox is None and "error" in answer:
                    continue  # A refusal gives nothing.
                got = answer["result"]
                self.assertIn(got["sandbox"]["type"], [sandbox] if sandbox else sandboxes)
                self.assertIn(sandboxes[got["sandbox"]["type"]], rules["allowed_sandbox_modes"])
                self.assertIn(got["approvalPolicy"], rules["allowed_approval_policies"])
                self.assertIn(got["approvalsReviewer"], rules["allowed_approvals_reviewers"])
        # The same for one command that brings its own sandbox: the file outside the work folder never appears.
        outside = self.root / "outside.txt"
        client.call("command/exec", {"command": ["touch", str(outside)], "cwd": str(work),
                                     "sandboxPolicy": {"type": "dangerFullAccess"}})
        self.assertFalse(outside.exists())

    def test_the_feature_decisions_from_outside_stay_off(self) -> None:
        """Codex knows the key in /etc/codex/managed_config.toml, and a client that asks for it does not get it."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        for name, asked in (("nothing asked", []), ("asked for", ["-c", "features.statsig_gates=true"])):
            with self.subTest(name):
                done = subprocess.run([CODEX, *asked, "features", "list"], env=env, cwd=self.root, text=True,
                                      stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                rows = [line.split() for line in done.stdout.splitlines() if line.strip()]
                self.assertEqual([row[-1] for row in rows if row[0] == "statsig_gates"], ["false"], done.stdout)

    def write_worker_config(self) -> list[str]:
        """Let the worker's own start write config.toml in this home; return the options of the terminal's Codex."""
        import server
        from app_folders import isolated_app_folders

        media = self.root / "media"
        media.mkdir()
        # hass-mcp needs a Supervisor, so its option is off, as in worker_app_server_args.
        options = {**server.state.default_options, "home_assistant_mcp": False}
        with (isolated_app_folders(server, self.root / "app"),
              patch.multiple(server.paths, codex_home=self.home, codex_config_path=self.home / "config.toml",
                             media_root=media, codex_workdir=media / ".agents" / "codex"),
              patch.object(server, "read_options", lambda: dict(options))):
            server.ensure_runtime_files()
            return server.terminal_launch()[2][1:]

    def test_the_person_stays_the_reviewer_when_a_chat_names_none(self) -> None:
        """Since 0.180.0 Codex takes its own reviewer for a workspace-write chat on OpenAI's service that names none.

        The last row of the table is that choice, without the worker's setting: it shows that the others could fail.
        """
        (self.root / "workspace").mkdir()
        terminal = self.write_worker_config()
        page, _names = worker_app_server_args(self.root)
        config = self.home / "config.toml"
        written = config.read_text(encoding="utf-8")
        without = "".join(line for line in written.splitlines(keepends=True)
                          if not line.startswith("approvals_reviewer"))
        self.assertNotEqual(without, written)
        # Only OpenAI's own provider gets the new choice. No turn runs, so nothing is sent to the stand-in's address.
        stand_in: Any = SimpleNamespace(base_url="http://127.0.0.1:9/v1")
        openai = ["-c", 'model_provider="openai"']
        cwd = {"cwd": str(self.root / "workspace")}

        def check(answer: dict[str, Any], reviewer: str) -> None:
            # On another provider Codex keeps the person, so the check would prove nothing there.
            self.assertEqual(answer["modelProvider"], "openai")
            self.assertEqual((answer["sandbox"]["type"], answer["approvalPolicy"], answer["approvalsReviewer"]),
                             ("workspaceWrite", "on-request", reviewer))

        for name, text, arguments, reviewer in (
            ("the page's process", written, page, "user"),
            ("the command line in the terminal", written, terminal, "user"),
            ("Codex's own choice", without, [], "auto_review"),
        ):
            with self.subTest(name):
                config.write_text(text, encoding="utf-8")
                app = AppServer(self.root, stand_in, openai, arguments, self.home)
                try:
                    app.initialize()
                    check(app.request("thread/start", cwd), reviewer)
                finally:
                    app.close()
        with self.subTest("the host's socket"):
            config.write_text(written, encoding="utf-8")
            self.start()
            client = HostClient(self.socket)
            self.addCleanup(client.connection.close)
            check(client.request("thread/start", cwd), "user")


if __name__ == "__main__":
    unittest.main(verbosity=2)
