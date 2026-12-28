"""Conversation persistence and continuation API regressions."""
from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app_server_fixture import StubAppServer
from chat_scripts import CHAT_SCRIPTS, chat_script, chat_source
from test_server import server
from chat_stores import own_runners


class ConversationTests(unittest.TestCase):
    """Saved chats: continuing, model settings, listing, pinning, renaming, deleting, and the chat page."""

    def setUp(self):
        """Isolate task storage and CODEX_HOME in a temp directory, save a Codex session, and mock the task runner."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.tasks, clear=True))
        self.stack.enter_context(patch.object(server, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server, "TASK_STATE_FILE", self.root / "index.json"))
        self.stack.enter_context(patch.object(server, "CODEX_HOME", self.root / "codex"))
        # Listing chats reads the schedule store under DATA_ROOT; keep it off the real /data.
        self.stack.enter_context(patch.object(server, "DATA_ROOT", self.root / "data"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.runner = self.stack.enter_context(patch.object(server, "start_background_task"))
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}
        self.session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        session_dir = server.CODEX_HOME / "sessions" / "2026" / "09" / "20"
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
        server.active_task_runners.discard(task_id)

    def test_continue_preserves_exchanges_and_survives_restart(self):
        """Continuing a chat adds an exchange, leaves the earlier one unchanged, and the history survives a restart."""
        task_id = self.create()
        self.finish(task_id)
        original = copy.deepcopy(server.tasks[task_id]["turns"][0])
        response = self.post(f"/tasks/{task_id}/continue", {"message": "Apply that suggestion"})
        self.assertEqual(response.status_code, 200)
        self.runner.assert_called_with(task_id, "Review my automation", session_id=self.session_id, reply="Apply that suggestion")
        self.assertEqual(server.tasks[task_id]["turns"][0], original)
        self.assertEqual(server.tasks[task_id]["summary"], "")
        self.finish(task_id, summary="Second answer")
        server.tasks.clear()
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
                    server.tasks[task_id]["cancellation_requested"] = True
                response = self.post(f"/tasks/{task_id}/continue", {"message": "Continue"})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(server.tasks[task_id]["cancellation_requested"])
                self.assertEqual(server.tasks[task_id]["status"], "queued")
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
        first = copy.deepcopy(server.tasks[task_id]["turns"][0])
        settings = {"model": "gpt-5.6-luna", "reasoning_effort": "max"}
        with patch.object(server, "utc_now", return_value="2027-01-01T00:00:00+00:00"):
            response = self.post(f"/tasks/{task_id}/settings", {"chat_settings": settings})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.tasks[task_id]["turns"][0], first)
        server.tasks.clear()
        server.load_task_index()
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(task["chat_settings"], {**settings, "fast": None})
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
        session = self.codex_session(task_id, self.session_id)
        self.assertEqual(session.thread_params["model"], "gpt-5.6-luna")
        self.assertEqual(session.turn_params["effort"], "max")
        self.assertEqual(session.thread_params["threadId"], self.session_id)
        self.assertEqual(server.tasks[task_id]["turns"][0], first)

    def test_settings_inherit_defaults_without_leaking_between_chats(self):
        """A chat with no selection of its own follows the add-on options, and chats never share a selection."""
        options = {"codex_model": "gpt-6.2-sol", "model_reasoning_effort": "high"}
        with patch.object(server, "read_options", return_value=options):
            task_id = self.create()
            self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"],
                             {"model": "gpt-6.2-sol", "reasoning_effort": "high", "fast": False})
            # An option edit after queuing must not change the queued run.
            options["codex_model"] = "gpt-6.1-terra"
            session = self.codex_session(task_id)
            self.assertEqual(session.thread_params["model"], "gpt-6.2-sol")
            self.finish(task_id)
            self.post(f"/tasks/{task_id}/settings", {"chat_settings": {"model": "gpt-6-astra", "reasoning_effort": "max"}})
            other = self.create("Separate chat")
            self.assertEqual(server.tasks[other]["chat_settings"], server.DEFAULT_CHAT_SETTINGS)
            self.assertEqual(server.tasks[other]["turns"][0]["execution_settings"]["model"], "gpt-6.1-terra")
            self.finish(other)
            response = self.post(f"/tasks/{task_id}/continue", {"message": "Reset", "chat_settings": {"model": None, "reasoning_effort": None}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(server.tasks[task_id]["turns"][-1]["execution_settings"],
                             {"model": "gpt-6.1-terra", "reasoning_effort": "high", "fast": False})
            self.assertEqual(options, {"codex_model": "gpt-6.1-terra", "model_reasoning_effort": "high"})

    def test_retired_model_continues_on_the_next_model_up(self):
        """A chat or add-on option still set to a retired model runs on the next model up instead of failing."""
        task_id = self.create()
        self.finish(task_id)
        server.tasks[task_id]["chat_settings"] = {"model": "gpt-5.5", "reasoning_effort": "xhigh"}
        bumped = {"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"}
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(task["chat_settings"], bumped)
        # Home Assistant actions continue a chat without sending its settings.
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
        self.assertEqual(server.tasks[task_id]["turns"][-1]["execution_settings"], {**bumped, "fast": False})
        self.assertEqual(server.tasks[task_id]["chat_settings"], {**bumped, "fast": None})
        session = self.codex_session(task_id, self.session_id)
        self.assertEqual(session.thread_params["model"], "gpt-6.2-sol")
        self.finish(task_id)
        # A page that was open during the update still sends the old model.
        response = self.post(f"/tasks/{task_id}/continue", {"message": "Again", "chat_settings": {"model": "gpt-5.5"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.tasks[task_id]["turns"][-1]["execution_settings"]["model"], "gpt-6.2-sol")
        self.finish(task_id)
        # The add-on option keeps accepting the old model, and new chats run on the next one up.
        with patch.object(server, "read_options", return_value={"codex_model": "gpt-5.5", "model_reasoning_effort": "high"}):
            other = self.create("Separate chat")
            self.assertEqual(server.tasks[other]["turns"][0]["execution_settings"],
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
                    self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"], expected)
                    self.finish(task_id)
            with self.subTest(retired=retired, saved_as="chat"):
                server.tasks[task_id]["chat_settings"] = {"model": retired, "reasoning_effort": None}
                self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
                self.assertEqual(server.tasks[task_id]["turns"][-1]["execution_settings"], expected)
                self.finish(task_id)
            with self.subTest(retired=retired, saved_as="remembered choice"):
                remembered.write_text(json.dumps({"model": retired}), encoding="utf-8")
                response = self.post("/tasks", {"prompt": "Review", "chat_settings": self.new_chat_settings()})
                self.assertEqual(response.status_code, 200)
                new_chat = response.json["task_id"]
                self.assertEqual(server.tasks[new_chat]["turns"][0]["execution_settings"], expected)
                self.finish(new_chat)
            worker = server.schedule_service.worker
            with (self.subTest(retired=retired, saved_as="schedule"),
                  patch.object(worker, "read_options", return_value=dict(server.DEFAULT_OPTIONS)),
                  patch.object(worker, "start_background_task")):
                run_id = f"scheduled-{retired}"
                server.schedule_service.runner.submit(run_id, "Check", "default", "Morning check", "c" * 32, model=retired)
                self.assertEqual(server.tasks[run_id]["turns"][0]["execution_settings"], expected)
                self.finish(run_id)

    def test_a_retired_model_pin_still_runs_the_chats_saved_on_it(self):
        """The pin stays as typed; a chat on that same model runs on it with its level and Fast choice."""
        for pin in ("gpt-5.6-sol", "gpt-5.6-terra"):
            saved = {"model": pin, "reasoning_effort": "max", "fast": True}
            with self.subTest(pin=pin), patch.object(server, "read_options", return_value={"model_pin": pin}):
                task_id = self.create()
                self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"]["model"], pin)
                self.finish(task_id)
                server.tasks[task_id]["chat_settings"] = saved
                self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next"}).status_code, 200)
                self.assertEqual(server.tasks[task_id]["turns"][-1]["execution_settings"], saved)
                self.finish(task_id)
                # Any other model is still refused.
                refused = self.post(f"/tasks/{task_id}/continue",
                                    {"message": "Next", "chat_settings": {"model": "gpt-6-astra"}})
                self.assertEqual(refused.status_code, 400)

    def test_retired_models_follow_the_chain_and_drop_an_unsupported_level(self):
        """A retired model resolves through the whole chain, and a reasoning level its replacement lacks is dropped."""
        with patch.dict(server.RETIRED_MODELS, {"older": "old-sol", "old-sol": "gpt-6-luna"}):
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
                self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"]["reasoning_effort"], "medium")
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
        self.assertFalse(server.tasks)
        self.runner.assert_not_called()
        task_id = self.create()
        self.finish(task_id)
        before = copy.deepcopy(server.tasks[task_id])
        self.runner.reset_mock()
        for settings in invalid:
            self.assertEqual(self.post(f"/tasks/{task_id}/settings", {"chat_settings": settings}).status_code, 400)
            self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Next", "chat_settings": settings}).status_code, 400)
        self.assertEqual(server.tasks[task_id], before)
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
        self.assertFalse(server.tasks)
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
        with (patch.object(worker, "read_options", return_value=dict(server.DEFAULT_OPTIONS)),
              patch.object(worker, "start_background_task")):
            server.schedule_service.runner.submit("scheduled-mode", "Check", "default", "Morning check", "c" * 32)
        self.assertEqual(server.tasks["scheduled-mode"]["permission_mode"], server.protected_policy.DEFAULT_MODE)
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
        self.assertEqual((response.status_code, server.tasks[task_id]["chat_settings"]), (200, luna))
        self.assertEqual(self.new_chat_settings(), {"model": None, "reasoning_effort": None, "fast": None})

    def test_chats_without_a_model_are_named_after_the_one_they_run_on(self):
        """The catalog names the model that chats without a selection run on, and they get that model's levels."""
        levels = ["low", "medium", "high", "xhigh", "max", "ultra"]
        # The add-on leaves the choice to Codex: the bundled CLI's pick, until the live list marks a default.
        catalog = self.client.get("/chat-options", headers=self.headers).json
        self.assertEqual(catalog["defaults"]["model"], "default")
        self.assertEqual(catalog["default_model"], server.CLI_DEFAULT_MODEL)
        self.assertEqual(catalog["default_efforts"], levels)
        # A model the worker has no entry for gets the common levels.
        # gpt-6-luna runs on Fast by default (the built-in list); the worker knows nothing of gpt-7-nova's tiers.
        for model, highest, fast in (("gpt-6-luna", "max", True), ("gpt-7-nova", "xhigh", None)):
            with self.subTest(model=model), patch.object(server, "codex_default_model", return_value=model):
                catalog = self.client.get("/chat-options", headers=self.headers).json
                self.assertEqual(catalog["default_model"], model)
                self.assertEqual(catalog["default_efforts"], levels[:levels.index(highest) + 1])
                # A level that model lacks runs Medium, as the chat shows, and stays saved for a model that has it.
                response = self.post("/tasks", {"prompt": "Review", "chat_settings": {"reasoning_effort": "ultra"}})
                self.assertEqual(response.status_code, 200)
                task_id = response.json["task_id"]
                self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"]["reasoning_effort"], "medium")
                self.assertEqual(server.tasks[task_id]["chat_settings"]["reasoning_effort"], "ultra")
                self.finish(task_id)
                # The reasoning levels are that model's, and the run still names no model.
                response = self.post("/tasks", {"prompt": "Review", "chat_settings": {"reasoning_effort": highest}})
                self.assertEqual(response.status_code, 200)
                task_id = response.json["task_id"]
                self.assertEqual(server.tasks[task_id]["turns"][0]["execution_settings"],
                                 {"model": "default", "reasoning_effort": highest, "fast": fast})
                self.assertNotIn("model", self.codex_session(task_id).thread_params)
                self.finish(task_id)
        # A model named in the add-on options is the one, whatever the CLI would pick.
        with (patch.object(server, "read_options", return_value={"codex_model": "gpt-6-sol"}),
              patch.object(server, "codex_default_model", return_value="gpt-6-luna")):
            catalog = self.client.get("/chat-options", headers=self.headers).json
            self.assertEqual(catalog["default_model"], "gpt-6-sol")
            self.assertEqual(catalog["default_efforts"], levels)
            self.assertEqual(self.post("/tasks", {"prompt": "Review", "chat_settings": {"reasoning_effort": "ultra"}}).status_code, 200)

    def test_failed_settings_write_keeps_previous_selection(self):
        """When saving chat settings fails, the worker returns HTTP 500 and keeps the previous selection."""
        task_id = self.create()
        self.finish(task_id)
        before = copy.deepcopy(server.tasks[task_id])
        with patch.object(server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
            response = self.post(f"/tasks/{task_id}/settings", {"chat_settings": {"model": "gpt-6-astra"}})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(server.tasks[task_id], before)

    def test_log_is_served_only_for_a_saved_task(self):
        """The log route returns a saved task's Codex log, and nothing for the sign-in log or any other folder."""
        task_id = self.create()
        # A task without a log yet gets an empty answer.
        self.assertEqual(self.client.get(f"/tasks/{task_id}/log", headers=self.headers).text, "")
        server.write_task_log(task_id, "stdout", "first step")
        response = self.client.get(f"/tasks/{task_id}/log", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("stdout: first step", response.text)
        # The sign-in output is logged in the task folder under "auth", which is not a task.
        server.write_task_log("auth", "codex-login", "sign-in output")
        (self.root / "codex.log").write_text("outside the task folder")
        for name in ("auth", "missing", "..", "%2e%2e"):
            with self.subTest(name=name):
                response = self.client.get(f"/tasks/{name}/log", headers=self.headers)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("sign-in output", response.text)
                self.assertNotIn("outside the task folder", response.text)
        self.assertEqual(self.client.get(f"/tasks/{task_id}/log").status_code, 401)

    def test_missing_worker_token_is_reported_as_such(self):
        """Without a worker token every API route answers 503 and names the token, not the add-on options."""
        with patch.object(server, "api_token", return_value=""):
            response = self.client.get("/chat-options", headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["error"], "worker API token is not available")

    def test_legacy_reply_remains_waiting_only(self):
        """The legacy reply endpoint accepts a reply only while the task is waiting for input."""
        task_id = self.create()
        self.finish(task_id)
        self.assertEqual(self.post(f"/tasks/{task_id}/reply", {"reply": "More"}).status_code, 409)
        self.finish(task_id, "waiting_for_input")
        self.assertEqual(self.post(f"/tasks/{task_id}/reply", {"reply": "More"}).status_code, 200)

    def test_missing_session_never_starts_fresh_or_changes_history(self):
        """A chat whose Codex session is gone is not continued: no run starts and its history is unchanged."""
        task_id = self.create()
        self.finish(task_id)
        self.session_file.unlink()
        before = copy.deepcopy(server.tasks[task_id])
        self.runner.reset_mock()
        response = self.post(f"/tasks/{task_id}/continue", {"message": "More"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("unavailable", response.json["error"])
        self.assertEqual(server.tasks[task_id], before)
        self.runner.assert_not_called()

    def test_active_task_and_duplicate_continue_are_rejected(self):
        """Continuing is refused while this or another task is active, so a duplicate message adds no exchange."""
        task_id = self.create()
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "More"}).status_code, 409)
        self.finish(task_id)
        other = self.create("Another request")
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "More"}).status_code, 409)
        self.finish(other)
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "More"}).status_code, 200)
        self.assertEqual(self.post(f"/tasks/{task_id}/continue", {"message": "Duplicate"}).status_code, 409)
        self.assertEqual(len(server.tasks[task_id]["turns"]), 2)

    def test_recent_summary_pagination_and_status_filters(self):
        """The task list pages by recent activity, gives summaries without the history, and filters by status."""
        ids = []
        for index in range(3):
            task_id = self.create(f"Prompt {index}")
            self.finish(task_id)
            server.tasks[task_id]["updated_at"] = f"2026-09-2{index}T12:00:00+00:00"
            ids.append(task_id)
        page = self.client.get("/tasks?summary=true&order=updated_desc&limit=2", headers=self.headers).json
        self.assertEqual([item["task_id"] for item in page["tasks"]], ids[::-1][:2])
        self.assertEqual(page["next_offset"], 2)
        self.assertEqual(page["total"], 3)
        self.assertNotIn("turns", page["tasks"][0])
        self.assertNotIn("prompt", page["tasks"][0])
        page2 = self.client.get("/tasks?order=updated_desc&limit=2&offset=2", headers=self.headers).json
        self.assertEqual(page2["tasks"][0]["task_id"], ids[0])
        self.assertIsNone(page2["next_offset"])
        empty = self.client.get("/tasks?status=failed", headers=self.headers).json
        self.assertEqual(empty["tasks"], [])
        full = self.client.get("/tasks", headers=self.headers).json
        self.assertEqual(len(full["tasks"]), 3)
        self.assertIn("prompt", full["tasks"][0])

    def test_invalid_filters_and_message_bodies(self):
        """Bad list filters and malformed message bodies get HTTP 400, and requests without the token get 401."""
        for query in ("limit=0", "limit=501", "offset=-1", "limit=no", "status=no", "order=no"):
            self.assertEqual(self.client.get("/tasks?" + query, headers=self.headers).status_code, 400)
        for body in ([], {"prompt": []}, {"prompt": " "}):
            self.assertEqual(self.post("/tasks", body).status_code, 400)
        for body in ([], {"message": {}}, {"message": " "}):
            self.assertEqual(self.post("/tasks/missing/continue", body).status_code, 400)
        self.assertEqual(self.client.get("/tasks").status_code, 401)
        self.assertEqual(self.client.post("/tasks/missing/continue", json={"message": "test"}).status_code, 401)

    def test_legacy_history_is_honest_and_retained_when_continuing(self):
        """A chat from before conversation history gets no invented answers and stays incomplete when continued."""
        server.tasks["old"] = {"task_id": "old", "prompt": "Original", "status": "completed", "session_id": self.session_id,
                               "summary": "Latest only", "reply_history": [{"at": "2026-09-19", "reply": "Follow-up"}]}
        data = self.client.get("/tasks/old", headers=self.headers).json["task"]
        self.assertTrue(data["history_incomplete"])
        self.assertNotIn("summary", data["turns"][0])
        self.assertEqual(data["turns"][1]["summary"], "Latest only")
        self.assertEqual(self.post("/tasks/old/continue", {"message": "Next"}).status_code, 200)
        self.assertTrue(server.tasks["old"]["history_incomplete"])
        self.assertEqual(len(server.tasks["old"]["turns"]), 3)

    def test_restart_marks_current_exchange_failed(self):
        """A worker restart marks an active task and its current exchange as failed and says why in summary and error."""
        task_id = self.create()
        server.tasks.clear()
        server.active_task_runners.clear()
        server.load_task_index()
        self.assertEqual(server.tasks[task_id]["status"], "failed")
        self.assertEqual(server.tasks[task_id]["turns"][0]["status"], "failed")
        self.assertIn("restarted", server.tasks[task_id]["turns"][0]["summary"])
        self.assertIn("restarted", server.tasks[task_id]["error"])
        self.assertIn("restarted", server.tasks[task_id]["turns"][0]["error"])

    def test_cancellation_updates_only_current_exchange(self):
        """Cancelling a continued chat marks only the current exchange as cancelled."""
        task_id = self.create()
        self.finish(task_id)
        self.post(f"/tasks/{task_id}/continue", {"message": "More"})
        accepted, _, _ = server.request_task_cancellation(task_id)
        self.assertTrue(accepted)
        self.assertEqual(server.tasks[task_id]["turns"][0]["status"], "completed")
        self.assertEqual(server.tasks[task_id]["turns"][1]["status"], "cancelled")

    def test_followup_prompt_does_not_reissue_original_request(self):
        """The text of a follow-up message is that message only, not the chat's original request."""
        self.assertEqual(server.page_message("ORIGINAL_REQUEST", reply="CURRENT_MESSAGE"), "CURRENT_MESSAGE")

    def test_runs_keep_separate_artifacts(self):
        """Each exchange keeps Codex's output in its own folder; the list of changes is empty."""
        task_id = self.create()
        output_dirs = []

        def codex(*_args, **_kwargs):
            output_dirs.append(server.get_run_dir(task_id))
            return StubAppServer(self.session_id, {"status": "completed", "summary": "Saved response"})

        with (
            patch.object(server, "CONFIG_ROOT", self.root),
            patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}),
            patch.object(server, "read_options", return_value={"task_timeout_seconds": 30, "auto_save_lovelace": False}),
            patch.object(server.subprocess, "Popen", side_effect=codex),
            patch.object(server, "fire_ha_event", return_value=(True, "")),
            patch.object(server, "notify"), patch.object(server, "refresh_usage_status_async"),
        ):
            server.run_task(task_id, "Review my automation")
            server.active_task_runners.discard(task_id)
            self.post(f"/tasks/{task_id}/continue", {"message": "Next change"})
            server.run_task(task_id, "Review my automation", self.session_id, "Next change")
        self.assertNotEqual(output_dirs[0], output_dirs[1])
        self.assertTrue((output_dirs[0] / "final.json").exists())
        self.assertTrue((output_dirs[1] / "final-resume.json").exists())
        for turn in server.tasks[task_id]["turns"]:
            self.assertEqual(turn["changes"], {"added": [], "changed": [], "deleted": []})

    def test_pin_persists_without_reordering_and_lists_first(self):
        """Pinning persists, keeps the recent order, and lists pinned chats first."""
        ids = []
        for index in range(3):
            task_id = self.create(f"Prompt {index}")
            self.finish(task_id)
            server.tasks[task_id]["updated_at"] = f"2026-09-2{index}T12:00:00+00:00"
            ids.append(task_id)
        oldest = ids[0]
        before = copy.deepcopy(server.tasks[oldest])
        for body in ({}, [], {"pinned": "yes"}, {"pinned": 1}):
            self.assertEqual(self.post(f"/tasks/{oldest}/pin", body).status_code, 400)
        self.assertEqual(self.post("/tasks/missing/pin", {"pinned": True}).status_code, 404)
        self.assertEqual(self.client.post(f"/tasks/{oldest}/pin", json={"pinned": True}).status_code, 401)
        self.assertEqual(server.tasks[oldest], before)
        with patch.object(server, "utc_now", return_value="2027-01-01T00:00:00+00:00"):
            response = self.post(f"/tasks/{oldest}/pin", {"pinned": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "task_id": oldest, "pinned": True})
        self.assertEqual(server.tasks[oldest]["updated_at"], before["updated_at"])
        self.assertEqual(server.tasks[oldest]["turns"], before["turns"])
        recent = self.client.get("/tasks?summary=true&order=updated_desc", headers=self.headers).json["tasks"]
        self.assertEqual([item["task_id"] for item in recent], ids[::-1])
        self.assertEqual([item["pinned"] for item in recent], [False, False, True])
        pinned_first = self.client.get("/tasks?summary=true&order=pinned_first&limit=2", headers=self.headers).json
        self.assertEqual([item["task_id"] for item in pinned_first["tasks"]], [oldest, ids[2]])
        self.assertEqual(pinned_first["next_offset"], 2)
        created = self.client.get("/tasks", headers=self.headers).json["tasks"]
        self.assertEqual([item["task_id"] for item in created], sorted(ids, key=lambda i: (server.tasks[i]["created_at"], i)))
        server.tasks.clear()
        server.load_task_index()
        self.assertTrue(server.tasks[oldest]["pinned"])
        self.assertEqual(self.post(f"/tasks/{oldest}/pin", {"pinned": False}).json["pinned"], False)
        server.tasks.clear()
        server.load_task_index()
        self.assertFalse(server.tasks[oldest]["pinned"])
        # Pinning a running chat is allowed and must not disturb its run state.
        running = self.create("Working")
        self.assertEqual(self.post(f"/tasks/{running}/pin", {"pinned": True}).status_code, 200)
        self.assertEqual(server.tasks[running]["status"], "queued")
        self.finish(running)
        self.assertTrue(server.tasks[running]["pinned"])
        self.assertEqual(server.tasks[running]["status"], "completed")

    def test_rename_validates_and_persists_without_touching_history(self):
        """Renaming validates the title and saves it without touching the chat history."""
        task_id = self.create()
        self.finish(task_id)
        before = copy.deepcopy(server.tasks[task_id])
        for body in ({}, [], {"title": ""}, {"title": "   \n\t "}, {"title": 5}, {"title": "x" * 201}):
            self.assertEqual(self.post(f"/tasks/{task_id}/title", body).status_code, 400)
        self.assertEqual(self.post("/tasks/missing/title", {"title": "New"}).status_code, 404)
        self.assertEqual(self.client.post(f"/tasks/{task_id}/title", json={"title": "New"}).status_code, 401)
        self.assertEqual(server.tasks[task_id], before)
        with patch.object(server, "utc_now", return_value="2027-01-01T00:00:00+00:00"):
            response = self.post(f"/tasks/{task_id}/title", {"title": "  Kitchen\n  lights   plan  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["title"], "Kitchen lights plan")
        self.assertEqual(server.tasks[task_id]["updated_at"], before["updated_at"])
        self.assertEqual(server.tasks[task_id]["turns"], before["turns"])
        self.assertEqual(self.post(f"/tasks/{task_id}/title", {"title": "x" * 200}).status_code, 200)
        server.tasks.clear()
        server.load_task_index()
        task = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(task["title"], "x" * 200)
        summary = self.client.get("/tasks?summary=true", headers=self.headers).json["tasks"][0]
        self.assertEqual(summary["title"], "x" * 200)
        with patch.object(server.task_store, "atomic_json_write", side_effect=OSError("disk full")):
            self.assertEqual(self.post(f"/tasks/{task_id}/title", {"title": "Lost"}).status_code, 500)
            self.assertEqual(self.post(f"/tasks/{task_id}/pin", {"pinned": True}).status_code, 500)
        self.assertEqual(server.tasks[task_id]["title"], "x" * 200)
        self.assertNotIn("pinned", server.tasks[task_id])

    def test_delete_removes_files_session_and_index_but_not_active_chats(self):
        """Deleting removes the files, session, and index entry, and refuses active chats."""
        task_id = self.create()
        self.assertEqual(self.client.delete(f"/tasks/{task_id}", headers=self.headers).status_code, 409)
        self.finish(task_id)
        other = self.create("Keep me")
        self.finish(other)
        (server.CODEX_HOME / "generated_images" / self.session_id).mkdir(parents=True)
        task_dir = server.get_task_dir(task_id)
        self.assertTrue((task_dir / "task.json").exists())
        self.assertEqual(self.client.delete(f"/tasks/{task_id}").status_code, 401)
        self.assertEqual(self.client.delete("/tasks/missing", headers=self.headers).status_code, 404)
        with own_runners(server, {task_id}):
            self.assertEqual(self.client.delete(f"/tasks/{task_id}", headers=self.headers).status_code, 409)
        self.assertIn(task_id, server.tasks)
        with patch.object(server.shutil, "rmtree", side_effect=OSError("busy")):
            self.assertEqual(self.client.delete(f"/tasks/{task_id}", headers=self.headers).status_code, 500)
        self.assertIn(task_id, server.tasks)
        self.assertTrue(self.session_file.exists())
        response = self.client.delete(f"/tasks/{task_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "task_id": task_id, "deleted": True})
        self.assertNotIn(task_id, server.tasks)
        self.assertFalse(task_dir.exists())
        self.assertFalse(self.session_file.exists())
        self.assertFalse((server.CODEX_HOME / "generated_images" / self.session_id).exists())
        self.assertNotIn(task_id, json.loads(server.TASK_STATE_FILE.read_text(encoding="utf-8")))
        self.assertEqual(self.client.get(f"/tasks/{task_id}", headers=self.headers).status_code, 404)
        server.tasks.clear()
        server.load_task_index()
        self.assertEqual(list(server.tasks), [other])
        self.assertTrue(server.get_task_dir(other).exists())

    def test_web_assets_are_packaged_and_load_without_account_calls(self):
        """The chat page opens only through Home Assistant Ingress and loads its scripts and styles from the add-on."""
        self.assertEqual(self.client.get("/").status_code, 403)
        self.assertEqual(self.client.get("/assets/index.html").status_code, 404)
        response = self.client.get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/test"}, environ_overrides={"REMOTE_ADDR": server.INGRESS_PROXY_IP})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'assets/chat.js', response.data)
        # The Markdown parser and the math typesetter are bundled, so the chat never loads a script from another server.
        scripts = re.findall(rb'<script src="([^"]+)"', response.data)
        self.assertEqual(scripts, [b"assets/text-size.js", b"assets/vendor/marked.umd.js", b"assets/vendor/katex.min.js", b"assets/markdown.js", *(f"assets/{name}".encode() for name in CHAT_SCRIPTS), b"assets/studio.js", b"assets/schedules.js", b"assets/full_access.js", b"assets/update_banner.js", b"assets/keyboard.js", b"assets/terminal.js"])
        # The four chat stylesheets are one cascade, cut in order; the page's own styles come after them.
        styles = re.findall(rb'<link rel="stylesheet" href="assets/([^"]+)"', response.data)
        self.assertEqual(styles, [b"chat.css", b"chat-messages.css", b"chat-dialogs.css", b"chat-accounts.css", b"studio.css", b"terminal.css"])
        for name in ("text-size.js", "keyboard.js", "terminal.js", "terminal.css", *CHAT_SCRIPTS, "chat.css", "chat-messages.css", "chat-dialogs.css", "chat-accounts.css", "studio.js", "studio.css", "markdown.js", "vendor/marked.umd.js", "vendor/marked.LICENSE.md", "vendor/katex.min.js", "vendor/katex.LICENSE.txt", "vendor/noto-sans-math.woff2", "vendor/noto-sans-math.LICENSE.txt"):
            with self.client.get("/assets/" + name) as asset:
                self.assertEqual(asset.status_code, 200)

    def test_chat_scripts_load_in_order_before_the_page_extensions(self):
        """The cut chat script shares one scope: each file may use only earlier files while it loads (CX-RF-JS)."""
        response = self.client.get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/test"}, environ_overrides={"REMOTE_ADDR": server.INGRESS_PROXY_IP})
        scripts = [name.decode() for name in re.findall(rb'<script src="assets/([^"]+)" defer>', response.data)]
        first = scripts.index(CHAT_SCRIPTS[0])
        self.assertEqual(scripts[first:first + len(CHAT_SCRIPTS)], list(CHAT_SCRIPTS))
        self.assertLess(first + len(CHAT_SCRIPTS) - 1, scripts.index("studio.js"))
        for name in CHAT_SCRIPTS:
            with self.client.get("/assets/" + name) as asset:
                self.assertEqual(asset.status_code, 200)
                self.assertTrue(asset.data.startswith(b'"use strict";\n'), name)
                self.assertLess(len(asset.data.splitlines()), 1500, name)


class EarlierAnswerStepsTests(unittest.TestCase):
    """The work log of an earlier answer, and the "Worked for" line that opens it.

    `renderTask` in chat-thread.js calls `renderWorked` for every turn that has an answer and is not the latest one,
    and the cut moved the group that draws it out of that script and into chat-activity.js, which holds the rest of
    the work log. The group holds the declarations that line needs: `SAVED_TURN_ID` says whether a turn id of this
    worker can have saved steps at all, `earlierSteps` keeps one cache entry per chat and turn
    (`state.earlierSteps`, made in chat-core.js), `earlierStepRows` draws what that entry holds,
    `loadEarlierSteps` fills it from the worker once, and `renderWorked` builds the line. Nothing in a Python run
    executes the page, so the scripts are read as text, as the other page tests do. Each name below is declared
    exactly once in the page, so taking a declaration out or leaving a copy of one behind is red; the group is held
    by chat-activity.js and called from chat-thread.js, so moving it back is red too.
    """

    GROUP = ("SAVED_TURN_ID", "earlierSteps", "earlierStepRows", "loadEarlierSteps", "renderWorked")
    CALLER = "chat-thread.js"
    HOLDER = "chat-activity.js"

    def test_each_name_of_the_group_is_declared_once_by_one_file(self):
        """Each name is declared once in the page, and chat-activity.js is the one script that holds the group."""
        texts = {script: chat_script(script) for script in CHAT_SCRIPTS}
        patterns = {name: re.compile(rf"^(?:async\s+)?(?:const|let|var|function)\s+{name}\b", re.M)
                    for name in self.GROUP}
        held = set()
        for name in self.GROUP:
            with self.subTest(name=name):
                declared = len(patterns[name].findall(chat_source()))
                # Taken out of the page it is declared no time; a copy left in another script makes it two.
                self.assertEqual(declared, 1, f"{name} is declared {declared} times in the chat scripts")
                for script, text in texts.items():
                    if patterns[name].search(text):
                        held.add(script)
        # The work log's own script holds the whole group, and the script that draws the answer holds none of it.
        self.assertEqual(held, {self.HOLDER}, f"the group is held by {sorted(held)}, not by {self.HOLDER}")
        # The caller still calls the line it builds, so the group has somewhere to be called from.
        self.assertIn("renderWorked(", texts[self.CALLER])


if __name__ == "__main__":
    unittest.main()
