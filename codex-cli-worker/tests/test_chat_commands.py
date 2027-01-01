"""Codex's own /compact and /review as exchanges of a chat, and the chat's status card.

The stand-in for Codex answers thread/compact/start and review/start as `codex app-server` does. The same stand-in is
the live process (warm_start on) and the process of one exchange (warm_start off).
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import test_live_exchange as live
from app_folders import isolated_app_folders
from chat_stores import own_runners
from test_server import server
from approvals import COMPACT_ANSWER, AppServerSession  # noqa: E402 - test_server puts the worker folder on the path

COMPACT, REVIEW = "thread/compact/start", "review/start"
STARTS = {"turn/start", COMPACT, REVIEW}
REVIEW_TEXT = "The porch light automation has no condition."
AUTH_HEADER = "Authorization"
ENVIRONMENT_NAME = "SUPERVISOR_TOKEN"


def token_usage(last, total=150000, window=272000, **params) -> dict:
    """The params of thread/tokenUsage/updated, without the thread and the turn unless params names them."""
    return {"tokenUsage": {"last": {"totalTokens": last}, "total": {"totalTokens": total},
                           "modelContextWindow": window}, **params}


class CommandCodex(live.LiveCodex):
    """The live stand-in, plus the two commands and the token numbers. The test's attributes say how it behaves."""

    def __init__(self, case: ChatCommandTests) -> None:
        super().__init__()
        self.case = case
        self.sent = case.sent

    def emit(self, **message) -> None:
        """Send the test's token numbers just before the end of a turn, as Codex does."""
        if message.get("method") == "turn/completed" and self.case.usage:
            params = message["params"]
            super().emit(method="thread/tokenUsage/updated", params={
                "threadId": params["threadId"], "turnId": params["turn"]["id"], **self.case.usage})
        super().emit(**message)

    def write(self, line: str) -> int:
        message = json.loads(line)
        if message.get("method") not in (COMPACT, REVIEW):
            return super().write(line)
        self.sent.append(message)
        if self.case.refuse:
            self.emit(id=message["id"], error={"message": self.case.refuse})
        else:
            self.run_command(message, message["params"]["threadId"])
        return len(line)

    def run_command(self, message: dict, thread_id: str) -> None:
        """Answer the request and run its turn; only a review names the turn in the answer."""
        self.turns += 1
        turn = {"id": f"live-turn-{self.turns}"}
        compact = message["method"] == COMPACT
        self.emit(id=message["id"], result={} if compact else {"turn": turn})
        self.emit(method="turn/started", params={"threadId": thread_id, "turn": turn})
        if self.case.hold:
            self.open_turns[turn["id"]] = thread_id
            return
        items = [] if self.case.silent else [
            {"id": "own", "type": "contextCompaction"} if compact else
            {"id": "own", "type": "exitedReviewMode", "review": REVIEW_TEXT}]
        items.append({"id": "copy", "type": "agentMessage", "text": "A second copy."})
        for item in items:
            for method in ("item/started", "item/completed"):
                self.emit(method=method, params={"threadId": thread_id, "turnId": turn["id"], "item": item})
        self.emit(method="turn/completed", params={"threadId": thread_id, "turn": {**turn, "status": "completed"}})

    def close(self) -> None:
        """End the error output, which the process of one exchange does when its input closes."""
        self.stderr.lines.put("")


class ChatCommandTests(unittest.TestCase):
    """Send messages through the worker's API and let them run on the stand-in."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.join)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.sent: list[dict] = []
        self.hold = self.silent = False
        self.refuse = ""
        self.usage: dict | None = None
        self.threads: list[threading.Thread] = []
        value = "x" * 40
        self.headers = {AUTH_HEADER: f"Bearer {value}"}
        self.options = {**server.state.default_options, "local_docs": False, "task_timeout_seconds": 30,
                        "config_check": False, "auto_save_lovelace": False}
        enter = self.stack.enter_context
        enter(isolated_app_folders(server, self.root / "app"))
        enter(patch.dict(server.state.tasks, clear=True))
        enter(own_runners(server))
        for name, empty in (("running_processes", {}), ("approval_sessions", {}), ("task_activity", {}),
                            ("admin_cache", {}), ("message_queue", [])):
            enter(patch.object(server.state, name, empty))
        for name, path in (("task_state_file", "index.json"), ("message_queue_file", "queue.json"),
                           ("attachments_root", "uploads"), ("codex_home", "codex")):
            enter(patch.object(server.paths, name, self.root / path))
        enter(patch.object(server, "task_root", return_value=self.root / "tasks"))
        enter(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        enter(patch.object(server, "api_token", return_value=value))
        enter(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        enter(patch.object(server, "fire_ha_event", return_value=(True, "")))
        for name in ("notify", "notify_permission_async", "refresh_usage_status_async"):
            enter(patch.object(server, name))
        self.sessions = self.root / "codex" / "sessions"
        self.sessions.mkdir(parents=True)
        (self.root / "codex" / "auth.json").write_text("{}", encoding="utf-8")  # Signed in: invented content.
        self.host = server.make_live_codex(**live.LIMITS)
        self.addCleanup(self.host.close)
        enter(patch.object(server.state, "live_codex", self.host))
        enter(patch.object(server, "spawn_live_process", side_effect=lambda args, env: CommandCodex(self)))
        enter(patch.object(server.subprocess, "Popen", side_effect=lambda *args, **kwargs: CommandCodex(self)))
        start = server.start_background_task

        def start_and_keep(*args, **kwargs):
            """Start the exchange's thread and keep it, so that a test can wait for its end."""
            self.threads.append(start(*args, **kwargs))
            return self.threads[-1]

        enter(patch.object(server, "start_background_task", side_effect=start_and_keep))
        self.client = server.app.test_client()

    def chat(self) -> str:
        """Save a chat with one finished conversation and return its id."""
        task_id, session_id = f"chat-{len(server.state.tasks) + 1}", str(uuid.uuid4())
        (self.sessions / f"rollout-{session_id}.jsonl").write_text("{}\n", encoding="utf-8")
        server.state.tasks[task_id] = {"task_id": task_id, "title": "Invented chat", "prompt": "Check the porch light",
                                 "status": "completed", "session_id": session_id, "turns": [],
                                 "created_at": server.utc_now()}
        return task_id

    def post(self, path: str, body: dict):
        return self.client.post(path, json=body, headers=self.headers)

    def join(self) -> None:
        """Wait for every exchange, also for those that the end of another one starts."""
        while self.threads:
            thread = self.threads.pop(0)
            thread.join(20)
            self.assertFalse(thread.is_alive(), "the exchange did not end")

    def send(self, task_id: str, message: str, **fields) -> dict:
        """Send a message, wait for its exchange and return its turn."""
        response = self.post(f"/tasks/{task_id}/continue", {"message": message, **fields})
        self.assertEqual(response.status_code, 200, response.json)
        self.join()
        return server.state.tasks[task_id]["turns"][-1]

    def started(self, since: int = 0) -> list[tuple[str, dict]]:
        """The requests that start a turn, with their fields."""
        return [(item["method"], item["params"]) for item in self.sent[since:] if item.get("method") in STARTS]

    def test_a_command_runs_in_place_of_a_message(self):
        """One request of Codex's own, no turn/start; the answer is the command's own item."""
        cases = (
            ("compact", "/compact", COMPACT, {}, COMPACT_ANSWER),
            ("review", "/review", REVIEW, {"target": {"type": "uncommittedChanges"}}, REVIEW_TEXT),
            ("review", "/review only the porch", REVIEW,
             {"target": {"type": "custom", "instructions": "only the porch"}}, REVIEW_TEXT),
        )
        for warm in (True, False):
            self.options["warm_start"] = warm
            for command, message, method, fields, answer in cases:
                with self.subTest(warm_start=warm, message=message):
                    task_id, since = self.chat(), len(self.sent)
                    turn = self.send(task_id, message, command=command)
                    self.assertEqual((turn["status"], turn["summary"]), ("completed", answer), turn.get("error"))
                    self.assertEqual((turn["message"], turn["command"]), (message, command))
                    session_id = server.state.tasks[task_id]["session_id"]
                    self.assertEqual(self.started(since), [(method, {**fields, "threadId": session_id})])
                    self.assertNotIn("told_rules", server.state.tasks[task_id], "Codex read no message in this turn")
                    steps = self.client.get(f"/tasks/{task_id}/activity", headers=self.headers).json["steps"]
                    self.assertIn((server.COMMAND_STEPS[command], "done"),
                                  [(step["text"], step["status"]) for step in steps])

    def test_a_plain_message_that_looks_like_a_command_is_text(self):
        self.send(self.chat(), "/compact")
        [(method, params)] = self.started()
        self.assertEqual(method, "turn/start")
        self.assertIn("/compact", params["input"][0]["text"])

    def test_a_command_without_its_item_fails(self):
        """The message that Codex sends besides the item is not the answer."""
        self.silent = True
        for command in server.COMMAND_STEPS:
            with self.subTest(command=command):
                self.assertEqual(self.send(self.chat(), f"/{command}", command=command)["status"], "failed")

    def test_a_refused_command_fails_with_the_reason_and_the_chat_goes_on(self):
        self.refuse = "invented reason: the thread is busy"
        for warm in (True, False):
            self.options["warm_start"] = warm
            with self.subTest(warm_start=warm):
                task_id = self.chat()
                turn = self.send(task_id, "/compact", command="compact")
                self.assertEqual(turn["status"], "failed")
                self.assertIn(self.refuse, turn["error"])
                self.assertEqual(self.send(task_id, "Check it again")["status"], "completed")

    def test_stop_during_a_compact_interrupts_its_turn(self):
        self.hold = True
        for warm in (True, False):
            self.options["warm_start"] = warm
            with self.subTest(warm_start=warm):
                task_id, since = self.chat(), len(self.sent)
                self.post(f"/tasks/{task_id}/continue", {"message": "/compact", "command": "compact"})
                deadline = time.monotonic() + 10
                while not getattr(server.state.approval_sessions.get(task_id), "turn_id", ""):
                    self.assertLess(time.monotonic(), deadline, "the turn did not start")
                    time.sleep(0.02)
                self.assertEqual(self.post(f"/tasks/{task_id}/cancel", {}).status_code, 200)
                self.join()
                self.assertEqual([item["params"] for item in self.sent[since:] if item.get("method") == "turn/interrupt"],
                                 [{"threadId": server.state.tasks[task_id]["session_id"], "turnId": "live-turn-1"}])
                self.assertEqual(server.state.tasks[task_id]["status"], "cancelled")

    def test_a_request_that_names_no_usable_command_is_refused(self):
        task_id = self.chat()
        for path, body in (
            (f"/tasks/{task_id}/continue", {"message": "/other", "command": "other"}),
            (f"/tasks/{task_id}/continue", {"message": "/compact", "command": ["compact"]}),
            (f"/tasks/{task_id}/continue", {"message": "/compact", "command": "compact", "attachments": [{}]}),
            ("/tasks", {"prompt": "/compact", "command": "compact"}),
            ("/tasks", {"prompt": "/other", "command": "other"}),
        ):
            with self.subTest(path=path, body=body):
                self.assertEqual(self.post(path, body).status_code, 400)
        self.assertEqual(list(server.state.tasks), [task_id])
        self.assertEqual(self.sent, [])

    def test_a_review_loads_the_chat_with_the_settings_of_now(self):
        """review/start has no fields for them, and a loaded chat would keep the settings it was loaded with."""
        for warm in (True, False):
            self.options["warm_start"] = warm
            with self.subTest(warm_start=warm):
                task_id = self.chat()
                self.send(task_id, "Check the porch light", permission_mode="default")
                since = len(self.sent)
                turn = self.send(task_id, "/review", command="review", permission_mode="auto-review")
                self.assertEqual(turn["status"], "completed", turn.get("error"))
                wanted = [item for item in self.sent[since:] if item.get("method") in {"thread/resume", REVIEW}]
                self.assertEqual([item["method"] for item in wanted], ["thread/resume", REVIEW])
                settings = server.protected_policy.MODES["auto-review"]
                self.assertEqual({key: wanted[0]["params"][key] for key in ("sandbox", "approvalPolicy", "approvalsReviewer")},
                                 {"sandbox": settings["sandbox"], "approvalPolicy": settings["approval_policy"],
                                  "approvalsReviewer": settings["approvals_reviewer"]})

    def test_a_read_only_chat_refuses_a_review(self):
        """Read only by the chat's own mode or by the app's option; a compact changes nothing, so it runs."""
        for mode, sandbox in (("read-only", "workspace-write"), ("default", "read-only")):
            self.options["codex_sandbox"] = sandbox
            with self.subTest(mode=mode, sandbox=sandbox):
                task_id = self.chat()
                refused = self.post(f"/tasks/{task_id}/continue",
                                    {"message": "/review", "command": "review", "permission_mode": mode})
                self.assertEqual((refused.status_code, refused.json["error"]), (400, server.REVIEW_READ_ONLY))
                self.assertEqual(self.started(), [])
        self.assertEqual(self.send(task_id, "/compact", command="compact")["status"], "completed")

    def test_a_waiting_message_keeps_its_command(self):
        """The mode is checked again at the start; a message edited into plain text is a plain message."""
        cases = (  # command, edited text, the sandbox option at the start, the requests, the status
            ("compact", "", "workspace-write", [COMPACT], "completed"),
            ("review", "", "read-only", [], "failed"),
            ("compact", "Check the porch light", "workspace-write", ["turn/start"], "completed"),
        )
        for command, edited, sandbox, methods, status in cases:
            with self.subTest(command=command, edited=edited):
                self.options["codex_sandbox"] = "workspace-write"
                task_id, since = self.chat(), len(self.sent)
                server.state.active_task_runners.add("another-chat")
                waiting = self.post(f"/tasks/{task_id}/continue",
                                    {"message": f"/{command}", "command": command, "queue": True})
                self.assertEqual(waiting.status_code, 202, waiting.json)
                if edited:
                    self.assertEqual(self.post(f"/queue/{waiting.json['queue_id']}", {"message": edited}).status_code, 200)
                self.options["codex_sandbox"] = sandbox
                server.start_next_queued(release="another-chat")
                self.join()
                self.assertEqual([method for method, _ in self.started(since)], methods)
                self.assertEqual(server.state.tasks[task_id]["status"], status)

    # The status card -------------------------------------------------------------------------------------------

    def card(self, task_id: str) -> dict[str, str]:
        """Return the card's rows by label."""
        response = self.client.get(f"/tasks/{task_id}/status-card", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        return {row["label"]: row["value"] for row in response.json["rows"]}

    def test_the_card_says_how_full_the_chat_is(self):
        self.options["warm_start"] = False  # Every line of the stand-in then reaches the exchange itself.
        empty = "No answer yet"
        for name, usage, value in (
            ("numbers", token_usage(104000), "38% full (104,000 of 272,000 tokens)"),
            ("no window", token_usage(104000, window=None), "104,000 tokens"),
            ("another thread", token_usage(104000, threadId="another-thread"), empty),
            ("another turn", token_usage(104000, turnId="another-turn"), empty),
            ("not a whole number", token_usage(104000.5), empty),
            ("no numbers", {"tokenUsage": None}, empty),
        ):
            with self.subTest(name):
                self.usage = usage
                task_id = self.chat()
                self.assertEqual(self.card(task_id)["This chat"], empty, "a chat from an older version")
                self.assertEqual(self.send(task_id, "Check the porch light")["status"], "completed")
                self.assertEqual(self.card(task_id)["This chat"], value)
                saved = json.loads((server.get_task_dir(task_id) / "task.json").read_text(encoding="utf-8"))
                self.assertEqual("token_usage" in saved, value != empty)
                for path in ("/tasks", f"/tasks/{task_id}", "/status"):
                    self.assertNotIn("token_usage", self.client.get(path, headers=self.headers).get_data(as_text=True))

    def test_the_card_shows_what_the_chat_runs_on_and_asks_codex_nothing(self):
        task_id = self.chat()
        server.state.tasks[task_id].update(permission_mode="auto-review", chat_settings={
            "model": "gpt-6.2-sol", "reasoning_effort": "xhigh", "fast": True})
        self.assertNotIn("Instructions", self.card(task_id))
        server.paths.agents_path.write_text("House rules.\n", encoding="utf-8")
        stale = {"models": None, "default": None, "read_at": None, "tried_at": None, "reading": False}
        with patch.dict(server.state.model_list_state, stale), patch.object(server, "refresh_models") as read:
            rows = self.card(task_id)
        read.assert_not_called()
        self.assertEqual(self.sent, [])
        self.assertEqual({label: rows[label] for label in ("Model", "Thinking time", "Fast", "Permissions")},
                         {"Model": "GPT-6.2 Sol", "Thinking time": "Extra High", "Fast": "On",
                          "Permissions": "Approve for me"})
        self.assertEqual((rows["Working folder"], rows["Instructions"]),
                         (server.codex_workdir(), str(server.paths.agents_path)))

    def test_the_card_shows_the_plan_or_why_it_cannot(self):
        task_id = self.chat()
        with patch.dict(server.state.usage_state, {**server.usage_unavailable("signed_out")}):
            self.assertIn(server.USAGE_FAILURE_MESSAGES["signed_out"], self.card(task_id)["Your plan"])
        with patch.dict(server.state.usage_state, {"status": "ok", "five_hour_percent": "62", "five_hour_reset": "17:22"}):
            plan = self.card(task_id)["Your plan"]
        self.assertIn("62%", plan)
        self.assertIn("17:22", plan)

    def test_the_plan_names_the_day_and_zone_of_a_reset_and_marks_saved_figures(self):
        """Without a usable instant the short time stays; figures kept while a task runs are marked as saved."""
        task_id = self.chat()
        for name, usage, shown, saved in (
            ("an instant with an offset",
             {"status": "ok", "five_hour_percent": "62", "five_hour_reset": "00:30",
              "five_hour_reset_at": "2026-11-16T00:30:00+02:00"},
             ("5h 62% left", "00:30", "16 Nov 2026", "UTC+02:00"), False),
            ("nothing left, in UTC",
             {"status": "ok", "five_hour_percent": "0", "five_hour_reset": "22:30",
              "five_hour_reset_at": "2026-11-15T22:30:00+00:00"},
             ("5h 0% left", "22:30", "15 Nov 2026", "UTC"), False),
            ("weekly only, saved",
             {"status": "deferred", "error": server.USAGE_DEFERRED, "weekly_percent": "41",
              "weekly_reset": "00:30 on 16 Nov", "weekly_reset_at": "2026-11-16T00:30:00+02:00"},
             ("7d 41% left", "00:30", "16 Nov 2026", "UTC+02:00"), True),
            ("no instant, saved",
             {"status": "deferred", "error": server.USAGE_DEFERRED, "five_hour_percent": "62", "five_hour_reset": "17:22"},
             ("5h 62% left, resets 17:22",), True),
            ("an instant that cannot be read",
             {"status": "ok", "five_hour_percent": "62", "five_hour_reset": "17:22", "five_hour_reset_at": "soon"},
             ("5h 62% left, resets 17:22",), False),
        ):
            with self.subTest(name), patch.dict(server.state.usage_state, usage):
                plan = self.card(task_id)["Your plan"]
                for part in shown:
                    self.assertIn(part, plan)
                self.assertEqual("last known" in plan.lower(), saved, plan)

    def test_the_card_hides_a_secret(self):
        value = "y" * 40
        with patch.dict(os.environ, {ENVIRONMENT_NAME: value}), \
                patch.object(server, "codex_workdir", return_value=f"/work/{value}"):
            self.assertNotIn(value, self.card(self.chat())["Working folder"])

    def test_the_card_of_an_unknown_chat_is_not_found(self):
        self.assertEqual(self.client.get("/tasks/no-such-chat/status-card", headers=self.headers).status_code, 404)


class ClosedCompactTests(unittest.TestCase):
    """A Stop before the turn id: a compact learns it from turn/started, not from the reply."""

    def closed(self) -> tuple[AppServerSession, io.StringIO, str]:
        """Return a compact on a shared connection that was stopped at once, its input and its request id."""
        writer = io.StringIO()
        session = AppServerSession(
            writer, lock=threading.RLock(), thread_params={"threadId": "thread"}, turn_params={}, command="compact",
            on_event=lambda event: None, on_approvals=lambda records: None, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text, owns_connection=False)
        session.start()
        session.close()
        return session, writer, json.loads(writer.getvalue())["id"]

    def test_the_interrupt_waits_for_the_id(self):
        session, writer, request_id = self.closed()
        session.receive({"id": request_id, "result": {}})
        self.assertTrue(session.turn_running)
        session.receive({"method": "turn/started", "params": {"threadId": "thread", "turn": {"id": "turn"}}})
        interrupt = json.loads(writer.getvalue().splitlines()[-1])
        self.assertEqual((interrupt["method"], interrupt["params"]),
                         ("turn/interrupt", {"threadId": "thread", "turnId": "turn"}))
        session.receive({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn"}}})
        self.assertFalse(session.turn_running)

    def test_a_refusal_after_the_stop_leaves_no_turn_running(self):
        session, writer, request_id = self.closed()
        session.receive({"id": request_id, "error": {"message": "thread not loaded"}})
        self.assertFalse(session.turn_running)
        self.assertEqual(len(writer.getvalue().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
