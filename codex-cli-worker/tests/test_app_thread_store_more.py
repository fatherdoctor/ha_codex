"""A whole page exchange stored by run_task, and the turns that send a Home Assistant notification.

Cut from test_app_thread_store.py, which keeps the protocol requests, the fixed rules, exchange_info and the
status tool bridge; this file takes ASK and FAIL from there, builds the stand-in app server it uses itself, and
imports no test class back, so that no test runs twice. The app-server messages are written by hand from the
Codex 0.166.0 protocol types, as the top of that file says; they are not recordings of a real app server.
"""
import json
import queue
import threading
import unittest
from unittest.mock import patch

from test_app_thread_store import ASK, FAIL
import test_approvals as approvals
import test_approvals_approval_api as approval_api
import test_attachments as attachments
from test_server import server


class StatusRunTests(unittest.TestCase):
    """A whole exchange through run_task with a stand-in app server (messages written by hand, see the top)."""

    # The same isolated worker as the approval run tests: temporary storage, no Home Assistant, no notifications.
    setUp = approval_api.ApprovalRunTests.setUp

    def process(self, items, final_text):
        """A stand-in app server that answers the handshake, then sends the items and the final answer of the turn."""
        output = queue.Queue()
        thread_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        self.sent = []

        def emit(message):
            """Queue one protocol line for the worker's reader thread."""
            output.put(json.dumps(message) + "\n")

        class Output:
            """The app server's stdout."""

            def readline(self):
                """Wait for the next line, or EOF."""
                return output.get(timeout=5)

        sent = self.sent

        class Input(approvals.Transport):
            """The app server's stdin: answers each request of the worker in turn."""

            def write(self, value):
                """Reply to initialize, thread/start and turn/start; after turn/start, play the turn."""
                result = super().write(value)
                message = json.loads(value)
                sent.append(message)
                method = message.get("method")
                if method == "initialize":
                    emit({"id": message["id"], "result": {}})
                elif method in {"thread/start", "thread/resume"}:
                    emit({"id": message["id"], "result": {"thread": {"id": thread_id},
                          "approvalPolicy": "on-request", "approvalsReviewer": "user"}})
                elif method == "turn/start":
                    emit({"id": message["id"], "result": {"turn": {"id": "native-turn"}}})
                    for item in items:
                        emit({"method": "item/completed", "params": {"threadId": thread_id, "turnId": "native-turn",
                              "item": item}})
                    emit({"method": "item/completed", "params": {"threadId": thread_id, "turnId": "native-turn",
                          "item": {"id": "final", "type": "agentMessage", "phase": "final_answer", "text": final_text}}})
                    emit({"method": "turn/completed", "params": {"threadId": thread_id,
                          "turn": {"id": "native-turn", "status": "completed"}}})
                return result

            def close(self):
                """End the reader at EOF."""
                output.put("")

        class Process:
            """The app server process: it exits when the worker closes its stdin."""

            stdin, stdout, stderr = Input(), Output(), approvals.io.StringIO()
            returncode = None

            def poll(self):
                """Running until the worker waits for it."""
                return self.returncode

            def wait(self, timeout=None):
                """A clean exit."""
                self.returncode = 0
                return 0

        return Process()

    def run_exchange(self, items, final_text, *, message="Tidy up my automations"):
        """Run one page exchange and return the stored task."""
        proc = self.process(items, final_text)
        self.stack.enter_context(patch.object(server.subprocess, "Popen", return_value=proc))
        server.run_task("task", message)
        return server.state.tasks["task"]

    def mcp_item(self, call):
        """The same call as the app server sends it (camel-case type)."""
        return {**call, "type": "mcpToolCall"}

    def test_completed_the_answer_is_stored_as_plain_text_and_the_turn_had_no_schema(self):
        """No tool call: the plain answer is the summary, and turn/start carried no output schema."""
        task = self.run_exchange([], "I renamed the automation to Porch light at sunset.")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["summary"], "I renamed the automation to Porch light at sunset.")
        self.assertEqual((task["question"], task["choices"], task["details"], task["error"]), ("", [], "", ""))
        turn_start = next(message for message in self.sent if message.get("method") == "turn/start")
        self.assertNotIn("outputSchema", turn_start["params"])

    def test_a_plain_message_with_no_tool_call_still_has_its_details_ready_and_its_own_words_as_input(self):
        """A plain question answered with no tool call: the worker set this message's details once, before the turn,
        so a call would get them, and the turn input is the user's words only."""
        recorded = []
        keep = server.ha_data.set_exchange_info
        self.stack.enter_context(patch.object(server.ha_data, "set_exchange_info",
                                              side_effect=lambda *a: (recorded.append(a), keep(*a))))
        task = self.run_exchange([], "4", message="How many lights are on in the kitchen?")
        self.assertEqual((task["status"], task["summary"], task["error"]), ("completed", "4", ""))
        self.assertEqual([item[0] for item in recorded], ["task"])
        self.assertIn("backups", recorded[0][1])
        turn_start = next(message for message in self.sent if message.get("method") == "turn/start")
        self.assertEqual(turn_start["params"]["input"][0],
                         {"type": "text", "text": "How many lights are on in the kitchen?"})

    def test_needs_input_comes_from_ask_owner_with_its_choices(self):
        """ask_owner sets the question and the choices; the answer text stays the summary."""
        text = "Two automations turn on the porch light. Remove the duplicate automation? Go ahead, or Keep both."
        task = self.run_exchange([self.mcp_item(ASK)], text)
        self.assertEqual(task["status"], "waiting_for_input")
        self.assertEqual(task["summary"], text)
        self.assertEqual(task["question"], "Remove the duplicate automation?")
        self.assertEqual(task["choices"], ["Go ahead", "Keep both"])

    def test_failed_comes_from_report_failure_with_its_reason_as_the_error(self):
        """report_failure fails the task, and its reason is the task's error."""
        text = "I could not do this: the entity light.porch does not exist."
        task = self.run_exchange([self.mcp_item(FAIL)], text)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["summary"], text)
        self.assertEqual(task["error"], "The entity light.porch does not exist.")

    def test_an_old_json_answer_still_gives_its_status_and_choices(self):
        """A thread from 0.3.2 or earlier can still answer with the JSON object."""
        old = {"status": "needs_input", "summary": "Two automations match.", "question": "Remove one?",
               "details": "", "choices": ["Yes", "No"]}
        task = self.run_exchange([], json.dumps(old))
        self.assertEqual((task["status"], task["summary"], task["question"], task["choices"]),
                         ("waiting_for_input", "Two automations match.", "Remove one?", ["Yes", "No"]))

    def test_a_failed_turn_wins_over_a_question_in_an_old_json_answer(self):
        """A turn that ends as failed fails the task, also when an old JSON answer asks a question."""
        old_question = {"status": "needs_input", "summary": "Edited.", "question": "Remove one?",
                        "details": "", "choices": ["Yes"]}
        proc = attachments.StubAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", old_question,
                                         turn_error="Model connection lost")
        self.stack.enter_context(patch.object(server.subprocess, "Popen", return_value=proc))
        server.run_task("task", "Tidy up my automations")
        task = server.state.tasks["task"]
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["question"], "")
        self.assertIn("Model connection lost", task["details"])


class OwnerNoticeTests(unittest.TestCase):
    """A turn sends a Home Assistant notification only when it needs the owner.

    A plain answer to the owner's own question sends nothing: the owner reads it in the chat. A failure sends
    nothing either; it shows in the chat. A question and a permission request still send one.
    """

    # The same stand-in exchange as StatusRunTests, without running its tests a second time.
    setUp = StatusRunTests.setUp
    process = StatusRunTests.process
    run_exchange = StatusRunTests.run_exchange
    mcp_item = StatusRunTests.mcp_item

    def titles(self):
        """The titles of the notifications sent so far (server.notify is a stand-in from the setUp)."""
        return [call.args[0] for call in server.notify.call_args_list]

    def test_a_plain_answer_sends_no_notification(self):
        """No tool call: the turn is completed and nobody is notified."""
        task = self.run_exchange([], "The porch light turns on 10 minutes after sunset.")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(self.titles(), [])

    def test_a_question_sends_one_notification(self):
        """ask_owner: one notification with the question."""
        task = self.run_exchange([self.mcp_item(ASK)], "Remove the duplicate automation? Go ahead, or Keep both.")
        self.assertEqual(task["status"], "waiting_for_input")
        self.assertEqual(self.titles(), ["Codex needs input"])
        self.assertIn("Remove the duplicate automation?", server.notify.call_args.args[1])

    def test_a_failure_sends_no_notification(self):
        """report_failure: the failure shows in the chat, and nobody is notified."""
        task = self.run_exchange([self.mcp_item(FAIL)], "I could not do this: the entity light.porch does not exist.")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(self.titles(), [])

    def test_a_permission_request_sends_one_notification(self):
        """An approval prompt is notified on its own path, which a completed turn does not change."""
        withdrawn = threading.Event()
        server.notify_permission("task", {"kind": "command", "reason": "List the configuration folder"}, withdrawn)
        self.assertEqual(self.titles(), ["Codex needs permission"])

    def test_a_canceled_task_sends_no_notification(self):
        """The owner cancels a chat task on purpose: the result event goes out, a notification does not."""
        events = []
        server.fire_ha_event.side_effect = lambda name, data: events.append((name, data)) or (True, "")
        accepted, _process, error = server.request_task_cancellation("task")
        self.assertTrue(accepted, error)
        self.assertTrue(server.publish_cancelled_task_outcome("task"))
        self.assertEqual([(name, data["status"]) for name, data in events], [("codex_cli_task_result", "cancelled")])
        self.assertEqual(self.titles(), [])


if __name__ == "__main__":
    unittest.main()
