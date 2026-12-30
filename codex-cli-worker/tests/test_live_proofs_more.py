"""The proofs that run the pinned Codex CLI on workbooks, the memory folder and the chat threads.

test_live_proofs.py says what each proof checks and how to run them; its helpers and stand-ins are used here. The
remote-control proofs (the folder of the empty Codex home, the search of its end and Codex's own `remote-control`
commands) stand in test_live_proofs_third.py, which takes the folder search of the end, the wait of each signal and
the stand-in programs of the search proof from here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_proofs import (
    CODEX,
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


# The three stand-in programs below serve the search of the end proved in test_live_proofs_third.py, which imports
# them.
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
