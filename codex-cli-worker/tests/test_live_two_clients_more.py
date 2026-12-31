"""The table of gaps the later cards depend on, asked of one Codex host by two clients on one chat.

Each row prints the working requests and the returned fields; a row fails only when a step could not be made, or when
a call did not reach a tool program, and a method the host does not know fails the row so the promise that needs it
does not ship on it. The last row ends the host, so it runs last.

Split from test_live_two_clients.py, which says what the proof is and how to run it. The host, the two clients and
the turns come from TwoClientsShared there; it holds no test method.
"""

from __future__ import annotations

import importlib.util
import json
import queue
import signal
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_proofs import (
    NO_NETWORK_NAMESPACE,
    THREAD,
    WAIT,
    AppServer,
    needs_cli,
    pid_alive,
    ready_servers,
    tool_calls,
    tool_processes,
    wait_ready,
)
from test_live_two_clients import SocketClient, TwoClientsShared


def missing_capability(answer: dict[str, Any]) -> str | None:
    """Return the host's words for "this method is not here" when its answer says so; else None.

    A method the pinned host does not know is a missing protocol capability: the row that needs it fails, so the
    promise that depends on the method does not ship on it.
    """
    error = answer.get("error") or {}
    text = str(error.get("message") or "")
    if error.get("code") == -32601 or any(word in text.lower() for word in
                                          ("not found", "unknown method", "unsupported method", "no such method")):
        return text or "the host gave no words"
    return None


def turn_ids(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["id"] for entry in entries]


def turn_entry(entries: list[dict[str, Any]], turn_id: str) -> dict[str, Any] | None:
    return next((entry for entry in entries if entry["id"] == turn_id), None)


@unittest.skipUnless(importlib.util.find_spec("websocket"), "websocket-client is required")
@needs_cli
class GapsForTheLaterCards(TwoClientsShared, unittest.TestCase):
    def test_the_gaps_the_later_cards_depend_on(self) -> None:
        """The table of questions cards 2 and 3 answer: each row asks the pinned host one question and records what it answers.

        The working requests and the returned fields print here, so the next cards can use them. A row fails only when
        a step could not be made; an answer the cards did not expect is recorded, not refused. The last row ends the
        host, so it runs last. The ChatGPT app's own behaviour stays [not seen] until the owner's test.
        """
        opened = {"cwd": str(self.root / "workspace")}
        self.chat = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        # Codex saves a chat at its first turn, and only a saved chat can be opened by the other client.
        self.assertEqual(self.a.ended(self.start(self.a, "opened", {"final": "Chat opened"})), "completed")
        rows = (  # the gap, and the row that asks about it
            ("the page's tools on a chat of the app", self.page_tools_of_an_app_chat),
            ("join an already-loaded thread", self.join_a_loaded_thread),
            ("one chat, one mode", self.one_mode_for_the_chat),
            ("every loaded thread", self.list_every_loaded_thread),
            ("paginated turn history", self.paginated_turn_history),
            ("a graceful stop and a late start", self.a_late_start_meets_a_stop),
        )
        for name, probe in rows:
            print(f"\nGap for the later cards: {name}.")
            with self.subTest(gap=name):
                probe(opened)

    def page_tools_of_an_app_chat(self, opened: dict[str, Any]) -> None:
        """Check the real worker guards with the thread identities from live MCP calls."""
        import server
        import tool_threads
        from chat_stores import fresh_data

        page = self.chat
        self.b.request("thread/resume", {**opened, "threadId": page})
        foreign = self.fresh_chat(opened, "foreign")
        task_id = "shared-page"
        data = fresh_data(server, self.root / "exports")
        schedules = server.schedule_api.Service(replace(
            server.schedule_service.worker, ha_data=data, data_root=lambda: self.root, schedule_timezone=lambda: "UTC",
        ))
        github = server.github_access.GitHubService(
            self.root / "github", find_task=lambda thread: server.github_access.find_task_by_thread(data, thread),
        )
        probes = {
            "home_assistant_data": ("exchange_info", {}, data.dispatch),
            "codex_github": ("github_git", {"operation": "repos"},
                             lambda payload: github.answer(json.dumps(payload).encode())),
        }
        if "codex_scheduling" in self.names:
            probes["codex_scheduling"] = ("list_schedules", {}, schedules.dispatch)
        steps = [{"tool": (name, tool), "arguments": args} for name, (tool, args, _) in probes.items()]

        with patch.dict(server.state.tasks, {task_id: {"status": "completed", "current_turn_id": "page-turn"}}), \
             patch.object(github, "can_work", return_value=True), \
             patch.object(github, "status", return_value={"account": None, "repositories": []}), \
             patch.object(github, "connected_repositories", return_value=[]):
            self.addCleanup(tool_threads.CHATS.release, task_id)
            self.addCleanup(data.end, task_id)
            for case, client, chat, bound, active, accepted in (
                ("unbound", self.b, page, False, False, False),
                ("subscribed-idle", self.b, page, True, False, False),
                ("foreign", self.b, foreign, True, True, False),
                ("page", self.a, page, True, True, True),
            ):
                with self.subTest(case=case):
                    if bound:
                        self.assertTrue(tool_threads.CHATS.bind(task_id, page))
                    task = server.state.tasks[task_id]
                    if active and task["status"] != "running":
                        task["status"] = "running"
                        data.begin(task_id)
                        data.set_exchange_info(task_id, {"backup_folder": "fixture-folder"})
                    before = {name: len(tool_calls(self.root, [name])) for name in probes}
                    turn = self.start_on(client, chat, case, *steps, {"final": "called"})
                    self.assertEqual(client.ended(turn), "completed")
                    for name, (_, _, dispatch) in probes.items():
                        (_, params), = tool_calls(self.root, [name])[before[name]:]
                        thread = tool_threads.thread_id_from_call(params)
                        self.assertEqual(thread, chat)
                        tool_args = dict(params["arguments"])
                        if name == "home_assistant_data":
                            payload = {"operation": params["name"], "thread_id": thread, **tool_args}
                        else:
                            operation = tool_args.pop("operation") if name == "codex_github" else params["name"]
                            payload = {"operation": operation, "thread_id": thread, "arguments": tool_args}
                        try:
                            result = dispatch(payload)
                        except ValueError:
                            self.assertFalse(accepted, name)
                        else:
                            if name == "home_assistant_data":
                                self.assertTrue(accepted, name)
                                self.assertEqual(result["backup_folder"], "fixture-folder")
                            else:
                                self.assertEqual(result["ok"], accepted, name)
                    print(f"{case}: worker accepted MCP calls: {accepted}; servers: {list(probes)}.")

    # Helpers for the rows ------------------------------------------------------------------------------------
    def ask(self, client: SocketClient, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request to the host; fail the row when the host does not know the method."""
        answer = client.call(method, params)
        missing = missing_capability(answer)
        self.assertIsNone(missing, f"the host has no {method}: {answer.get('error')}")
        return answer

    def collected(self, client: SocketClient, after: int, seconds: float = 3.0) -> list[dict[str, Any]]:
        """Return the notifications `client` receives in `seconds`; a quiet host gives an empty list."""
        deadline = time.monotonic() + seconds
        found: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            with client.changed:
                found = list(client.messages[after:])
            time.sleep(0.1)
        return found

    @staticmethod
    def fields(value: Any) -> str:
        """Name the keys of one answer, so the next cards can see the shape the host returned."""
        return ", ".join(value.keys()) if isinstance(value, dict) else type(value).__name__

    def can_write(self, client: SocketClient, chat: str, name: str) -> bool:
        """Run one turn on `chat` with no mode of its own that writes a file; return whether the file is there."""
        target = self.root / "workspace" / f"{name}.txt"
        turn = self.start_on(client, chat, name, {"shell": f"echo x > {target}"}, {"final": name})
        self.assertEqual(client.ended(turn), "completed", name)
        return target.exists()

    def tools_running(self) -> bool:
        """Return True while the last relay of every required tool program of the host is alive.

        One app-server process holds the tool programs of every thread it loads, so the programs of one loaded chat
        are the programs of the host, and this is what they are.
        """
        programs = tool_processes(self.root, self.required_names())
        return all(programs[name] and pid_alive(programs[name][-1]) for name in self.required_names())

    def load_chat(self, client: SocketClient, chat: str, opened: dict[str, Any]) -> None:
        """Load one chat on one client, and wait for the tool programs only while the host has none running yet.

        A client that joins a loaded chat is told no startup status: the table's first row prints what the joiner is
        told, and it is none. So a wait for those notices would run to its timeout while a loaded chat keeps the
        programs running. With no program running, the resume starts them again and each one answers (P1 and P3 of
        test_live_proofs_more.py).
        """
        mark = client.mark()
        running = self.tools_running()
        self.assertEqual(client.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        if not running:
            wait_ready(client, self.required_names(), mark)

    def fresh_chat(self, opened: dict[str, Any], name: str) -> str:
        """Start and save one chat on A, and open it on B; return its id."""
        chat = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.a.ended(self.start_on(self.a, chat, name, {"final": name})), "completed")
        self.b.request("thread/resume", {**opened, "threadId": chat})
        return chat

    def restart_host(self) -> None:
        """End the host and start a new one on the same socket; reconnect two clients, as a host restart does."""
        for client in (self.a, self.b):
            client.close()
        self.host.close()
        self.socket_path.unlink(missing_ok=True)
        self.host = AppServer(self.root, self.model, ["--listen", f"unix://{self.socket_path}",
                                                      "-c", "thread_unload_delay_secs=0"], self.tool_args)
        self.apps.append(self.host)
        self.until(lambda: self.socket_path.exists() or self.host.proc.poll() is not None, "the new host made no socket")
        for _number in range(2):
            self.apps.insert(0, SocketClient(self.socket_path))
            self.apps[0].initialize()
        self.b, self.a = self.apps[:2]

    # The rows -------------------------------------------------------------------------------------------------
    def join_a_loaded_thread(self, opened: dict[str, Any]) -> None:
        """Card 2 joins a thread the host already loaded: what does the join tell the joiner about the running turn and the tools?"""
        release = threading.Event()
        self.addCleanup(release.set)
        turn = self.start(self.a, "join", {"hold": release}, {"final": "joined"})
        self.until(lambda: self.model.requests_for("join"), "A's turn did not reach the model")
        joiner = SocketClient(self.socket_path)
        self.apps.insert(0, joiner)
        joiner.initialize()
        mark = joiner.mark()
        thread = joiner.request("thread/resume", {**opened, "threadId": self.chat})["thread"]
        print(f"thread/resume: thread fields {self.fields(thread)}; status {thread['status']}.")
        seen = self.collected(joiner, mark)
        running_notices = [m["method"] for m in seen if "method" in m and turn in json.dumps(m.get("params", {}))]
        print(f"Join notices that carry the running turn ID: {running_notices}; "
              f"tool startup notices: {ready_servers(joiner, mark)}.")
        params = {"threadId": self.chat, "limit": 50}
        listed = joiner.request("thread/turns/list", params)
        current = turn_entry(listed["data"], turn)
        self.assertIsNotNone(current, listed)
        self.assertEqual(current["status"], "inProgress")
        print(f"thread/turns/list {params}: {self.fields(listed)}; running turn: {current['id'], current['status']}.")
        for name in self.required_names():
            params = {"threadId": self.chat, "serverName": name}
            status = joiner.request("mcpServerStatus/list", params)
            entry, = status["data"]
            self.assertEqual(entry["name"], name)
            self.assertTrue(entry["tools"], entry)
            print(f"mcpServerStatus/list {params}: {self.fields(entry)}; runtime: {entry.get('runtimeStatus')}; "
                  f"tools: {list(entry['tools'])}.")
        joiner.close()
        release.set()
        self.assertEqual(self.a.ended(turn), "completed")

    def one_mode_for_the_chat(self, opened: dict[str, Any]) -> None:
        """Card 4: one chat has one permission mode; the page's choice reaches the next turn on either side, a chat
        the page never opens keeps the mode the other side chose on it, and what Codex retains on its own is recorded."""
        if NO_NETWORK_NAMESPACE:
            # The row reads each choice through a sandboxed command, which cannot run without a network namespace.
            print(f"Mode of the next turn: [not seen] ({NO_NETWORK_NAMESPACE}).")
            return
        read_only = {"sandboxPolicy": {"type": "readOnly", "networkAccess": False}}

        def choose(chat: str, label: str, client: SocketClient | None = None) -> None:
            """Apply the page's Read only choice to one chat; record whether the host took it."""
            params = {"threadId": chat, **read_only}
            result = (client or self.a).request("thread/settings/update", params)
            print(f"thread/settings/update ({label}) {params}: {result}.")

        def kept(chat: str, name: str, client: SocketClient, when: str) -> None:
            """Run one turn with no mode on the chat and record whether it kept the Read only choice."""
            wrote = self.can_write(client, chat, name)
            print(f"{when}, the next turn with no mode: {'may write: the choice was dropped' if wrote else 'keeps the Read only choice'}.")

        # One chat has one permission mode: the page's idle choice reaches the other side's next turn.
        chat = self.fresh_chat(opened, "mode-idle")
        self.assertTrue(self.can_write(self.b, chat, "mode-writable-control"))
        choose(chat, "the chat is idle")
        kept(chat, "mode-idle-turn", self.b, "After the page's choice while the chat is idle")
        # A choice made during a running turn reaches the next turn too, after that turn ends normally.
        chat = self.fresh_chat(opened, "mode-during")
        release = threading.Event()
        self.addCleanup(release.set)
        held = self.start_on(self.a, chat, "mode-held", {"hold": release}, {"final": "held done"})
        self.until(lambda: self.model.requests_for("mode-held"), "the held turn did not reach the model")
        choose(chat, "a turn of the chat is running")
        release.set()
        self.assertEqual(self.a.ended(held), "completed")
        kept(chat, "mode-during-turn", self.b, "After a choice made during a running turn ended normally")
        chat = self.fresh_chat(opened, "mode-error")
        choose(chat, "before an errored turn")

        def reject(handler: Any) -> None:
            handler.send_error(400)

        with patch.object(self.model.http.RequestHandlerClass, "do_POST", reject):
            errored = self.start_on(self.a, chat, "mode-error-turn", {"final": "unused"})
            self.assertEqual(self.a.ended(errored), "failed")
        kept(chat, "mode-after-error", self.b, "After a failed turn")
        # What Codex retains on its own: after an interrupted turn, after an unload, and after a host restart.
        chat = self.fresh_chat(opened, "mode-interrupt")
        choose(chat, "before an interrupted turn")
        release = threading.Event()
        self.addCleanup(release.set)
        held = self.start_on(self.b, chat, "mode-held-i", {"hold": release}, {"final": "interrupted"})
        self.until(lambda: self.model.requests_for("mode-held-i"), "the held turn did not reach the model")
        self.b.request("turn/interrupt", {"threadId": chat, "turnId": held})
        self.assertEqual(self.b.ended(held), "interrupted")
        release.set()
        kept(chat, "mode-after-interrupt", self.b, "After an interrupted turn")
        chat = self.fresh_chat(opened, "mode-unload")
        choose(chat, "before an unload")
        self.a.request("thread/unsubscribe", {"threadId": chat})
        self.b.request("thread/unsubscribe", {"threadId": chat})
        self.until(lambda: chat not in self.a.request("thread/loaded/list", {})["data"], "the chat stayed loaded")
        mark = self.a.mark()
        self.assertEqual(self.a.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        wait_ready(self.a, self.required_names(), mark)
        kept(chat, "mode-after-unload", self.a, "After an unload")
        # A chat the page never opens keeps the mode the other side chose on it: its Remote Control mode.
        never = self.b.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.b.ended(self.start_on(self.b, never, "never-open", {"final": "opened by the other side"})), "completed")
        choose(never, "a chat the page never opens", self.b)
        kept(never, "never-open-turn", self.b, "On a chat the page never opened")
        # A host restart: whether a new host honours the saved choice before a phone turn, the page never contacting it.
        chat = self.fresh_chat(opened, "mode-restart")
        choose(chat, "before a host restart")
        self.restart_host()
        mark = self.b.mark()
        self.assertEqual(self.b.request("thread/resume", {**opened, "threadId": chat})["thread"]["id"], chat)
        wait_ready(self.b, self.required_names(), mark)
        kept(chat, "mode-after-restart", self.b, "After a host restart, before any page contact")
        unknown = self.a.call("thread/settings/update",
                              {"threadId": "00000000-0000-0000-0000-000000000000", **read_only})
        print(f"A choice for a thread the host does not hold: {unknown.get('error', 'no error')}.")

    def list_every_loaded_thread(self, opened: dict[str, Any]) -> None:
        """Cards 5 and 6: what an observing client sees of every loaded thread, and of a thread it never subscribed to."""
        # Whatever the mode row left behind, the shared chat is loaded again here; the second chat starts below.
        self.load_chat(self.a, self.chat, opened)
        other = self.a.request("thread/start", {**THREAD, **opened})["thread"]["id"]
        self.assertEqual(self.a.ended(self.start_on(self.a, other, "listed", {"final": "the other chat"})), "completed")
        self.b.request("thread/resume", {**opened, "threadId": other})
        release = threading.Event()
        self.addCleanup(release.set)
        held = self.start_on(self.b, other, "listed-held", {"hold": release}, {"final": "listed done"})
        self.until(lambda: self.model.requests_for("listed-held"), "the held turn did not reach the model")
        observer = SocketClient(self.socket_path)  # A third client: it never subscribes to either chat.
        self.apps.insert(0, observer)
        observer.initialize()
        # The listing across pages: the card asks for it, and a host that pages the list would show one page only.
        ids, cursor = set(), None
        while True:
            params = {"limit": 1, "cursor": cursor}
            loaded = observer.request("thread/loaded/list", params)
            self.assertFalse(ids.intersection(loaded["data"]), loaded)
            ids.update(loaded["data"])
            print(f"thread/loaded/list {params}: {loaded}.")
            cursor = loaded["nextCursor"]
            if cursor is None:
                break
            self.assertTrue(loaded["data"], loaded)
        self.assertLessEqual({self.chat, other}, ids)
        for chat, expected in ((self.chat, "idle"), (other, "active")):
            params = {"threadId": chat, "includeTurns": False}
            thread = observer.request("thread/read", params)["thread"]
            self.assertEqual(thread["status"]["type"], expected)
            print(f"thread/read {params}: thread.status={thread['status']}.")
        mark = observer.mark()
        release.set()
        self.assertEqual(self.b.ended(held), "completed")
        seen = self.collected(observer, mark, 1.0)
        work = sorted({m["method"] for m in seen if "method" in m and other in json.dumps(m.get("params", {}))})
        print(f"Notifications on an unsubscribed thread as it finishes: {work}; "
              "compare with thread/read status to see which work a restart watcher must query.")

        self.observe_approval_and_command(observer, other)

    def observe_approval_and_command(self, observer: SocketClient, chat: str) -> None:
        """Record what an unsubscribed client learns while approval and command work is outstanding."""
        from approvals import COMMAND_APPROVAL, decision_result

        workspace = self.root / "workspace"
        started, finish = workspace / "command-started", workspace / "command-finish"
        mark = observer.mark()
        turn = self.start_on(
            self.b, chat, "unsubscribed-command",
            {"shell": f'touch "{started}"; while [ ! -e "{finish}" ]; do sleep 0.1; done',
             "sandbox_permissions": "require_escalated", "justification": "Run a local command"},
            {"final": "command done"},
        )
        approval = self.b.wait_for(lambda m: m.get("method") == COMMAND_APPROVAL
                                   and m["params"].get("turnId") == turn)
        try:
            for phase in ("pending approval", "running command"):
                params = {"threadId": chat, "includeTurns": False}
                answer = observer.call("thread/read", params)
                status = answer.get("result", {}).get("thread", {}).get("status")
                with observer.changed:
                    notices = [(m["method"], self.fields(m["params"])) for m in observer.messages[mark:]
                               if "method" in m and chat in json.dumps(m.get("params", {}))]
                    mark = len(observer.messages)
                method = COMMAND_APPROVAL if phase == "pending approval" else "item/started"
                seen = any(name == method for name, _ in notices)
                print(f"Unsubscribed observer during {phase}: thread/read {params} returned "
                      f"{status or answer.get('error')}; {method} seen: {seen}; "
                      f"notices and fields: {notices or 'none'}.")
                if phase == "pending approval":
                    self.b.send({"id": approval["id"], "result": decision_result("command", "allow")})
                    self.until(started.exists, "the approved command did not start")
        finally:
            finish.touch()
        self.assertEqual(self.b.ended(turn), "completed")

    def paginated_turn_history(self, opened: dict[str, Any]) -> None:
        """Card 7: a reload or reconnect fills missed history by turn ID, from a paginated thread/turns/list."""
        chat = self.chat
        self.b.request("thread/unsubscribe", {"threadId": chat})
        step_turn = self.start_on(self.a, chat, "hist-step", {"shell": "echo step"},
                                  {"final": "the history keeps its steps"})
        self.assertEqual(self.a.ended(step_turn), "completed")
        last = self.start_on(self.a, chat, "hist-last", {"final": "the history ends"})
        self.assertEqual(self.a.ended(last), "completed")
        reader = SocketClient(self.socket_path)
        self.apps.insert(0, reader)
        reader.initialize()

        def walk(client: SocketClient) -> list[dict[str, Any]] | None:
            params: dict[str, Any] = {"threadId": chat, "limit": 1, "itemsView": "full"}
            entries = []
            for _ in range(12):  # The fixture saves fewer than twelve turns.
                answer = client.call("thread/turns/list", params)
                if missing := missing_capability(answer):
                    print(f"thread/turns/list {params}: [not seen] {missing}.")
                    return None
                result = answer["result"]
                print(f"thread/turns/list {params}: fields {self.fields(result)}, "
                      f"turn ids {turn_ids(result['data'])}.")
                entries.extend(result["data"])
                cursor = result["nextCursor"]
                if cursor is None:
                    return entries
                self.assertTrue(result["data"], result)
                params["cursor"] = cursor
            self.fail("history pagination did not reach the end")

        before_pages = walk(reader)
        if before_pages is None:
            return
        ids = turn_ids(before_pages)
        self.assertEqual(ids[:2], [last, step_turn])
        whole = self.ask(self.a, "thread/turns/list", {"threadId": chat, "limit": 50, "itemsView": "full"})
        all_turns = whole["result"]["data"]
        print(f"One read of every turn holds the ids: {turn_ids(all_turns)}; the same as the pages: "
              f"{turn_ids(all_turns) == ids}; one entry holds: {self.fields(all_turns[-1]) if all_turns else 'none'}.")
        step_entry = turn_entry(all_turns, step_turn)
        self.assertEqual(turn_ids(all_turns), ids)
        self.assertIsNotNone(step_entry)
        print(f"Full history entry for the recorded turn id: {json.dumps(step_entry)}. "
              "startedAt is in whole seconds, so it cannot disambiguate turns in the same second.")
        # The running status of a turn that runs while the list is read.
        release = threading.Event()
        self.addCleanup(release.set)
        held = self.start_on(self.a, chat, "hist-held", {"hold": release}, {"final": "held history"})
        reads: list[dict[str, Any] | None] = []

        def listed_as_running() -> bool:
            """Read the list once more; the host answers turn/start before the list holds the new turn."""
            during = self.ask(reader, "thread/turns/list", {"threadId": chat, "limit": 50, "itemsView": "full"})
            reads.append(turn_entry(during["result"]["data"], held))
            return reads[-1] is not None

        self.until(listed_as_running, "the running turn never came into the history list")
        running_entry = reads[-1]
        self.assertEqual(running_entry["status"], "inProgress")
        print(f"Running history entry: {running_entry['id'], running_entry['status']}; in the first read after the "
              f"turn/start answer: {'yes' if len(reads) == 1 else f'no, it came with read {len(reads)}'}.")
        release.set()
        self.assertEqual(self.a.ended(held), "completed")
        # After a host restart the ids, the answers and the steps must still be there, by turn ID.
        self.restart_host()
        self.load_chat(self.a, chat, opened)
        after = self.ask(self.a, "thread/turns/list", {"threadId": chat, "limit": 50, "itemsView": "full"})
        after_turns = after["result"]["data"]
        self.assertEqual(turn_ids(after_turns), [held, *ids])
        after_pages = walk(self.a)
        if after_pages is not None:
            self.assertEqual(turn_ids(after_pages), [held, *ids])
            before_times = {entry["id"]: entry.get("startedAt") for entry in before_pages}
            after_times = {entry["id"]: entry.get("startedAt") for entry in after_pages}
            print(f"Paged startedAt before restart: {before_times}; after restart: {after_times}; "
                  f"same for earlier turns: {before_times == {key: after_times[key] for key in ids}}.")
        for entry in (step_entry, turn_entry(after_turns, step_turn)):
            self.assertIsNotNone(entry)
            items = {item["type"]: item for item in entry["items"]}
            self.assertLessEqual({"userMessage", "commandExecution", "agentMessage"}, set(items))
            self.assertIn("hist-step", json.dumps(items["userMessage"]))
            self.assertEqual(items["agentMessage"]["text"], "the history keeps its steps")
        print(f"After restart, full history kept the messages, command step and stable ids: {turn_ids(after_turns)}.")

    def a_late_start_meets_a_stop(self, opened: dict[str, Any]) -> None:
        """How a graceful stop meets a thread that starts late; this row ends the host, so it runs last."""
        chat = self.fresh_chat(opened, "stop")
        release = threading.Event()
        self.addCleanup(release.set)
        held = self.start_on(self.b, chat, "stop-held", {"hold": release}, {"final": "finished before stop"})
        self.until(lambda: self.model.requests_for("stop-held"), "the active turn did not reach the model")
        # SIGINT requests the foreground app-server's graceful shutdown.
        self.host.proc.send_signal(signal.SIGINT)
        late = {"threadId": self.chat, "input": [{"type": "text", "text": "[script:stop-late]"}]}
        self.model.scripts["stop-late"] = [{"final": "late turn completed"}]
        answers: list[dict[str, Any]] = []

        def start_late() -> None:
            try:
                answers.append(self.a.call("turn/start", late))
            except (OSError, queue.Empty):
                return

        mark = self.b.mark()
        sender = threading.Thread(target=start_late, daemon=True)
        sender.start()
        sender.join(timeout=1)
        release.set()
        self.assertEqual(self.host.proc.wait(timeout=WAIT), 0)
        sender.join(timeout=1)
        completed = [notice["params"]["turn"] for notice in self.b.notices("turn/completed", mark)]
        print(f"SIGINT followed by turn/start {late}: {answers or 'no RPC response'}; "
              f"original turn {held}: {[turn['status'] for turn in completed if turn['id'] == held]}; "
              f"late turn reached the model: {bool(self.model.requests_for('stop-late'))}.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
