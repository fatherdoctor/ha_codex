"""Two chats work at the same time: which message starts, which one waits, and what stays with its own chat.

The stand-in for Codex keeps each turn open until the test ends it. It is the live process (warm_start on) and the
process of one exchange (warm_start off).
"""
from __future__ import annotations

import json
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_chat_commands as commands
import test_live_exchange as live
from test_approvals import HA_USERS, ingress_as
from test_scheduling import proposal
from test_server import SHIPPED_SIMULTANEOUS_CHATS, server
import schedule_api  # After test_server, which puts the worker folder on the path.

PERMISSION_REQUEST = 900


class HeldCodex(live.LiveCodex):
    """The live stand-in with turns that stay open, and the worker's answers to Codex's own requests."""

    def __init__(self) -> None:
        super().__init__(hold=True)
        self.answers: dict[int, dict] = {}

    def write(self, line: str) -> int:
        message = json.loads(line)
        if "method" in message:
            return super().write(line)
        self.answers[message["id"]] = message.get("result")
        return len(line)

    def close(self) -> None:
        """End the error output, which the process of one exchange does when its input closes."""
        self.stderr.lines.put("")


class ParallelChatTests(unittest.TestCase):
    """Send messages to several chats through the worker's API while the turns of others are open."""

    chat = commands.ChatCommandTests.chat
    post = commands.ChatCommandTests.post
    join = commands.ChatCommandTests.join

    def setUp(self):
        shipped = patch.dict(server.DEFAULT_OPTIONS, {"simultaneous_chats": SHIPPED_SIMULTANEOUS_CHATS})
        shipped.start()  # Before the options are copied from the defaults.
        self.addCleanup(shipped.stop)
        commands.ChatCommandTests.setUp(self)  # The same isolated worker, with another stand-in for Codex.
        self.processes: list[HeldCodex] = []
        for owner, name in ((server, "spawn_live_process"), (server.subprocess, "Popen")):
            self.stack.enter_context(patch.object(owner, name, side_effect=self.codex))
        self.stack.enter_context(patch.object(server, "lookup_ha_users", return_value=HA_USERS))
        self.addCleanup(self.drain)

    def codex(self, *args, **kwargs) -> HeldCodex:
        self.processes.append(HeldCodex())
        return self.processes[-1]

    def wait_for(self, condition, what: str) -> None:
        deadline = time.monotonic() + 8
        while not condition():
            self.assertLess(time.monotonic(), deadline, f"did not happen in time: {what}")
            time.sleep(0.02)

    def get(self, path: str) -> dict:
        return self.client.get(path, headers=self.headers).json

    def working(self) -> list[str]:
        return self.get("/queue")["active_task_ids"]

    def open_turns(self, task_id: str) -> list[tuple[HeldCodex, str]]:
        """The turns of this chat that Codex has open: (the process, the turn's id)."""
        session_id = server.tasks[task_id]["session_id"]
        return [(process, turn_id) for process in list(self.processes)
                for turn_id, thread_id in list(process.open_turns.items()) if thread_id == session_id]

    def send(self, task_id: str, message: str = "Check the porch light"):
        """Send a message as the page does; when it starts at once, wait until Codex has its turn."""
        response = self.post(f"/tasks/{task_id}/continue", {"message": message, "queue": True})
        self.assertIn(response.status_code, (200, 202), response.json)
        if response.status_code == 200:
            self.wait_for(lambda: self.open_turns(task_id), f"the turn of {task_id}")
        return response

    def emit(self, task_id: str, method: str, **fields) -> HeldCodex:
        """Send a message of Codex about the open turn of this chat; return its process."""
        [(process, turn_id)] = self.open_turns(task_id)
        request = {"id": fields.pop("request_id")} if "request_id" in fields else {}
        process.emit(**request, method=method, params={
            "threadId": server.tasks[task_id]["session_id"], "turnId": turn_id, **fields})
        return process

    def finish(self, task_id: str) -> None:
        """End the open turn of this chat with an answer."""
        self.wait_for(lambda: self.open_turns(task_id), f"the turn of {task_id}")
        self.emit(task_id, "item/completed", item={
            "id": f"answer-{task_id}", "type": "agentMessage", "phase": "final_answer",
            "text": json.dumps({"status": "completed", "summary": f"Answer of {task_id}"})})
        [(process, turn_id)] = self.open_turns(task_id)
        del process.open_turns[turn_id]
        process.emit(method="turn/completed", params={
            "threadId": server.tasks[task_id]["session_id"], "turn": {"id": turn_id, "status": "completed"}})

    def end(self, task_id: str) -> None:
        """End the open turn of this chat and wait until the chat no longer works."""
        self.finish(task_id)
        self.wait_for(lambda: task_id not in self.working(), f"the end of {task_id}")
        self.assertEqual(server.tasks[task_id]["status"], "completed", server.tasks[task_id].get("error"))

    def drain(self) -> None:
        """End every turn, also of the messages that still wait."""
        while working := self.working():
            for task_id in working:
                self.finish(task_id)
                self.wait_for(lambda: task_id not in self.working() or self.open_turns(task_id), f"the end of {task_id}")
        self.join()

    def running(self) -> set[str]:
        """The messages that the working chats answer now."""
        return {server.tasks[task_id]["turns"][-1]["message"] for task_id in self.working()}

    def test_a_message_starts_when_its_chat_is_free_and_a_place_is_free(self):
        cases = (
            # The option, the chats that get a message in turn, the messages that start at once, and those that
            # run after the first chat's answer. A message is named after its chat and its place in the row.
            (2, "AB", {"A0", "B1"}, {"B1"}),
            (2, "ABC", {"A0", "B1"}, {"B1", "C2"}),
            (2, "AAC", {"A0", "C2"}, {"A1", "C2"}),
            (1, "AB", {"A0"}, {"B1"}),
            (1, "AAB", {"A0"}, {"A1"}),
        )
        for warm in (True, False):
            for limit, row, first, then in cases:
                with self.subTest(warm_start=warm, simultaneous_chats=limit, messages=row):
                    self.options.update(warm_start=warm, simultaneous_chats=limit)
                    chats = {name: self.chat() for name in sorted(set(row))}
                    for place, name in enumerate(row):
                        message = f"{name}{place}"
                        self.assertEqual(self.send(chats[name], message).status_code, 200 if message in first else 202)
                    self.assertEqual(self.running(), first)
                    for path in ("/queue", "/tasks?summary=true"):
                        answer = self.get(path)
                        self.assertEqual(answer["active_task_ids"], [chats[name] for name in sorted(m[0] for m in first)])
                        self.assertEqual(answer["active_task_id"], chats["A"], "the oldest chat that works")
                        self.assertIs(answer["full"], len(first) == limit)
                    self.finish(chats["A"])
                    self.wait_for(lambda: self.running() == then, f"{then} run")
                    for message in then:
                        self.wait_for(lambda: self.open_turns(chats[message[0]]), f"Codex has {message}")
                        self.assertEqual(len(self.open_turns(chats[message[0]])), 1, "one chat never runs two turns")
                    self.drain()

    def test_a_request_that_does_not_wait_is_refused_when_every_place_is_taken(self):
        first, second, third = self.chat(), self.chat(), self.chat()
        self.send(first)
        self.send(second)
        for path, body in (("/tasks", {"prompt": "A new chat"}), (f"/tasks/{third}/continue", {"message": "Go on"})):
            with self.subTest(path=path):
                response = self.post(path, body)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json["active_task_ids"], [first, second])
                self.assertIs(response.json["full"], True)

    def test_a_permission_card_steps_and_backups_stay_with_their_chat(self):
        first, second = self.chat(), self.chat()
        for task_id in (first, second):
            self.send(task_id)
            self.emit(task_id, "item/completed", item={
                "id": "note", "type": "agentMessage", "phase": "commentary", "text": f"Reading for {task_id}."})
            copy = server.get_run_dir(task_id) / server.BACKUP_DIR / f"{task_id}.yaml"
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_text("name: Before\n", encoding="utf-8")
        codex = self.emit(first, "item/commandExecution/requestApproval", request_id=PERMISSION_REQUEST,
                          itemId="command", command="curl https://example.test", cwd="/homeassistant",
                          availableDecisions=["accept", "cancel"])
        self.wait_for(lambda: server.tasks[first].get("approvals"), "the permission card")
        for task_id, other in ((first, second), (second, first)):
            self.wait_for(lambda: f"Reading for {task_id}." in json.dumps(self.get(f"/tasks/{task_id}/activity")["steps"]),
                          f"the step of {task_id}")
            self.assertNotIn(f"Reading for {other}.", json.dumps(self.get(f"/tasks/{task_id}/activity")["steps"]))

        other_request = PERMISSION_REQUEST + 1
        other_codex = self.emit(second, "item/commandExecution/requestApproval", request_id=other_request,
                                itemId="other-command", command="curl https://example.test", cwd="/homeassistant",
                                availableDecisions=["accept", "cancel"])
        self.wait_for(lambda: server.tasks[second].get("approvals"), "the other permission card")
        [other_card] = server.tasks[second]["approvals"]
        self.assertEqual(other_card["status"], "pending")
        answer = self.client.post(f"/tasks/{second}/approvals/{other_card['approval_id']}", json={
            "decision": "allow", "turn_id": server.tasks[second]["current_turn_id"]}, **ingress_as())
        self.assertEqual(answer.status_code, 200, answer.json)
        self.wait_for(lambda: other_request in other_codex.answers, "Codex gets the other decision")
        self.assertNotIn(PERMISSION_REQUEST, codex.answers)
        self.end(second)
        self.assertEqual(self.working(), [first])
        [card] = server.tasks[first]["approvals"]
        self.assertEqual(card["status"], "pending")
        for task_id in (first, second):
            self.assertEqual(list(server.copied_files(server.get_run_dir(task_id))), [f"{task_id}.yaml"])

        answer = self.client.post(f"/tasks/{first}/approvals/{card['approval_id']}", json={
            "decision": "allow", "turn_id": server.tasks[first]["current_turn_id"]}, **ingress_as())
        self.assertEqual(answer.status_code, 200, answer.json)
        self.wait_for(lambda: PERMISSION_REQUEST in codex.answers, "Codex gets the decision")
        self.end(first)

    def test_stop_ends_only_its_own_chat(self):
        for warm in (True, False):
            with self.subTest(warm_start=warm):
                self.options["warm_start"] = warm
                stopped, other = self.chat(), self.chat()
                self.send(stopped)
                self.send(other)
                self.assertEqual(self.post(f"/tasks/{stopped}/cancel", {}).status_code, 200)
                self.wait_for(lambda: self.working() == [other], "only the other chat works")
                self.assertEqual(server.tasks[stopped]["status"], "cancelled")
                self.assertEqual(len(self.open_turns(other)), 1)
                self.end(other)

    def test_sign_in_and_sign_out_wait_until_no_chat_works(self):
        first, second = self.chat(), self.chat()
        self.send(first)
        self.send(second)
        self.end(first)
        with patch.object(server, "auth_status_payload", return_value={}):
            self.assertEqual(self.post("/auth/logout", {}).status_code, 409)
        with patch.object(server, "start_codex_login_flow") as sign_in:
            self.assertEqual(self.post("/auth/start", {"force": True}).status_code, 409)
            sign_in.assert_not_called()
        self.assertEqual(self.working(), [second])

    def test_the_option_takes_one_to_three_and_everything_else_is_two(self):
        for value, chats in ((1, 1), (2, 2), (3, 3), (0, 2), (4, 2), (True, 2), ("3", 2), (None, 2)):
            with self.subTest(simultaneous_chats=value):
                self.options["simultaneous_chats"] = value
                self.assertEqual(server.simultaneous_chats(), chats)
        del self.options["simultaneous_chats"]
        self.assertEqual(server.simultaneous_chats(), 2)

    def scheduler(self, name: str, chat_id: str):
        """The real schedule service with one approved schedule of this chat that is due now."""
        folder = self.root / name
        folder.mkdir()
        service = schedule_api.Service(replace(
            server.schedule_service.worker, data_root=lambda: folder, schedule_timezone=lambda: "UTC",
            read_options=server.read_options, start_background_task=server.start_background_task))
        engine = service.engine()
        engine.store.save(proposal(chat_id=chat_id), owner=True, now=time.time() - 3601)
        return engine

    def test_a_due_run_waits_for_a_place_and_for_its_own_chat(self):
        self.stack.enter_context(patch.object(server.scheduling, "SCHEDULED_RUNS", True))
        self.stack.enter_context(patch.object(server.protected_policy, "policy_problem", return_value=""))
        cases = (("a free place", "A", "B", True), ("no free place", "AB", "C", False), ("its own chat", "A", "A", False))
        for number, (label, busy, scheduled, starts) in enumerate(cases):
            with self.subTest(label):
                chats = {name: self.chat() for name in sorted({*busy, scheduled})}
                for name in busy:
                    self.send(chats[name])
                engine = self.scheduler(f"schedules-{number}", chats[scheduled])
                engine.tick()
                if not starts:
                    self.assertEqual(engine.store.runs(), [], "a run that waits leaves no line in the run log")
                    self.end(chats["A"])
                    engine.tick()
                self.assertEqual([run["task_id"] for run in engine.store.runs()], [chats[scheduled]])
                self.drain()


if __name__ == "__main__":
    unittest.main()
