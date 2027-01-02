"""A scheduled run's permission or input notice goes away once the owner handles the run.

A scheduled run that stopped early (a step was refused because it needed a yes) or that ended with a question saves
its chat as completed. The wait never ends, so the machinery that dismisses a waiting chat's notice never runs for
it. The notice goes away when the owner handles the run: by replying in the chat (the **Do it now** button replies
the same way) or by deleting the chat. A run that owes no notice leaves nothing to dismiss.

Each test runs a whole scheduled run through message_run.run_task, so the chat's ``wait_notice_owed`` mark is the
one message_run sets, and then handles the chat through the real routes, so the dismissal is the one the routes do.
"""

import functools
import json
import secrets
import unittest
from unittest.mock import patch

from app_server_fixture import StubAppServer
import test_backups
from test_server import server
import ha_client
import worker_constants

# RunTests' saved Codex session; a reply to the chat resumes it.
SESSION_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"


class ScheduledRunNoticeTests(unittest.TestCase):
    """Whole scheduled runs the owner then handles, with the notice tracked end to end."""

    def setUp(self):
        test_backups.RunTests.setUp(self)
        # An old queued message for this chat would make a later reply fail instead of handling the run.
        server.state.message_queue.clear()
        self.notice_id = f"codex_cli_wait_{self.task_id}"
        # The value is made at run time, never written out, so no key-like text reaches the repository.
        self.auth_value = secrets.token_hex(16)
        self.stack.enter_context(patch.object(server, "api_token", return_value=self.auth_value))
        self.stack.enter_context(patch.object(server, "remove_session_files"))
        # The reply only needs to open its turn; the runner it would start stays stopped.
        self.stack.enter_context(patch.object(server, "start_background_task"))
        # Dismissals run on their own thread in the worker; here they run at once, so the order is certain.
        self.stack.enter_context(patch.object(server, "dismiss_wait_notice_async", side_effect=server.dismiss_wait_notice))
        self.calls = []
        self.stack.enter_context(patch.object(
            ha_client, "call_ha_service",
            side_effect=lambda service, data: self.calls.append((service, data)) or (True, "ok")))
        self.client = server.app.test_client()
        self.headers = {"Authorization": f"Bearer {self.auth_value}"}
        # A saved Codex session, so a reply to the chat can resume it.
        session_dir = server.paths.codex_home / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / f"rollout-2026-09-20T01-00-00-{SESSION_ID}.jsonl").write_text("{}\n")

    def dismissed(self):
        """The notification ids dismissed so far."""
        return [data["notification_id"] for service, data in self.calls if service == "persistent_notification.dismiss"]

    def run_scheduled(self, final, needs_yes=False):
        """Run the chat as a scheduled run to its end; return the task run_task left.

        ``needs_yes`` stands for the refused step a real unattended run records on its turn: message_run reads it back
        to decide the notice is owed, exactly as it reads a step a schedule refused.
        """
        turn_id = secrets.token_hex(16)
        turn = {"turn_id": turn_id, "message": "Check the doors", "status": "queued",
                "task_source": "schedule", "background_mode": "default"}
        if needs_yes:
            turn["needs_yes"] = [{"approval_id": "a1", "what": "Lock the back door",
                                  "where": "lock.back_door", "effect": "The door locks."}]
        with server.state.lock:
            server.state.task_activity.clear()
            server.state.active_task_runners.discard(self.task_id)
            server.state.running_processes.pop(self.task_id, None)
            server.state.tasks[self.task_id] = {
                "task_id": self.task_id, "status": "queued", "current_turn_id": turn_id,
                "session_id": SESSION_ID, "prompt": "Check the doors", "turns": [turn],
            }
        process = StubAppServer(SESSION_ID, final)
        with patch.object(server.subprocess, "Popen", return_value=process), \
             patch.object(server, "wait_for_exchange", functools.partial(server.wait_for_exchange, poll=0.05)):
            server.run_task(self.task_id, "Check the doors")
        server.state.active_task_runners.discard(self.task_id)  # The runner thread does this after run_task.
        server.state.running_processes.pop(self.task_id, None)  # A fake process must not hold the chat back from delete.
        with server.state.lock:
            return dict(server.state.tasks[self.task_id])

    def test_the_notice_goes_away_once_the_run_is_handled(self):
        """A scheduled run's notice is dismissed by a reply (the Do it now button replies the same way) or by
        deleting the chat; a run that owes no notice leaves nothing to dismiss."""
        question = {"status": "needs_input", "summary": "Which one?", "question": "Rename which?", "details": ""}
        done = {"status": "completed", "summary": "Done.", "question": "", "details": ""}
        stopped = {"status": "completed", "summary": "Stopped early.", "question": "", "details": ""}
        # (what the run did, the final it returns, whether a step was refused, owes a notice)
        runs = (
            ("stopped early on a step that needed a yes", stopped, True, True),
            ("ended with a question", question, False, True),
            ("finished its answer", done, False, False),
        )
        for label, final, needs_yes, owed in runs:
            for handling in ("a reply", "deleting the chat"):
                with self.subTest(case=f"a run that {label}, handled by {handling}"):
                    self.calls.clear()
                    server.state.active_task_runners.clear()
                    task = self.run_scheduled(final, needs_yes)
                    self.assertEqual(task["status"], "completed")
                    # message_run marked the chat only because the run owes the notice.
                    self.assertEqual(bool(task.get("wait_notice_owed")), owed)
                    if handling == "a reply":
                        # The Do it now button and the answer buttons always send queue: true.
                        response = self.client.post(f"/tasks/{self.task_id}/continue",
                                                    json={"message": "Do this step now", "queue": True},
                                                    headers=self.headers)
                    else:
                        response = self.client.delete(f"/tasks/{self.task_id}", headers=self.headers)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    self.assertEqual(self.dismissed(), [self.notice_id] if owed else [])

    def test_a_queued_reply_also_dismisses_the_notice(self):
        """The Do it now button always sends queue: true; when another chat works the reply waits in the queue, and
        the notice still goes away with the reply instead of staying until the owner replies again or deletes."""
        final = {"status": "needs_input", "summary": "Which one?", "question": "Rename which?", "details": ""}
        self.calls.clear()
        task = self.run_scheduled(final)
        self.assertEqual(bool(task.get("wait_notice_owed")), True)
        # The worker allows one chat at a time; another chat working fills it, so the reply waits in the queue.
        self.options["simultaneous_chats"] = 1
        server.state.active_task_runners.add("another-chat")
        response = self.client.post(f"/tasks/{self.task_id}/continue",
                                    json={"message": "Do this step now", "queue": True}, headers=self.headers)
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertEqual(self.dismissed(), [self.notice_id])
        saved = json.loads((server.get_task_dir(self.task_id) / "task.json").read_text(encoding="utf-8"))
        self.assertFalse(saved.get("wait_notice_owed"))

    def test_a_refused_queued_reply_keeps_the_notice_and_a_direct_reply_clears_the_disk_mark(self):
        """A reply that the queue refuses leaves the notice active; an accepted direct reply clears it on disk too."""
        final = {"status": "needs_input", "summary": "Which one?", "question": "Rename which?", "details": ""}
        self.calls.clear()
        task = self.run_scheduled(final)
        self.assertTrue(task.get("wait_notice_owed"))
        self.options["simultaneous_chats"] = 1
        server.state.active_task_runners.add("another-chat")
        server.state.message_queue.extend({"task_id": "other"} for _ in range(worker_constants.QUEUE_MAX_MESSAGES))
        refused = self.client.post(f"/tasks/{self.task_id}/continue",
                                   json={"message": "Do this step now", "queue": True}, headers=self.headers)
        self.assertEqual(refused.status_code, 409, refused.get_json())
        self.assertEqual(self.dismissed(), [])
        self.assertTrue(server.state.tasks[self.task_id].get("wait_notice_owed"))

        server.state.message_queue.clear()
        server.state.active_task_runners.clear()
        accepted = self.client.post(f"/tasks/{self.task_id}/continue",
                                    json={"message": "Do this step now", "queue": True}, headers=self.headers)
        self.assertEqual(accepted.status_code, 200, accepted.get_json())
        self.assertEqual(self.dismissed(), [self.notice_id])
        saved = json.loads((server.get_task_dir(self.task_id) / "task.json").read_text(encoding="utf-8"))
        self.assertFalse(saved.get("wait_notice_owed"))
        index = json.loads(server.paths.task_state_file.read_text(encoding="utf-8"))
        self.assertFalse(index[self.task_id].get("wait_notice_owed"))

    def test_a_scheduled_run_is_marked_only_when_its_notice_is_owed(self):
        """A scheduled run that ended with a question is marked and its notice goes when the chat is deleted; one
        that just finished is not marked and has nothing to dismiss."""
        question = {"status": "needs_input", "summary": "Which one?", "question": "Rename which?", "details": ""}
        done = {"status": "completed", "summary": "Done.", "question": "", "details": ""}
        for final, owed in ((question, True), (done, False)):
            with self.subTest(case=final["status"]):
                self.calls.clear()
                server.state.active_task_runners.clear()
                task = self.run_scheduled(final)
                self.assertEqual(task["status"], "completed")
                self.assertEqual(bool(task.get("wait_notice_owed")), owed)
                response = self.client.delete(f"/tasks/{self.task_id}", headers=self.headers)
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(self.dismissed(), [self.notice_id] if owed else [])


if __name__ == "__main__":
    unittest.main()