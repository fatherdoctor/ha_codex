"""Conversation persistence and continuation API regressions.

The rest of the saved chats is in test_conversations_more.py, which takes the isolated worker and the helpers of
this file by name and imports no test class back: the list and its filters, pinning, renaming, deleting, the log
route, one whole exchange, and the chat page.
"""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app_server_fixture import StubAppServer
from test_server import server
from chat_stores import own_runners
from chat_scripts import chat_script
import task_store
import worker_constants
from message_queue import CORRECTION_STALE_TURN, correction_input


class ConversationTests(unittest.TestCase):
    """Saved chats: continuing a chat, its model and reasoning settings, and the choice a new chat starts on."""

    def setUp(self):
        """Isolate task storage and CODEX_HOME in a temp directory, save a Codex session, and mock the task runner."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        # Listing chats reads the schedule store under DATA_ROOT; keep it off the real /data.
        self.stack.enter_context(patch.object(server.paths, "data_root", self.root / "data"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.runner = self.stack.enter_context(patch.object(server, "start_background_task"))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.paths.codex_home / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True)
        self.session_file = session_dir / f"rollout-2026-09-20T01-00-00-{self.session_id}.jsonl"
        self.session_file.write_text('{}\n')

    def post(self, path, body):
        """POST a JSON body to the worker API with the test token."""
        return self.client.post(path, json=body, headers=self.headers)

    def create(self, message="Review my automation"):
        """Create a queued task through the API and return its id."""
        response = self.post("/tasks", {"prompt": message})
        self.assertEqual(response.status_code, 200)
        return response.json["task_id"]

    def finish(self, task_id, status="completed", summary="First answer"):
        """End the current exchange with the saved session and release the task runner."""
        server.update_task(task_id, status=status, session_id=self.session_id, summary=summary, completed_at=server.utc_now())
        server.state.active_task_runners.discard(task_id)

    def test_continue_preserves_exchanges_and_survives_restart(self):
        """Continuing a chat adds an exchange, leaves the earlier one unchanged, and the history survives a restart."""
        task_id = self.create()
        self.finish(task_id)
        original = copy.deepcopy(server.state.tasks[task_id]["turns"][0])
        response = self.post(f"/tasks/{task_id}/continue", {"message": "Apply that suggestion"})
        self.assertEqual(response.status_code, 200)
        self.runner.assert_called_with(task_id, "Review my automation", session_id=self.session_id, reply="Apply that suggestion")
        self.assertEqual(server.state.tasks[task_id]["turns"][0], original)
        self.assertEqual(server.state.tasks[task_id]["summary"], "")
        self.finish(task_id, summary="Second answer")
        server.state.tasks.clear()
        server.load_task_index()
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual([turn["summary"] for turn in task["turns"]], ["First answer", "Second answer"])
        self.assertEqual([turn["message"] for turn in task["turns"]], ["Review my automation", "Apply that suggestion"])
        self.assertTrue(task["can_continue"])
        self.assertFalse(task["history_incomplete"])

    def test_all_terminal_statuses_can_continue(self):
        """A completed, waiting, failed, or cancelled chat can be continued, which clears a cancellation request."""
        for status in server.CONTINUABLE_STATUSES:
            with self.subTest(status=status):
                task_id = self.create()
                self.finish(task_id, status=status)
                if status == "cancelled":
                    server.state.tasks[task_id]["cancellation_requested"] = True
                response = self.post(f"/tasks/{task_id}/continue", {"message": "Continue"})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(server.state.tasks[task_id]["cancellation_requested"])
                self.assertEqual(server.state.tasks[task_id]["status"], "queued")
                self.finish(task_id)

    def codex_session(self, task_id, session_id=None):
        """Return the approval session the worker would make for this chat, without starting it."""
        return server.create_approval_session(
            task_id, StubAppServer(session_id or self.session_id), "Prompt", self.root / "final",
            session_id, {}, server.read_options(),
        )

    def test_model_settings_persist_and_apply_to_new_and_resumed_runs(self):
        """A chat's model and reasoning level are saved, survive a restart, and reach Codex on new and resumed runs."""
        settings = {"model": "gpt-6.1-terra", "reasoning_effort": "ultra"}
        response = self.post("/tasks", {"prompt": "Review", "chat_settings": settings})
        self.assertEqual(response.status_code, 200)
        task_id = response.json["task_id"]
        session = self.codex_session(task_id)
        self.assertEqual(session.thread_params["model"], "gpt-6.1-terra")
        self.assertEqual(session.turn_params["effort"], "ultra")
        self.finish(task_id)
        first = copy.deepcopy(server.state.tasks[task_id]["turns"][0])
        settings = {"model": "gpt-5.6-luna", "reasoning_effort": "max"}
        with patch.object(server, "utc_now", return_value="2027-01-01T00:00:00+00:00"):
            response = self.post(f"/tasks/{task_id}/settings", {"chat_settings": settings})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.state.tasks[task_id]["turns"][0], first)
        server.state.tasks.clear()
        server.load_task_index()
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(task["chat_settings"], {**settings, "fast": None})
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
        session = self.codex_session(task_id, self.session_id)
        self.assertEqual(session.thread_params["model"], "gpt-5.6-luna")
        self.assertEqual(session.turn_params["effort"], "max")
        self.assertEqual(session.thread_params["threadId"], self.session_id)
        self.assertEqual(server.state.tasks[task_id]["turns"][0], first)

    def test_settings_inherit_defaults_without_leaking_between_chats(self):
        """A chat with no selection of its own follows the add-on options, and chats never share a selection."""
        options = {"codex_model": "gpt-6.2-sol", "model_reasoning_effort": "high"}
        with patch.object(server, "read_options", return_value=options):
            task_id = self.create()
            self.assertEqual(server.state.tasks[task_id]["turns"][0]["execution_settings"],
                             {"model": "gpt-6.2-sol", "reasoning_effort": "high", "fast": False})
            # An option edit after queuing must not change the queued run.
            options["codex_model"] = "gpt-6.1-terra"
            session = self.codex_session(task_id)
            self.assertEqual(session.thread_params["model"], "gpt-6.2-sol")
            self.finish(task_id)
            self.post(f"/tasks/{task_id}/settings", {"chat_settings": {"model": "gpt-6-astra", "reasoning_effort": "max"}})
            other = self.create("Separate chat")
            self.assertEqual(server.state.tasks[other]["chat_settings"], server.DEFAULT_CHAT_SETTINGS)
            self.assertEqual(server.state.tasks[other]["turns"][0]["execution_settings"]["model"], "gpt-6.1-terra")
            self.finish(other)
            response = self.post(f"/tasks/{task_id}/continue", {"message": "Reset", "chat_settings": {"model": None, "reasoning_effort": None}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(server.state.tasks[task_id]["turns"][-1]["execution_settings"],
                             {"model": "gpt-6.1-terra", "reasoning_effort": "high", "fast": False})
            self.assertEqual(options, {"codex_model": "gpt-6.1-terra", "model_reasoning_effort": "high"})

    def test_retired_model_continues_on_the_next_model_up(self):
        """A chat or add-on option still set to a retired model runs on the next model up instead of failing."""
        task_id = self.create()
        self.finish(task_id)
        server.state.tasks[task_id]["chat_settings"] = {"model": "gpt-5.5", "reasoning_effort": "xhigh"}
        bumped = {"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"}
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(task["chat_settings"], bumped)
        # Home Assistant actions continue a chat without sending its settings.
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
        self.assertEqual(server.state.tasks[task_id]["turns"][-1]["execution_settings"], {**bumped, "fast": False})
        self.assertEqual(server.state.tasks[task_id]["chat_settings"], {**bumped, "fast": None})
        session = self.codex_session(task_id, self.session_id)
        self.assertEqual(session.thread_params["model"], "gpt-6.2-sol")
        self.finish(task_id)
        # A page that was open during the update still sends the old model.
        response = self.post(f"/tasks/{task_id}/continue", {"message": "Again", "chat_settings": {"model": "gpt-5.5"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.state.tasks[task_id]["turns"][-1]["execution_settings"]["model"], "gpt-6.2-sol")
        self.finish(task_id)
        # The add-on option keeps accepting the old model, and new chats run on the next one up.
        with patch.object(server, "read_options", return_value={"codex_model": "gpt-5.5", "model_reasoning_effort": "high"}):
            other = self.create("Separate chat")
            self.assertEqual(server.state.tasks[other]["turns"][0]["execution_settings"],
                             {"model": "gpt-6.2-sol", "reasoning_effort": "high", "fast": False})
            catalog = self.client.get("/chat-options", headers=self.headers).json
            self.assertEqual(catalog["defaults"]["model"], "gpt-6.2-sol")
            self.assertEqual(catalog["default_efforts"], ["low", "medium", "high", "xhigh", "max", "ultra"])

    def test_each_retired_model_runs_its_replacement_wherever_it_is_saved(self):
        """An option, a saved chat, the remembered choice and a schedule all run the replacement at standard speed."""
        (self.root / "data").mkdir()
        remembered = self.root / "data" / server.LAST_CHAT_SETTINGS_NAME
        for retired, replacement in (("gpt-5.5", "gpt-6.2-sol"), ("gpt-5.6-sol", "gpt-6.2-sol"),
                                     ("gpt-5.6-terra", "gpt-6.1-terra")):
            expected = {"model": replacement, "reasoning_effort": "medium", "fast": False}
            for option in ("model_choice", "codex_model"):
                with self.subTest(retired=retired, saved_as=option), \
                        patch.object(server, "read_options", return_value={option: retired}):
                    task_id = self.create()
                    self.assertEqual(server.state.tasks[task_id]["turns"][0]["execution_settings"], expected)
                    self.finish(task_id)
            with self.subTest(retired=retired, saved_as="chat"):
                server.state.tasks[task_id]["chat_settings"] = {"model": retired, "reasoning_effort": None}
                self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
                self.assertEqual(server.state.tasks[task_id]["turns"][-1]["execution_settings"], expected)
                self.finish(task_id)
            with self.subTest(retired=retired, saved_as="remembered choice"):
                remembered.write_text(json.dumps({"model": retired}), encoding="utf-8")
                response = self.post("/tasks", {"prompt": "Review", "chat_settings": self.new_chat_settings()})
                self.assertEqual(response.status_code, 200)
                new_chat = response.json["task_id"]
                self.assertEqual(server.state.tasks[new_chat]["turns"][0]["execution_settings"], expected)
                self.finish(new_chat)
            worker = server.schedule_service.worker
            with (self.subTest(retired=retired, saved_as="schedule"),
                  patch.object(worker, "read_options", return_value=dict(server.state.default_options)),
                  patch.object(worker, "start_background_task")):
                run_id = f"scheduled-{retired}"
                server.schedule_service.runner.submit(run_id, "Check", "default", "Morning check", "c" * 32, model=retired)
                self.assertEqual(server.state.tasks[run_id]["turns"][0]["execution_settings"], expected)
                self.finish(run_id)

    def test_a_retired_model_pin_still_runs_the_chats_saved_on_it(self):
        """The pin stays as typed; a chat on that same model runs on it with its level and Fast choice."""
        for pin in ("gpt-5.6-sol", "gpt-5.6-terra"):
            saved = {"model": pin, "reasoning_effort": "max", "fast": True}
            with self.subTest(pin=pin), patch.object(server, "read_options", return_value={"model_pin": pin}):
                task_id = self.create()
                self.assertEqual(server.state.tasks[task_id]["turns"][0]["execution_settings"]["model"], pin)
                self.finish(task_id)
                server.state.tasks[task_id]["chat_settings"] = saved
                self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
                self.assertEqual(server.state.tasks[task_id]["turns"][-1]["execution_settings"], saved)
                self.finish(task_id)
                # Any other model is still refused.
                refused = self.post(f"/tasks/{task_id}/continue",
                                    {"message": "Next", "chat_settings": {"model": "gpt-6-astra"}})
                self.assertEqual(refused.status_code, 400)

    def test_retired_models_follow_the_chain_and_drop_an_unsupported_level(self):
        """A retired model resolves through the whole chain, and a reasoning level its replacement lacks is dropped."""
        with patch.dict(worker_constants.RETIRED_MODELS, {"older": "old-sol", "old-sol": "gpt-6-luna"}):
            self.assertEqual(server.current_model("older"), "gpt-6-luna")
            self.assertEqual(server.current_chat_settings({"model": "older", "reasoning_effort": "max"}),
                             {"model": "gpt-6-luna", "reasoning_effort": "max"})
            # Luna has no Ultra, so the chat inherits the add-on reasoning level.
            self.assertEqual(server.current_chat_settings({"model": "old-sol", "reasoning_effort": "ultra"}),
                             {"model": "gpt-6-luna", "reasoning_effort": None})
        untouched = {"model": "gpt-6-astra", "reasoning_effort": "ultra"}
        self.assertEqual(server.current_chat_settings(untouched), untouched)
        self.assertEqual(server.current_chat_settings(server.DEFAULT_CHAT_SETTINGS), server.DEFAULT_CHAT_SETTINGS)

    def test_minimal_add_on_reasoning_runs_medium_for_every_model(self):
        """The add-on's minimal reasoning level runs as medium, whichever model the add-on names."""
        for model in ("default", "gpt-6.1-sol", "gpt-5.5"):
            options = {"codex_model": model, "model_reasoning_effort": "minimal"}
            with self.subTest(model=model), patch.object(server, "read_options", return_value=options):
                task_id = self.create()
                self.assertEqual(server.state.tasks[task_id]["turns"][0]["execution_settings"]["reasoning_effort"], "medium")
                session = self.codex_session(task_id)
                self.assertEqual(session.turn_params["effort"], "medium")
                self.finish(task_id)

    def test_invalid_settings_are_rejected_without_mutation(self):
        """Invalid chat settings get HTTP 400 and neither create a task nor change or continue a saved chat."""
        invalid = [None, [], "high", {"model": []}, {"model": "invented"},
                   {"reasoning_effort": {}}, {"reasoning_effort": "minimal"},
                   {"model": "gpt-5.5", "reasoning_effort": {}}, {"model": "gpt-5.5", "reasoning_effort": "minimal"},
                   {"model": "gpt-5.6-luna", "reasoning_effort": "ultra"},
                   {"model": "gpt-6-luna", "reasoning_effort": "ultra"},
                   {"codex_sandbox": "danger-full-access"}]
        for settings in invalid:
            with self.subTest(settings=settings):
                self.assertEqual(self.post("/tasks", {"prompt": "Review", "chat_settings": settings}).status_code, 400)
        self.assertFalse(server.state.tasks)
        self.runner.assert_not_called()
        task_id = self.create()
        self.finish(task_id)
        before = copy.deepcopy(server.state.tasks[task_id])
        self.runner.reset_mock()
        for settings in invalid:
            self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": settings}).status_code, 400)
            self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next", "chat_settings": settings}).status_code, 400)
        self.assertEqual(server.state.tasks[task_id], before)
        self.runner.assert_not_called()

    def test_settings_auth_active_task_guard_and_catalog(self):
        """Settings need the token and a finished chat, and the catalog lists each offered model with its levels."""
        self.assertEqual(self.client.get("/chat-options").status_code, 401)
        self.assertEqual(self.client.post("/tasks/missing/settings", json={"chat_settings": {}}).status_code, 401)
        self.assertEqual(self.post("/tasks/missing/settings", {"chat_settings": {}}).status_code, 404)
        task_id = self.create()
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": {}}).status_code, 409)
        catalog = self.client.get("/chat-options", headers=self.headers).json
        self.assertEqual(len(catalog["models"]), 9)
        efforts = {model["id"]: model["efforts"] for model in catalog["models"]}
        self.assertEqual(efforts["gpt-6.1-sol"], ["low", "medium", "high", "xhigh", "max", "ultra"])
        self.assertEqual(efforts["gpt-6.1-terra"], ["low", "medium", "high", "xhigh", "max", "ultra"])
        self.assertEqual(efforts["gpt-6-sol"], ["low", "medium", "high", "xhigh", "max", "ultra"])
        self.assertEqual(efforts["gpt-6-luna"], ["low", "medium", "high", "xhigh", "max"])
        self.assertNotIn("HA_TOKEN", json.dumps(catalog))
        self.assertNotIn("gpt-5.5", efforts)
        for model in ("gpt-6-astra", "default"):
            with patch.object(server, "read_options", return_value={"codex_model": model, "model_reasoning_effort": "minimal"}):
                catalog = self.client.get("/chat-options", headers=self.headers).json
                self.assertEqual(catalog["defaults"]["reasoning_effort"], "medium")

    def new_chat_settings(self):
        """Return the settings the catalog offers a new chat in the page."""
        return self.client.get("/chat-options", headers=self.headers).json["new_chat_settings"]

    def test_new_chats_start_on_the_last_picker_choice(self):
        """A choice made in the picker, for a new chat or a saved one, is what the next new chat starts on."""
        (self.root / "data").mkdir()
        nothing = {"model": None, "reasoning_effort": None, "fast": None}
        self.assertEqual(self.new_chat_settings(), nothing)
        self.assertEqual(self.client.post("/chat-options/new-chat", json={"chat_settings": {}}).status_code, 401)
        luna = {"model": "gpt-6-luna", "reasoning_effort": "max", "fast": None}
        response = self.post("/chat-options/new-chat", {"chat_settings": luna})
        self.assertEqual((response.status_code, response.json["chat_settings"]), (200, luna))
        self.assertEqual(self.new_chat_settings(), luna)
        # Choosing for a chat that is not sent yet starts nothing.
        self.assertFalse(server.state.tasks)
        self.runner.assert_not_called()
        # A chat made by Home Assistant or the API with its own settings is not a picker choice.
        response = self.post("/tasks", {"prompt": "Review", "chat_settings": {"model": "gpt-6-astra", "reasoning_effort": "low"}})
        self.assertEqual(self.new_chat_settings(), luna)
        task_id = response.json["task_id"]
        self.finish(task_id)
        terra = {"model": "gpt-6.1-terra", "reasoning_effort": "high", "fast": None}
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": terra}).status_code, 200)
        self.assertEqual(self.new_chat_settings(), terra)
        # Changing only the permission mode is not a model choice.
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"permission_mode": "default"}).status_code, 200)
        self.assertEqual(self.new_chat_settings(), terra)
        # The reset button saves no selection, so new chats follow the add-on default again.
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": nothing}).status_code, 200)
        self.assertEqual(self.new_chat_settings(), nothing)

    def test_model_pin_and_model_option_win_over_the_last_choice(self):
        """While model_pin or the Model option sets the model, the catalog offers new chats no remembered choice."""
        (self.root / "data").mkdir()
        self.post("/chat-options/new-chat", {"chat_settings": {"model": "gpt-6-luna", "reasoning_effort": "max"}})
        for options in ({"model_pin": "gpt-6.1-sol"}, {"codex_model": "gpt-6-astra"},
                        {"model_choice": "gpt-6-astra"}):
            with self.subTest(options=options), patch.object(server, "read_options", return_value=options):
                self.assertIsNone(self.new_chat_settings())
        for options in ({"model_pin": "off"}, {"codex_model": "default"}, {"model_choice": "Account default"}):
            with self.subTest(options=options), patch.object(server, "read_options", return_value=options):
                self.assertEqual(self.new_chat_settings()["model"], "gpt-6-luna")
                self.assertEqual(self.new_chat_settings()["reasoning_effort"], "max")
        # The Reasoning effort option sets the level; the remembered model still applies.
        with patch.object(server, "read_options", return_value={"reasoning_effort_choice": "low"}):
            self.assertEqual(self.new_chat_settings(), {"model": "gpt-6-luna", "reasoning_effort": None, "fast": None})

    def test_last_choice_that_is_no_longer_offered(self):
        """A remembered model that is retired moves up, one that is gone or unreadable gives the default."""
        (self.root / "data").mkdir()
        path = self.root / "data" / server.LAST_CHAT_SETTINGS_NAME
        nothing = {"model": None, "reasoning_effort": None, "fast": None}
        cases = (
            ('{"model": "gpt-5.5", "reasoning_effort": "high"}', {"model": "gpt-6.2-sol", "reasoning_effort": "high", "fast": None}),
            ('{"model": "gpt-0-gone", "reasoning_effort": "high"}', nothing),
            # The model stays; a level it does not offer is dropped.
            ('{"model": "gpt-6-luna", "reasoning_effort": "ultra"}', {"model": "gpt-6-luna", "reasoning_effort": None, "fast": None}),
            ('{"model": null, "reasoning_effort": "turbo"}', nothing),
            ('{"model": null, "reasoning_effort": null, "fast": true}', {**nothing, "fast": True}),
            ('{"model": null, "reasoning_effort": null, "fast": "yes"}', nothing),
            ('["gpt-6-luna"]', nothing),
            ("{not json", nothing),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(self.new_chat_settings(), expected)

    def new_chat_mode(self):
        """Return the permission mode the catalog offers a new chat in the page."""
        return self.client.get("/chat-options", headers=self.headers).json["new_chat_permission_mode"]

    def test_new_chats_start_on_the_last_picked_mode(self):
        """A mode picked for a new chat or a saved one is kept beside the model; a message that carries one is no pick."""
        (self.root / "data").mkdir()
        self.assertEqual(self.new_chat_mode(), "default")
        luna = {"model": "gpt-6-luna", "reasoning_effort": "max", "fast": None}
        self.assertEqual(self.post("/chat-options/new-chat", {"chat_settings": luna}).status_code, 200)
        self.assertEqual(self.post("/chat-options/new-chat", {"permission_mode": "read-only"}).status_code, 200)
        self.assertEqual((self.new_chat_mode(), self.new_chat_settings()), ("read-only", luna))
        # The first message carries a mode, and so does each later one.
        response = self.post("/tasks", {"prompt": "Review", "permission_mode": "auto-review"})
        task_id = response.json["task_id"]
        self.finish(task_id)
        response = self.post(f"/tasks/{task_id}/continue", {"message": "Next", "permission_mode": "auto-review"})
        self.assertEqual(response.status_code, 200)
        self.finish(task_id)
        self.assertEqual(self.new_chat_mode(), "read-only")
        # A pick in a saved chat counts, and a model choice after it leaves the mode.
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"permission_mode": "auto-review"}).status_code, 200)
        self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": luna}).status_code, 200)
        self.assertEqual((self.new_chat_mode(), self.new_chat_settings()), ("auto-review", luna))
        # An option that sets the model does not hide the mode.
        with patch.object(server, "read_options", return_value={"model_pin": "gpt-6.1-sol"}):
            self.assertEqual((self.new_chat_mode(), self.new_chat_settings()), ("auto-review", None))

    def test_the_kept_mode_is_only_for_new_chats_in_the_page(self):
        """A caller that sends no mode and a schedule both keep the default mode."""
        (self.root / "data").mkdir()
        self.assertEqual(self.post("/chat-options/new-chat", {"permission_mode": "auto-review"}).status_code, 200)
        default = server.protected_policy.mode_settings(server.protected_policy.DEFAULT_MODE)
        task_id = self.create()
        self.assertEqual(server.task_mode_settings(task_id), default)
        self.finish(task_id)
        worker = server.schedule_service.worker
        with (patch.object(worker, "read_options", return_value=dict(server.state.default_options)),
              patch.object(worker, "start_background_task")):
            server.schedule_service.runner.submit("scheduled-mode", "Check", "default", "Morning check", "c" * 32)
        self.assertEqual(server.state.tasks["scheduled-mode"]["permission_mode"], server.protected_policy.DEFAULT_MODE)
        self.assertEqual(server.task_mode_settings("scheduled-mode"), default)

    def test_a_damaged_kept_mode_gives_ask_for_approval(self):
        """An unknown mode, Full access, a wrong type or an unreadable file never reaches a new chat."""
        (self.root / "data").mkdir()
        path = self.root / "data" / server.LAST_CHAT_SETTINGS_NAME
        for text in ('{"permission_mode": "invented-mode"}', '{"permission_mode": "full-access"}',
                     '{"permission_mode": ["read-only"]}', '{"permission_mode": null}', '{"model": null}',
                     '["read-only"]', "{not json"):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(self.new_chat_mode(), "default")
        # The next pick repairs the file.
        self.assertEqual(self.post("/chat-options/new-chat", {"permission_mode": "read-only"}).status_code, 200)
        self.assertEqual(self.new_chat_mode(), "read-only")

    def test_a_choice_that_cannot_be_kept(self):
        """A bad choice is refused; when the file cannot be written, a saved chat still keeps its choice."""
        self.assertEqual(self.post("/chat-options/new-chat", {}).status_code, 400)
        response = self.post("/chat-options/new-chat", {"chat_settings": {"model": "gpt-0-gone"}})
        self.assertEqual(response.status_code, 400)
        # No data folder: the choice for new chats cannot be written.
        response = self.post("/chat-options/new-chat", {"chat_settings": {"model": "gpt-6-luna"}})
        self.assertEqual(response.status_code, 500)
        task_id = self.create()
        self.finish(task_id)
        luna = {"model": "gpt-6-luna", "reasoning_effort": "max", "fast": None}
        response = self.post(f"/tasks/{task_id}/settings", {"chat_settings": luna})
        self.assertEqual((response.status_code, server.state.tasks[task_id]["chat_settings"]), (200, luna))
        self.assertEqual(self.new_chat_settings(), {"model": None, "reasoning_effort": None, "fast": None})


class CorrectionTests(unittest.TestCase):
    """A correction of one message: a new message that refers to it, sent through the delivery path the chat offers,
    with the reference carried through the queue and the history, one accepted correction per action, and Cancel
    changing nothing."""

    def setUp(self):
        """The conversation case's storage, with the waiting queue in a temp file of its own."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.stack.enter_context(patch.object(server.paths, "data_root", self.root / "data"))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        self.stack.enter_context(patch.object(server.state, "message_queue", []))
        self.stack.enter_context(patch.object(server.state, "approval_sessions", {}))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.runner = self.stack.enter_context(patch.object(server, "start_background_task"))
        server.load_message_queue()
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.paths.codex_home / "sessions" / "2026" / "09" / "20"
        session_dir.mkdir(parents=True)
        (session_dir / f"rollout-2026-09-20T01-00-00-{self.session_id}.jsonl").write_text('{}\n')

    def post(self, path, body):
        """POST a JSON body to the worker API with the test token."""
        return self.client.post(path, json=body, headers=self.headers)

    def create(self, message="Review my automation"):
        """Create a queued task through the API and return its id."""
        response = self.post("/tasks", {"prompt": message})
        self.assertEqual(response.status_code, 200)
        return response.json["task_id"]

    def finish(self, task_id, status="completed", summary="First answer"):
        """End the current exchange with the saved session and release the task runner."""
        server.update_task(task_id, status=status, session_id=self.session_id, summary=summary,
                           completed_at=server.utc_now())
        server.state.active_task_runners.discard(task_id)

    def running(self, task_id):
        """Hold the chat as running, so a message to it must wait or join the turn that runs."""
        self.finish(task_id)
        server.update_task(task_id, status="running")

    def stored_queue(self):
        """Return the waiting queue as the stored file holds it."""
        return json.loads(self.root.joinpath("queue.json").read_text(encoding="utf-8"))

    class SteerStub:
        """The running exchange's session as far as a steer sees it: it answers each added text as accepted."""

        owns_connection = True

        def __init__(self):
            self.replies = []

        def close(self):
            pass

        def steer(self, text):
            self.replies.append(text)
            return {"turn": {"id": "codex-turn"}}

    def test_correction_cases(self):
        """Like cases in one table, each on a chat of its own: the correction below the original, one accepted per
        action, Cancel, a stale turn, the rejections, and the reference through the queue, the steer and the history."""
        correction = "Please use the kitchen light instead."

        def follow_up():
            """An idle chat takes the correction as a normal follow-up, once per action, and the history keeps it."""
            task_id = self.create()
            self.finish(task_id)
            original = copy.deepcopy(server.state.tasks[task_id]["turns"][0])
            response = self.post(f"/tasks/{task_id}/continue",
                                 {"message": correction, "corrects_turn_id": original["turn_id"],
                                  "correction_id": "act-follow"})
            self.assertEqual(response.status_code, 200)
            sent = correction_input([original], original["turn_id"], correction)
            self.assertIn("correction of my earlier message", sent)
            self.assertIn("Review my automation", sent)
            self.runner.assert_called_with(task_id, "Review my automation", session_id=self.session_id, reply=sent)
            turns = server.state.tasks[task_id]["turns"]
            self.assertEqual(len(turns), 2, "the correction is a new message below the original")
            self.assertEqual(turns[0], original, "the original message stays in the chat, unchanged")
            self.assertEqual(turns[1]["corrects_turn_id"], original["turn_id"], "the correction refers to it")
            # One accepted correction per action: a repeated action id gives the turn it already made.
            again = self.post(f"/tasks/{task_id}/continue",
                              {"message": correction, "corrects_turn_id": original["turn_id"],
                               "correction_id": "act-follow"})
            self.assertEqual((again.status_code, again.json["recorded"], again.json["turn_id"]),
                             (200, True, turns[1]["turn_id"]))
            self.assertEqual(len(server.state.tasks[task_id]["turns"]), 2, "nothing is sent a second time")
            # The reference carries through the history: a restart reads it back from the saved chat.
            server.state.tasks.clear()
            server.load_task_index()
            task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
            self.assertEqual([turn["message"] for turn in task["turns"]],
                             ["Review my automation", correction])
            self.assertEqual(task["turns"][1]["corrects_turn_id"], original["turn_id"])

        def queued():
            """A correction queued behind a running answer keeps its mark and reference; Cancel changes nothing."""
            task_id = self.create()
            self.running(task_id)
            original = copy.deepcopy(server.state.tasks[task_id]["turns"][0])
            response = self.post(f"/tasks/{task_id}/continue",
                                 {"message": correction, "corrects_turn_id": original["turn_id"],
                                  "correction_id": "act-queue", "queue": True})
            self.assertEqual((response.status_code, response.json["status"]),
                             (202, worker_constants.IN_QUEUE_STATUS))
            entry = server.state.message_queue[0]
            self.assertEqual(entry["corrects_turn_id"], original["turn_id"], "the queue entry carries the reference")
            self.assertEqual(entry["correction_id"], "act-queue")
            # The stored queue keeps the reference, and a restart reads it back.
            self.assertEqual(self.stored_queue()[0]["corrects_turn_id"], original["turn_id"])
            server.state.message_queue.clear()
            server.load_message_queue()
            self.assertEqual(server.state.message_queue[0]["corrects_turn_id"], original["turn_id"])
            # One accepted correction per action: a repeated action id gives the queue entry it already made.
            again = self.post(f"/tasks/{task_id}/continue",
                              {"message": correction, "corrects_turn_id": original["turn_id"],
                               "correction_id": "act-queue", "queue": True})
            self.assertEqual((again.status_code, again.json["recorded"], again.json["queue_id"]),
                             (200, True, entry["queue_id"]))
            self.assertEqual(len(server.state.message_queue), 1, "nothing waits a second time")
            # Cancel: the queued correction goes, and nothing else changes.
            removed = self.client.delete(f"/queue/{entry['queue_id']}", headers=self.headers)
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(server.state.message_queue, [])
            self.assertEqual(self.stored_queue(), [])
            self.assertEqual(server.state.tasks[task_id]["turns"], [original], "Cancel changes nothing")

        def queued_start():
            """A queued correction starts once its chat is free, and the turn it starts carries the reference."""
            task_id = self.create()
            self.running(task_id)
            original = server.state.tasks[task_id]["turns"][0]
            response = self.post(f"/tasks/{task_id}/continue",
                                 {"message": correction, "corrects_turn_id": original["turn_id"],
                                  "correction_id": "act-start", "queue": True})
            self.assertEqual(response.status_code, 202)
            self.finish(task_id, summary="Second answer")
            server.start_next_queued()
            turns = server.state.tasks[task_id]["turns"]
            self.assertEqual(len(turns), 2, "the queued correction started once")
            self.assertEqual(turns[1]["message"], correction)
            self.assertEqual(turns[1]["corrects_turn_id"], original["turn_id"], "the turn carries the reference")
            self.assertEqual(turns[1]["correction_id"], "act-start")
            self.assertEqual(server.state.message_queue, [], "the queue is empty after it started")
            self.runner.assert_called_with(task_id, "Review my automation", session_id=self.session_id,
                                           reply=correction_input(turns, original["turn_id"], correction))

        def stale_turn():
            """The source turn is validated in the chat the request selected: another chat's turn is stale too."""
            task_id = self.create()
            self.finish(task_id)
            other = self.create("Check the kitchen sensor")
            self.finish(other)
            before = len(server.state.tasks[task_id]["turns"])
            for stale in ("f" * 32, server.state.tasks[other]["turns"][0]["turn_id"]):
                response = self.post(f"/tasks/{task_id}/continue",
                                     {"message": correction, "corrects_turn_id": stale})
                self.assertEqual((response.status_code, response.json["error"]), (409, CORRECTION_STALE_TURN))
            self.assertEqual(len(server.state.tasks[task_id]["turns"]), before, "a stale turn sends nothing")

        def rejections():
            """A correction is plain text: no copied command, no answer to a question, and ids of its own shape."""
            task_id = self.create()
            self.finish(task_id)
            original = server.state.tasks[task_id]["turns"][0]["turn_id"]
            cases = (
                ({"message": correction, "corrects_turn_id": ""}, "corrects_turn_id must be the id"),
                ({"message": "/compact", "command": "compact", "corrects_turn_id": original},
                 "A correction is sent as text; it cannot run a command."),
                ({"message": correction, "choice": 0, "turn_id": "a" * 32, "corrects_turn_id": original},
                 "A correction is a new message; it cannot answer a question."),
                ({"message": correction, "corrects_turn_id": original, "correction_id": 5},
                 "correction_id must be text"),
            )
            for body, error in cases:
                with self.subTest(body=body):
                    response = self.post(f"/tasks/{task_id}/continue", body)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(error, response.json["error"])
            self.assertEqual(len(server.state.tasks[task_id]["turns"]), 1, "a rejected correction sends nothing")

        def steered():
            """While the chat runs, the correction can join the running turn; its reference stays on the record."""
            task_id = self.create()
            self.running(task_id)
            task = server.state.tasks[task_id]
            original = task["turns"][0]["turn_id"]
            session = self.SteerStub()
            server.state.approval_sessions[task_id] = session
            body = {"turn_id": task["current_turn_id"], "submission_id": "sub-1", "text": correction,
                    "corrects_turn_id": original}
            response = self.post(f"/tasks/{task_id}/steer", body)
            self.assertEqual((response.status_code, response.json["state"]),
                             (200, "delivered to the running turn"))
            sent = correction_input(task["turns"], original, correction)
            self.assertEqual(session.replies, [sent], "the text joined the running turn")
            record, = task_store.steer_records(task["turns"][0])
            self.assertEqual(record["corrects_turn_id"], original, "the delivery record keeps the reference")
            # One accepted correction per action: a repeated submission gives its outcome back, once.
            again = self.post(f"/tasks/{task_id}/steer", body)
            self.assertEqual((again.status_code, again.json["submission_id"]), (200, "sub-1"))
            self.assertEqual(session.replies, [sent], "nothing is delivered a second time")
            # A stale turn is refused, and the session hears nothing of it.
            stale = self.post(f"/tasks/{task_id}/steer", {**body, "submission_id": "sub-2",
                                                          "corrects_turn_id": "f" * 32})
            self.assertEqual((stale.status_code, stale.json["error"]), (409, CORRECTION_STALE_TURN))
            self.assertEqual(session.replies, [sent])
            # A queued correction promoted with Send now keeps its reference.
            queued_id = self.post(f"/tasks/{task_id}/continue",
                                  {"message": correction, "corrects_turn_id": original, "queue": True}).json["queue_id"]
            promoted = self.post(f"/tasks/{task_id}/steer", {"turn_id": task["current_turn_id"],
                                 "submission_id": "sub-3", "queue_id": queued_id, "revision": 0})
            self.assertEqual(promoted.status_code, 200)
            self.assertEqual(task_store.steer_records(task["turns"][0])[-1]["corrects_turn_id"], original)

        for case in (follow_up, queued, queued_start, stale_turn, rejections, steered):
            with self.subTest(case=case.__name__):
                try:
                    case()
                finally:
                    # Each case is its own chat: clear what the case left, so the next case starts clean.
                    server.state.tasks.clear()
                    server.store.active_runners.clear()
                    server.state.message_queue.clear()
                    server.state.approval_sessions.clear()


class CorrectionPageLinesTests(unittest.TestCase):
    """The correction draft's storage in the page scripts, pinned as text.

    Nothing in a Python run executes the page, so the scripts are read as text, as the other page tests do
    (chat_scripts, and the file links' PageLinesTests in test_chat_files.py). Taking a statement out, or turning
    its condition around, turns this test red; the browser check tests/browser_smoke.cjs (checkCorrection) shows
    the lines in a real page: the draft is kept on a chat switch and on a reload, and the message box draft is
    never read or changed by a correction.
    """

    def setUp(self):
        self.core = chat_script("chat-core.js")
        self.compose = chat_script("chat-compose.js")
        self.thread = chat_script("chat-thread.js")

    def test_the_correction_draft_is_kept_per_chat(self):
        cases = (
            # The storage key, shared by the reader and the keeper: a correction draft lives under its own name,
            # apart from the message box drafts, which a correction never reads or changes.
            (self.core, "the storage key", 'const CORRECTION_PREFIX = "codex-correction:";'),
            # The reader: taken out, the opener and the chat switch call a name that is gone.
            (self.core, "the reader", "function readCorrection(id) {"),
            # The reader's guard: a chat that is not open has no draft; turned around, an open chat reads nothing.
            (self.core, "the reader's guard", "if (!id) return null;"),
            # The reader's parse: the draft comes back from storage under the key, or the read starts from nothing.
            (self.core, "the reader's parse",
             'const parsed = JSON.parse(sessionStorage.getItem(CORRECTION_PREFIX + id) || "null");'),
            # The shape check: a record of another shape is not a correction draft, and reads as none.
            (self.core, "the shape check",
             'if (parsed && typeof parsed === "object" && typeof parsed.turn_id === "string"'),
            # The keeper: taken out, an accepted or cancelled draft is never cleared, and a refusal cannot be kept.
            (self.core, "the keeper", "function saveCorrection(id, record) {"),
            # The keeper's write: an empty text is kept as it is, so an error does not lose the draft.
            (self.core, "the keeper's write",
             "if (record) sessionStorage.setItem(CORRECTION_PREFIX + id, JSON.stringify(record));"),
            # The opener reuses the stored draft of the same message; another message starts on its own text.
            (self.compose, "the opener's reuse", "state.correction = kept && kept.turn_id === turnId"),
            # The chat switch restores the chat's own draft; another chat's stays out of the panel.
            (self.compose, "the switch's restore", "if (kept) state.correction = { chatId: state.id, ...kept };"),
            # An accepted correction clears its draft; the message box draft beside it is never touched.
            (self.compose, "the clear on acceptance", "saveCorrection(id, null);"),
            # The redraw calls the keeper: taken out, an open draft keeps the choice of the turn that changed, and
            # the browser check's fresh-choice wait times out.
            (self.thread, "the redraw's call",
             "  // The open correction draft reads its choice from the chat at every draw: a changed turn asks for a fresh one.\n"
             "  renderCorrection();"),
        )
        for script, what, line in cases:
            with self.subTest(what):
                self.assertIn(line, script)


if __name__ == "__main__":
    unittest.main()
