"""The Stop of a chat and the helpers of its turns, cut from test_live_exchange.py for its size.

That file keeps the fake live process, the setup both parts share, and the exchange cases. This file takes what it
needs from there, so that no test runs twice.
"""

import unittest

import test_live_exchange as exchange_module
from helper_activity import DONE, ENDED, RUNNING, STOPPED, STOPPING


class LiveExchangeMoreTests(exchange_module.LiveExchangeCase, unittest.TestCase):
    """Run the real run_task on the fake live process, pressing Stop on a chat and on the helpers of its turns."""

    def get(self, path: str) -> dict:
        """One authenticated GET of the page, as its json."""
        response = exchange_module.server.app.test_client().get(path, headers={"Authorization": f"Bearer {exchange_module.server.api_token()}"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return exchange_module.json.loads(response.get_data())

    def helper_rows(self, chat_id: str) -> dict:
        """The runtime helper snapshot of one chat: revision and rows keyed by originating worker turn id."""
        return exchange_module.server.helper_tracker.snapshot(chat_id)

    def stop(self):
        """Press Stop on the chat."""
        return exchange_module.server.app.test_client().post(
            "/tasks/task/cancel", headers={"Authorization": f"Bearer {exchange_module.server.api_token()}"})

    def test_stop_ends_the_turn_when_nothing_can_be_saved(self):
        self.next_live = lambda: exchange_module.LiveCodex(hold=True)
        for label, stopped_before in (("the first Stop", False), ("a repeated Stop on a turn that still runs", True)):
            with self.subTest(label):
                runner = exchange_module.threading.Thread(target=self.message, daemon=True)
                runner.start()
                self.wait_for(lambda: self.spawned and self.spawned[0].open_turns)
                with exchange_module.server.state.lock:
                    exchange_module.server.state.tasks["task"]["cancellation_requested"] = stopped_before
                with exchange_module.patch.object(exchange_module.server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
                    response = self.stop()
                    runner.join(10)
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                self.assertFalse(runner.is_alive(), "the exchange ended")
                self.assertEqual(self.spawned[0].open_turns, {}, "Codex stopped the turn")

    def test_a_stopped_chat_keeps_its_place_until_its_turn_is_over(self):
        self.next_live = lambda: exchange_module.LiveCodex(hold=True, deaf=True)
        self.stack.enter_context(exchange_module.patch.object(self.host, "cancel", exchange_module.partial(self.host.cancel, timeout=0.2)))
        for number, ending in enumerate(("the turn completes", "the process is gone")):
            with self.subTest(ending):
                runner = exchange_module.threading.Thread(target=self.message, daemon=True)
                runner.start()
                self.wait_for(lambda: self.spawned and len(self.spawned[-1].open_turns) == 1)
                live = self.spawned[-1]
                [(stopped_turn, stopped_thread)] = live.open_turns.items()
                other_id = f"other-turn-{number}"
                exchange_module.server.state.tasks["other"] = {"task_id": "other", "status": "queued", "current_turn_id": other_id,
                                         "turns": [{"turn_id": other_id, "message": "Check the porch light"}]}
                other = exchange_module.threading.Thread(target=exchange_module.server.run_task, args=("other", "Check the porch light"), daemon=True)
                other.start()
                self.wait_for(lambda: len(live.open_turns) == 2)
                [(other_turn, other_thread)] = [turn for turn in live.open_turns.items() if turn[0] != stopped_turn]
                copy = exchange_module.server.get_run_dir("task") / exchange_module.server.BACKUP_DIR / "secrets.yaml"
                copy.parent.mkdir(parents=True, exist_ok=True)

                self.assertEqual(self.stop().status_code, 200)
                self.wait_for(lambda: self.host.restart_due)  # The wait for the interrupted turn is over.
                copy.write_text("invented: value\n", encoding="utf-8")  # The old turn still writes.
                runner.join(0.5)
                self.assertTrue(runner.is_alive(), "the chat keeps its place, so no next message can start")
                self.assertTrue(self.host.chat("task").working)
                self.assertIsNone(live.returncode, "the other chat goes on")

                if ending == "the turn completes":
                    live.answer(stopped_thread, stopped_turn)
                    runner.join(5)
                    self.assertFalse(runner.is_alive())
                    self.assertIsNone(live.returncode, "the other chat goes on")
                live.answer(other_thread, other_turn)
                other.join(5)
                runner.join(5)
                self.assertFalse(runner.is_alive() or other.is_alive())
                self.assertIsNotNone(live.returncode, "the process was replaced once no other chat worked")
                self.assertFalse(copy.exists(), "the secret copy is removed after the turn")
                self.assertEqual(exchange_module.server.state.tasks["task"]["status"], "cancelled")
                self.assertEqual(exchange_module.server.state.tasks["other"]["status"], "completed", exchange_module.server.state.tasks["other"].get("error"))

    def test_both_reads_carry_the_helpers_of_each_chat(self):
        """Two chats each start a helper: both authenticated task and activity reads carry only that chat's rows,
        mid-run and after detach completion, without changing the activity cursor or parent running flag."""
        self.next_live = lambda: exchange_module.LiveCodex(hold=True, spawn_on_turn=True)
        first = exchange_module.threading.Thread(target=self.message)
        first.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("task")["turns"].values() for c in rows))
        second = exchange_module.threading.Thread(target=self.message, kwargs={"task_id": "other"})
        second.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("other")["turns"].values() for c in rows))
        # Reload mid-run: both reads isolate each chat and report its running, addressable helper.
        for chat_id, turn_id, idx in (("task", "worker-turn-1", 0), ("other", "worker-turn-2", 1)):
            with self.subTest(phase="mid-run", chat=chat_id):
                task_helpers = self.get(f"/tasks/{chat_id}")["task"]["helpers"]
                activity = self.get(f"/tasks/{chat_id}/activity")
                for helpers in (task_helpers, activity["helpers"]):
                    self.assertEqual(list(helpers["turns"]), [turn_id])
                    (child,) = helpers["turns"][turn_id]
                    self.assertEqual((child["child_id"], child["label"], child["status"], child["addressable"]),
                                     (self.spawned[0].children[idx][0], "Check the porch light", RUNNING, True))
        live = self.spawned[0]
        parents = [(turn, thread) for turn, thread in list(live.open_turns.items())
                   if not thread.startswith("live-child-")]
        self.assertEqual(len(parents), 2)
        for turn, thread in parents:
            live.answer(thread, turn)  # Both messages end; their helpers keep running after detach.
        first.join(10)
        second.join(10)
        self.assertFalse(first.is_alive() or second.is_alive())
        exchange_module.server.finish_activity("task")
        exchange_module.server.finish_activity("other")
        self.assertEqual(self.host.live_chats(), ["other", "task"])
        before = self.get("/tasks/task/activity")
        self.assertFalse(before["running"])
        for turn, thread in list(live.open_turns.items()):
            live.emit(method="turn/completed", params={"threadId": thread, "turn": {"id": turn, "status": "completed"}})
        self.wait_for(lambda: all(
            child["status"] == DONE for cid in ("task", "other")
            for rows in self.helper_rows(cid)["turns"].values() for child in rows))
        # Post-detach completion reaches both task and saved-step activity reads and advances helper revision alone.
        for chat_id, turn_id, idx in (("task", "worker-turn-1", 0), ("other", "worker-turn-2", 1)):
            with self.subTest(phase="post-detach", chat=chat_id):
                task_helpers = self.get(f"/tasks/{chat_id}")["task"]["helpers"]
                activity = self.get(f"/tasks/{chat_id}/activity")
                self.assertFalse(activity["running"])
                if chat_id == "task":
                    self.assertEqual(activity["seq"], before["seq"])
                    self.assertGreater(activity["helpers"]["revision"], before["helpers"]["revision"])
                for helpers in (task_helpers, activity["helpers"]):
                    self.assertEqual(list(helpers["turns"]), [turn_id])
                    (child,) = helpers["turns"][turn_id]
                    self.assertEqual((child["child_id"], child["status"], child["addressable"]),
                                     (live.children[idx][0], DONE, False))
                    self.assertGreaterEqual(child["elapsed_ms"], 0)
        # Deleting one chat clears its runtime helper rows and spares the other chat.
        deleted = exchange_module.server.app.test_client().delete("/tasks/other", headers={"Authorization": f"Bearer {exchange_module.server.api_token()}"})
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.helper_rows("other"), {"revision": 0, "turns": {}})
        self.assertIn("worker-turn-1", self.helper_rows("task")["turns"])

    def test_a_restarted_worker_shows_no_helpers_for_a_finished_message(self):
        """The rows are runtime-only: a restarted worker yields empty helper rows on both task and activity reads."""
        self.next_live = lambda: exchange_module.LiveCodex(spawn_on_turn=True)
        self.assertEqual(self.message()["status"], "completed")
        exchange_module.server.finish_activity("task")
        self.assertIn("worker-turn-1", self.get("/tasks/task")["task"]["helpers"]["turns"])
        self.assertIn("worker-turn-1", self.get("/tasks/task/activity")["helpers"]["turns"])
        with exchange_module.patch.object(exchange_module.server, "helper_tracker", exchange_module.helper_activity.HelperTracker()):
            self.assertEqual(self.get("/tasks/task")["task"]["helpers"], {"revision": 0, "turns": {}})
            self.assertEqual(self.get("/tasks/task/activity")["helpers"], {"revision": 0, "turns": {}})

    def test_the_helpers_of_an_earlier_message_survive_a_later_one(self):
        """Both reads carry the helpers of earlier originating turns even when the chat ran a later message."""
        self.next_live = lambda: exchange_module.LiveCodex(spawn_on_turn=True)
        self.assertEqual(self.message()["status"], "completed")
        child = self.spawned[0].children[0][0]
        self.assertEqual(self.message()["status"], "completed")
        for helpers in (self.get("/tasks/task")["task"]["helpers"], self.get("/tasks/task/activity")["helpers"]):
            self.assertEqual(sorted(helpers["turns"]), ["worker-turn-1", "worker-turn-2"])
            self.assertEqual([entry["child_id"] for entry in helpers["turns"]["worker-turn-1"]], [child])
        self.assertEqual(self.helper_rows("other"), {"revision": 0, "turns": {}})

    def start_one_helper(self, task_id: str, *, fresh: bool = True, refuse_interrupt: bool = False) -> exchange_module.LiveCodex:
        """Run one message of `task_id` on a process that holds its turn open and spawns one helper, and return it."""
        if fresh:
            self.host.close()
            for runner in self.runners:
                runner.join(10)
            self.spawned.clear()
            self.next_live = lambda: exchange_module.LiveCodex(hold=True, spawn_on_turn=True, refuse_interrupt=refuse_interrupt,
                                               interrupt_ends=False)
            exchange_module.server.state.live_codex = self.host = exchange_module.server.make_live_codex(**exchange_module.LIMITS)
            self.addCleanup(self.host.close)
        runner = exchange_module.threading.Thread(target=self.message, kwargs={"task_id": task_id}, daemon=True)
        self.runners.append(runner)
        runner.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows(task_id)["turns"].values() for c in rows))
        return self.spawned[-1]
    def helper_row(self, task_id: str) -> dict:
        """The one row of the one helper of one chat, as the API sends it."""
        (row,) = [child for rows in self.helper_rows(task_id)["turns"].values() for child in rows]
        return row
    def press(self, task_id: str, child_id: str, revision: object = 0, *, credentials: bool = True) -> tuple[int, dict]:
        """One press of the page on one helper, as (status, body). With no credentials the route refuses it."""
        headers = {"Authorization": f"Bearer {exchange_module.server.api_token()}"} if credentials else {}
        response = exchange_module.server.app.test_client().post(f"/tasks/{task_id}/helpers/{child_id}/stop",
                                                json={"revision": revision}, headers=headers)
        return response.status_code, exchange_module.json.loads(response.get_data())
    def stop_with_no_credentials(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("unauthorized")
        status, _body = self.press("unauthorized", live.children[0][0], self.helper_row("unauthorized")["revision"],
                                   credentials=False)
        return (status,), live.interrupts()
    def stop_a_helper_of_another_chat(self) -> tuple[tuple, tuple]:
        """A helper of one chat named on another: this chat started no such helper, so nothing of either stops."""
        live = self.start_one_helper("chat-a")
        self.start_one_helper("chat-b", fresh=False)  # One process, so chat-b's helper has an id of its own.
        status, body = self.press("chat-a", self.helper_row("chat-b")["child_id"], self.helper_row("chat-a")["revision"])
        self.assertFalse(body["ok"], "the press named a helper of another chat")
        self.assertEqual([self.helper_row(chat)["status"] for chat in ("chat-a", "chat-b")], [RUNNING, RUNNING])
        return (status,), live.interrupts()
    def stop_the_same_run_twice(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("twice")
        child, revision = live.children[0][0], self.helper_row("twice")["revision"]
        # The row before the helper's turn started, then the run itself, then that run again while the stop waits.
        return tuple(self.press("twice", child, at)[0] for at in (revision - 1, revision, revision)), live.interrupts()
    def stop_a_helper_whose_run_ended(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("ended")
        child, turn = live.children[0]
        live.answer(child, turn)  # Its turn ended on its own before the press arrived.
        self.wait_for(lambda: self.helper_row("ended")["status"] == DONE)
        status, body = self.press("ended", child, self.helper_row("ended")["revision"])
        self.assertFalse(body["ok"], "the press named a run that had ended")
        return (status,), live.interrupts()
    def stop_one_helper_while_its_chat_runs(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("running")
        self.start_one_helper("beside", fresh=False)  # Another chat on the same process, with a helper of its own.
        child, turn = live.children[0]
        self.assertEqual(exchange_module.server.child_turn_now(self.host, "running", child), turn, "the child map names the turn")
        status, body = self.press("running", child, self.helper_row("running")["revision"])
        self.assertEqual([row["status"] for rows in body["helpers"]["turns"].values() for row in rows], [STOPPING])
        self.assertEqual(self.helper_row("running")["status"], STOPPING)
        self.assertEqual(exchange_module.server.state.tasks["running"]["status"], "running", "the chat's own run goes on")
        self.assertFalse(exchange_module.server.state.approval_sessions["running"].finished.is_set(), "its permission requests stay open")
        self.assertEqual(sorted(live.open_turns), ["live-child-turn-2", "live-turn-1", "live-turn-2"], "the others run")
        # The dispatch is not a result: the helper stays Stopping until Codex ends that turn as interrupted.
        live.open_turns.pop(turn, None)
        live.emit(method="turn/completed", params={"threadId": child, "turn": {"id": turn, "status": "interrupted"}})
        self.wait_for(lambda: self.helper_row("running")["status"] == STOPPED)
        self.assertEqual(exchange_module.server.state.tasks["running"]["status"], "running")
        self.assertEqual((exchange_module.server.state.tasks["beside"]["status"], self.helper_row("beside")["status"]), ("running", RUNNING))
        return (status,), live.interrupts()
    def start_detached_helper(self, task_id: str) -> exchange_module.LiveCodex:
        """As start_one_helper, and then the message ends: its helper still runs, with no session on the chat."""
        live = self.start_one_helper(task_id)
        live.answer(*next((th, t) for t, th in live.open_turns.items() if not th.startswith("live-child-")))
        self.wait_for(lambda: self.host.chat(task_id).session is None)
        return live
    def stop_one_helper_after_the_message_detached(self) -> tuple[tuple, tuple]:
        live = self.start_detached_helper("detached")
        child, revision = live.children[0][0], self.helper_row("detached")["revision"]
        status, body = self.press("detached", child, revision)
        # The page gets the id that went out on the wire, which belongs to this press and not to the exchange.
        self.assertEqual((status, body["status"], body["child_id"], body["request_id"],
                          self.helper_row("detached")["status"]),
                         (200, STOPPING, child, live.methods("turn/interrupt")[0]["id"], STOPPING))
        return (status,), live.interrupts()
    def stop_one_helper_when_codex_rejects_it(self) -> tuple[tuple, tuple]:
        """Codex answers the interrupt with an error after the message detached: the page may press again."""
        live = self.start_detached_helper("rejected")
        live.deaf = True  # The test answers the interrupt itself.
        child, revision = live.children[0][0], self.helper_row("rejected")["revision"]
        first, body = self.press("rejected", child, revision)
        live.emit(id=body["request_id"], error={"code": -32600, "message": "Interrupt refused"})
        self.wait_for(lambda: self.helper_row("rejected").get("stop_error", {}).get("retryable"))
        self.assertEqual(self.helper_row("rejected")["status"], RUNNING)
        second = self.press("rejected", child, revision)[0]
        self.assertNotIn("stop_error", self.helper_row("rejected"), "the new press replaces the error")
        self.assertFalse(self.host.restart_due)
        return (first, second), live.interrupts()

    def stop_one_helper_when_the_interrupt_did_not_go_out(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("retry", refuse_interrupt=True)
        child, revision = live.children[0][0], self.helper_row("retry")["revision"]
        failed, body = self.press("retry", child, revision)
        self.assertEqual((failed, body["retryable"]), (502, True))
        self.assertEqual(self.helper_row("retry")["status"], RUNNING, "nothing went out, so the press may be made again")
        live.refuse_interrupt = False
        return (failed, self.press("retry", child, revision)[0]), live.interrupts()

    def stop_a_helper_whose_connection_is_gone(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("gone")
        child = live.children[0][0]
        exchange_module.server.helper_tracker.run("gone", child).connection = None  # Its connection is gone: it writes to none.
        status, body = self.press("gone", child, self.helper_row("gone")["revision"])
        self.assertEqual((status, body["error"]), (409, exchange_module.server.HELPER_STOP_GONE))
        return (status,), live.interrupts()

    def stop_a_helper_absent_from_the_current_map(self) -> tuple[tuple, tuple]:
        live = self.start_one_helper("unmapped")
        child = live.children[0][0]
        with exchange_module.server.state.lock:
            self.host.chat("unmapped").child_turns.pop(child)
        status, _ = self.press("unmapped", child, self.helper_row("unmapped")["revision"])
        return (status,), live.interrupts()

    def test_the_stop_of_one_helper(self):
        """One table over the real route and the writes the process got: every press one makes on one helper."""
        self.addCleanup(lambda: [runner.join(10) for runner in self.runners])  # None outlives the patches of it.
        one = (("live-child-1", "live-child-turn-1"),)  # The one helper of each case's own process.
        cases = (
            # The route reads the revision before anything else, so no chat or helper is needed to refuse one.
            ("a press with a revision that is not a number", lambda: (tuple(
                self.press("any-chat", "any-child", bad)[0] for bad in (None, -1, "2")), ()), (400, 400, 400), ()),
            ("a press with no credentials", self.stop_with_no_credentials, (401,), ()),
            ("a helper of another chat", self.stop_a_helper_of_another_chat, (404,), ()),
            ("a chat that does not exist", lambda: ((self.press("no-chat", "any-child", 1)[0],), ()), (404,), ()),
            ("a stale press, then two of the same run", self.stop_the_same_run_twice, (409, 200, 409), one),
            ("a helper whose run ended", self.stop_a_helper_whose_run_ended, (409,), ()),
            ("a helper whose connection is gone", self.stop_a_helper_whose_connection_is_gone, (409,), ()),
            ("a helper absent from the current map", self.stop_a_helper_absent_from_the_current_map, (409,), ()),
            ("one helper while the chat runs", self.stop_one_helper_while_its_chat_runs, (200,), one),
            ("one helper after the message detached", self.stop_one_helper_after_the_message_detached, (200,), one),
            ("not sent, then a retry", self.stop_one_helper_when_the_interrupt_did_not_go_out, (502, 200), one),
            ("rejected, then a retry", self.stop_one_helper_when_codex_rejects_it, (200, 200), one * 2),
        )
        for label, action, statuses, interrupts in cases:
            with self.subTest(case=label):
                self.assertEqual(action(), (statuses, interrupts))

    def test_the_whole_chat_stop_names_each_turn_it_interrupts(self):
        """The Stop of the whole chat interrupts the chat's own turn and each helper turn, one request id per turn."""
        self.addCleanup(lambda: [runner.join(10) for runner in self.runners])  # None outlives the patches of it.
        self.next_live = lambda: exchange_module.LiveCodex(hold=True, spawn_on_turn=True)
        runner = exchange_module.threading.Thread(target=self.message, daemon=True)
        runner.start()
        self.wait_for(lambda: any(c["addressable"] for rows in self.helper_rows("task")["turns"].values() for c in rows))
        live = self.spawned[0]
        self.assertEqual(self.stop().status_code, 200)
        runner.join(10)
        written = live.methods("turn/interrupt")
        self.assertEqual([(call["params"]["threadId"], call["params"]["turnId"]) for call in written],
                         [(live.methods("turn/start")[0]["params"]["threadId"], "live-turn-1"), *live.children])
        self.assertEqual([call["id"].split("-stop", 1)[1] for call in written], ["", "-1"])

    def test_dedicated_process_settles_helpers_on_exit_and_cancel(self):
        """On the dedicated-process fallback, confirmed exit in run_process_exchange and cancel_task settles rows."""
        self.options["warm_start"] = False
        sid = "019fc242-910a-7c92-a17d-54c014e19fc4"

        def spawn_with_helper(*_args, **_kwargs):
            proc = exchange_module.StubAppServer(sid, {"status": "completed", "summary": "Done"})

            def emit_helper():
                proc.emit(method="item/completed", params={"threadId": sid, "turnId": proc.turn_id, "item": {
                    "id": "ded-spawn", "type": "collabAgentToolCall", "tool": "spawnAgent",
                    "senderThreadId": sid, "receiverThreadIds": ["ded-child"], "prompt": "Check porch"}})
                proc.emit(method="turn/started", params={"threadId": "ded-child", "turn": {"id": "ded-ct"}})

            proc.on_turn = emit_helper
            return proc

        with exchange_module.patch.object(exchange_module.server.subprocess, "Popen", side_effect=spawn_with_helper):
            self.assertEqual(self.message()["status"], "completed")
        for helpers in (self.get("/tasks/task")["task"]["helpers"], self.get("/tasks/task/activity")["helpers"]):
            (row,) = helpers["turns"]["worker-turn-1"]
            self.assertEqual((row["child_id"], row["status"], row["addressable"]), ("ded-child", ENDED, False))
        # Cancellation reap path settles remaining running rows once process exit is confirmed.
        exchange_module.server.state.tasks["ded-cancel"] = {"task_id": "ded-cancel", "status": "running", "current_turn_id": "w-cancel"}
        exchange_module.server.helper_tracker.begin("ded-cancel", "w-cancel", sid)
        exchange_module.server.helper_tracker.note("item/completed", {"threadId": sid, "turnId": "p-c", "item": {
            "id": "s-c", "type": "collabAgentToolCall", "tool": "spawnAgent",
            "senderThreadId": sid, "receiverThreadIds": ["cancel-child"]}})
        exchange_module.server.state.running_processes["ded-cancel"] = exchange_module.LiveCodex(hold=True)
        resp = exchange_module.server.app.test_client().post("/tasks/ded-cancel/cancel",
                                             headers={"Authorization": f"Bearer {exchange_module.server.api_token()}"})
        self.assertEqual(resp.status_code, 200)
        (cancelled_row,) = self.helper_rows("ded-cancel")["turns"]["w-cancel"]
        self.assertEqual((cancelled_row["status"], cancelled_row["addressable"]), (ENDED, False))


if __name__ == "__main__":
    unittest.main()
