"""A Send whose reply was lost does not run twice: one submission_id keeps one new chat.

The page keeps the draft after a lost reply and sends the same submission_id again; create_task in routes_chats.py
answers that second request with the chat the first one started (or queued), and never opens a second one. A Send
that was refused, could not wait in the queue, failed to start, or is replayed with other text keeps no identity,
so its retry begins a chat of its own.
"""
from __future__ import annotations

import base64
import json
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app_folders import isolated_app_folders
from chat_stores import own_runners
from test_server import server  # First of the worker imports: it puts the worker's folder on sys.path.
from test_web_ui_repairs import run_js

import worker_constants


class NewChatResendTests(unittest.TestCase):
    """The new-chat Send carries one identity across retries, and the worker answers with the chat it started."""

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))
        self.stack.enter_context(patch.dict(server.state.default_options, {"simultaneous_chats": 1}))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name, value in (
            ("running_processes", {}),
            ("approval_sessions", {}),
            ("task_activity", {}),
            ("message_queue", []),
        ):
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        (self.root / "codex").mkdir(parents=True, exist_ok=True)
        (self.root / "codex" / "auth.json").write_text("{}", encoding="utf-8")
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "fire_ha_event", return_value=(True, "")))
        for name in ("notify", "notify_permission_async", "refresh_usage_status_async"):
            self.stack.enter_context(patch.object(server, name))
        options = {**server.state.default_options, "local_docs": False, "task_timeout_seconds": 30,
                   "config_check": False, "auto_save_lovelace": False}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(options)))
        self.started: list[str] = []
        self.stack.enter_context(patch.object(server, "start_background_task",
                                              side_effect=lambda task_id, prompt: self.started.append(task_id)))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}

    def send(self, body: dict) -> object:
        return self.client.post("/tasks", json=body, headers=self.headers)

    def reset_state(self) -> None:
        server.state.tasks.clear()
        server.state.message_queue.clear()
        server.state.active_task_runners.clear()
        self.started.clear()

    def test_a_lost_reply_does_not_run_the_send_twice(self) -> None:
        """One table of like cases: what the first Send did, what the second carries, and what the worker answers."""
        prompt = "Check the porch light"

        def started_then_repeated() -> None:
            # The first Send started a chat and its reply was lost: the retry gets that chat, and nothing else starts.
            first = self.send({"prompt": prompt, "submission_id": "send-a"})
            self.assertEqual(first.status_code, 200)
            first_id = first.get_json()["task_id"]
            second = self.send({"prompt": prompt, "submission_id": "send-a"})
            self.assertEqual((second.status_code, second.get_json()["task_id"]), (200, first_id))
            self.assertEqual(self.started, [first_id])
            self.assertEqual(len(server.state.tasks), 1)

        def queued_then_repeated() -> None:
            # The first Send waited in the queue: the retry answers with the same waiting chat, and the queue holds one.
            with patch.object(server, "full_locked", return_value=True):
                first = self.send({"prompt": prompt, "queue": True, "submission_id": "send-b"})
                self.assertEqual(first.status_code, 202)
                queued_id = first.get_json()["task_id"]
                second = self.send({"prompt": prompt, "queue": True, "submission_id": "send-b"})
            self.assertEqual((second.status_code, second.get_json()["task_id"],
                              second.get_json()["status"]),
                             (202, queued_id, worker_constants.IN_QUEUE_STATUS))
            self.assertEqual([item["task_id"] for item in server.state.message_queue], [queued_id])
            self.assertEqual(self.started, [])

        def refused_then_repeated() -> None:
            # The first Send was refused because every place was taken: no chat exists, so the retry starts one.
            with patch.object(server, "full_locked", return_value=True):
                first = self.send({"prompt": prompt, "submission_id": "send-c"})
            self.assertEqual(first.status_code, 409)
            second = self.send({"prompt": prompt, "submission_id": "send-c"})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(self.started, [second.get_json()["task_id"]])

        def failed_start_then_repeated() -> None:
            # The first Send failed to start its worker: the failed chat is not its answer, so the retry starts one.
            with patch.object(server, "start_background_task", side_effect=RuntimeError("thread unavailable")):
                first = self.send({"prompt": prompt, "submission_id": "send-d"})
            self.assertEqual(first.status_code, 500)
            second = self.send({"prompt": prompt, "submission_id": "send-d"})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(self.started, [second.get_json()["task_id"]])

        def failed_upload_then_repeated() -> None:
            # The first Send failed to save its files: nothing started, so the retry begins a chat of its own, not the
            # failed chat's id.
            with patch.object(server, "store_uploads", side_effect=OSError("disk full")):
                first = self.send({"prompt": prompt, "submission_id": "send-f"})
            self.assertEqual(first.status_code, 500)
            failed_id = first.get_json()["task_id"]
            second = self.send({"prompt": prompt, "submission_id": "send-f"})
            self.assertEqual(second.status_code, 200)
            self.assertNotEqual(second.get_json()["task_id"], failed_id)
            self.assertEqual(self.started, [second.get_json()["task_id"]])

        def a_replayed_identity_with_other_text_is_a_new_send() -> None:
            # The identity belongs to one Send: replayed with different text it is a new Send, not the old chat again.
            first = self.send({"prompt": prompt, "submission_id": "send-h"})
            self.assertEqual(first.status_code, 200)
            first_id = first.get_json()["task_id"]
            with patch.object(server, "full_locked", return_value=False):
                second = self.send({"prompt": "Tidy the garage instead", "submission_id": "send-h"})
            self.assertEqual(second.status_code, 200)
            self.assertNotEqual(second.get_json()["task_id"], first_id)
            self.assertEqual(self.started, [first_id, second.get_json()["task_id"]])

        def other_files_are_a_new_send() -> None:
            # The files are part of the Send: the same file again is the retry, another file is new work.
            def body(text: bytes) -> dict:
                data = base64.b64encode(text).decode("ascii")
                return {"prompt": "", "submission_id": "send-k",
                        "attachments": [{"name": "notes.txt", "kind": "file", "data": data}]}
            with patch.object(server, "full_locked", return_value=False):
                replies = [self.send(body(text)) for text in (b"first", b"first", b"second")]
            self.assertEqual([reply.status_code for reply in replies], [200, 200, 200])
            first_id, again_id, other_id = [reply.get_json()["task_id"] for reply in replies]
            self.assertEqual(again_id, first_id)
            self.assertNotEqual(other_id, first_id)
            self.assertEqual(self.started, [first_id, other_id])

        def a_deleted_chat_is_no_answer() -> None:
            # The chat, or the waiting message, of the first Send was deleted: the same Send starts the work anew.
            first_id = self.send({"prompt": prompt, "submission_id": "send-l"}).get_json()["task_id"]
            server.state.tasks.pop(first_id)
            server.state.active_task_runners.discard(first_id)
            second_id = self.send({"prompt": prompt, "submission_id": "send-l"}).get_json()["task_id"]
            self.assertNotEqual(second_id, first_id)
            self.assertEqual(self.started, [first_id, second_id])
            with patch.object(server, "full_locked", return_value=True):
                body = {"prompt": prompt, "queue": True, "submission_id": "send-m"}
                queued_id = self.send(body).get_json()["task_id"]
                server.state.message_queue.clear()
                again_id = self.send(body).get_json()["task_id"]
            self.assertNotEqual(again_id, queued_id)
            self.assertEqual([item["task_id"] for item in server.state.message_queue], [again_id])

        def a_queue_refusal_keeps_no_identity() -> None:
            # The first Send could not wait (the queue is full): no identity is kept, so the retry starts a chat.
            with (
                patch.object(server, "full_locked", return_value=True),
                patch.object(worker_constants, "QUEUE_MAX_MESSAGES", 0),
            ):
                first = self.send({"prompt": prompt, "queue": True, "submission_id": "send-i"})
            self.assertEqual(first.status_code, 409)
            second = self.send({"prompt": prompt, "submission_id": "send-i"})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(self.started, [second.get_json()["task_id"]])

        def other_identity_is_another_send() -> None:
            # A different submission_id is a different Send: two Sends, two chats, even with the same text.
            with patch.object(server, "full_locked", return_value=False):
                first = self.send({"prompt": prompt, "submission_id": "send-e1"})
                second = self.send({"prompt": prompt, "submission_id": "send-e2"})
            self.assertEqual((first.status_code, second.status_code), (200, 200))
            self.assertNotEqual(first.get_json()["task_id"], second.get_json()["task_id"])
            self.assertEqual(len(self.started), 2)

        def no_identity_at_all() -> None:
            # Without a submission_id the route works as before: every Send is its own chat.
            with patch.object(server, "full_locked", return_value=False):
                first = self.send({"prompt": prompt})
                second = self.send({"prompt": prompt})
            self.assertEqual((first.status_code, second.status_code), (200, 200))
            self.assertNotEqual(first.get_json()["task_id"], second.get_json()["task_id"])
            self.assertEqual(len(self.started), 2)

        def a_bad_identity_is_refused() -> None:
            # An identity that is not a short text is refused before anything starts.
            for value in ("", "   ", 42, "x" * 1000):
                self.assertEqual(self.send({"prompt": prompt, "submission_id": value}).status_code, 400)
            self.assertEqual(self.started, [])

        def a_repeat_during_the_start_is_no_answer() -> None:
            # The repeat arrives while the first Send still saves its files, and that save then fails: the repeat must
            # not be accepted, because the page would drop the draft of a chat that never started.
            body = {"prompt": prompt, "submission_id": "send-n"}
            during = []

            def fail_after_a_repeat(*_args: object) -> None:
                during.append(server.app.test_client().post("/tasks", json=body, headers=self.headers).status_code)
                raise OSError("disk full")

            with patch.object(server, "store_uploads", side_effect=fail_after_a_repeat):
                self.assertEqual(self.send(body).status_code, 500)
            self.assertEqual(during, [409])
            self.assertEqual(self.send(body).status_code, 200)
            self.assertEqual(len(self.started), 1)

        def a_waiting_message_that_started_is_its_chat() -> None:
            # The first message left the queue and runs: the repeat names that chat, no longer as a waiting one.
            body = {"prompt": prompt, "queue": True, "submission_id": "send-o"}
            with patch.object(server, "full_locked", return_value=True):
                queued_id = self.send(body).get_json()["task_id"]
            server.start_next_queued()
            self.assertEqual(self.started, [queued_id])
            again = self.send(body)
            self.assertEqual((again.status_code, again.get_json()["task_id"]), (200, queued_id))
            self.assertEqual(self.started, [queued_id])

        def a_restart_keeps_the_answer() -> None:
            # The worker restarts before the retries: it reads its chats and its queue from disk, and still knows both.
            running = {"prompt": prompt, "submission_id": "send-q"}
            waiting = {"prompt": prompt, "queue": True, "submission_id": "send-r"}
            running_id = self.send(running).get_json()["task_id"]
            with patch.object(server, "full_locked", return_value=True):
                waiting_id = self.send(waiting).get_json()["task_id"]
                server.state.tasks.clear()
                server.state.message_queue.clear()
                server.state.active_task_runners.clear()
                server.load_task_index()
                server.load_message_queue()
                replies = [self.send(running), self.send(waiting)]
            self.assertEqual([(reply.status_code, reply.get_json()["task_id"]) for reply in replies],
                             [(200, running_id), (202, waiting_id)])
            self.assertEqual(self.started, [running_id])
            self.assertEqual([item["task_id"] for item in server.state.message_queue], [waiting_id])

        def an_unstored_identity_starts_nothing() -> None:
            # Without a stored identity a retry could run twice, so the Send is refused before anything starts.
            body = {"prompt": prompt, "submission_id": "send-p"}
            with patch.object(server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
                self.assertEqual(self.send(body).status_code, 503)
            self.assertEqual((self.started, dict(server.state.tasks)), ([], {}))
            self.assertEqual(self.send(body).status_code, 200)

        for name, run in (
            ("a started chat is answered again", started_then_repeated),
            ("a queued chat is answered again", queued_then_repeated),
            ("a refused send retries on its own", refused_then_repeated),
            ("a failed start retries on its own", failed_start_then_repeated),
            ("a failed upload retries on its own", failed_upload_then_repeated),
            ("a queue refusal keeps no identity", a_queue_refusal_keeps_no_identity),
            ("a replayed identity with other text is a new send", a_replayed_identity_with_other_text_is_a_new_send),
            ("other files are a new send", other_files_are_a_new_send),
            ("a deleted chat is no answer", a_deleted_chat_is_no_answer),
            ("another identity is another send", other_identity_is_another_send),
            ("no identity keeps the old behavior", no_identity_at_all),
            ("a bad identity is refused", a_bad_identity_is_refused),
            ("a repeat during the start is no answer", a_repeat_during_the_start_is_no_answer),
            ("a waiting message that started is its chat", a_waiting_message_that_started_is_its_chat),
            ("a restart keeps the answer", a_restart_keeps_the_answer),
            ("an unstored identity starts nothing", an_unstored_identity_starts_nothing),
        ):
            # Each case runs bare, not inside subTest: a runner that does not report subTest failures would
            # otherwise pass this table even when a case fails.
            self.reset_state()
            run()

    def test_the_identities_table_stays_bounded(self) -> None:
        """The stored identities cannot grow without bound, and the newest one still answers its repeat."""
        path = self.root / "new_chat_sends.json"
        path.write_text(json.dumps({f"old-{index}": {"task_id": "20200101T000000Z-0000000a", "content": "old"}
                                    for index in range(500)}), encoding="utf-8")
        body = {"prompt": "Check the porch light", "submission_id": "send-j"}
        first, second = self.send(body), self.send(body)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(second.get_json()["task_id"], first.get_json()["task_id"])
        self.assertLessEqual(len(json.loads(path.read_text(encoding="utf-8"))), 500)

    @unittest.skipUnless(shutil.which("node"), "node is not installed here")
    def test_the_draft_keeps_the_identity_of_its_send(self) -> None:
        """The identity lives and ends with the draft; browser_draft_keep.cjs checks the whole Send in a browser."""
        ids = run_js(r"""
let made = 0;
/** Open the page: shared is the storage that outlives the app, own the storage of this window. */
const openPage = (shared, own) => {
  const ctx = createDom();
  if (shared) ctx.localStorage = shared;
  if (own) ctx.sessionStorage = own;
  ctx.__makeId = () => `send-${++made}`;
  loadAssets(ctx, ["chat-core.js"]);
  return ctx;
};
/** Press Send with this text, or with the draft that the page brings back, and give the identity that goes out. */
const send = (ctx, text) => {
  ctx.__text = text;
  return vm.runInContext(`
    state.drafts.set(null, __text ?? state.drafts.get(null));
    state.drafts.submissionId(null, __makeId);
  `, ctx);
};
const accept = (ctx) => vm.runInContext("state.drafts.endDraft(null)", ctx);

const page = openPage();
const first = send(page, "Check the porch light");
const same = {
  again: send(page, "Check the porch light"),
  spaces: send(page, "Check the porch light "),
  reloaded: send(openPage(page.localStorage, page.sessionStorage)),
  reopened: send(openPage(page.localStorage)),
};
const other = {};
send(page, "Check the hall light");
other.edited = send(page, "Check the porch light");
accept(page);
other.accepted = send(page, "Check the porch light");
accept(page);
const files = send(page, "");
same.filesAgain = send(page, "") === files ? first : "another";
accept(page);
other.filesAccepted = send(page, "") === files ? first : "another";
console.log(JSON.stringify({ first, same, other }));
""")
        self.assertEqual({name for name, value in ids["same"].items() if value != ids["first"]}, set())
        self.assertEqual({name for name, value in ids["other"].items() if value == ids["first"]}, set())


if __name__ == "__main__":
    unittest.main()