"""An update from 0.6.0 keeps the chats, the schedules, the options, the sign-in and the waiting messages.

fixtures/data_0_6_0.json holds the files that 0.6.0 leaves in /data, one key for each file, with invented content.
Its @CREATED@ and @COMPLETED@ become times just before the test runs, and the schedules database is made here with
the SQL of 0.6.0, so no fixed date can make a test fail later.

The last section covers what this version has and 0.6.0 did not: an option it added, the fields of a chat, the
skills folder, the working-folder option, the permission mode picked last, the messages that wait for a chat or
answer its question, a slash command, the wider modes of a schedule, and the warning before a chat is deleted. Those
cases show that the old data loads and nothing of it is lost. The last one lets this version store all of that,
restores the backup from before the update, and starts on it.

Not covered: the Supervisor's own check of the option values, a real 0.6.0 image replaced by a newer one, and the
code of 0.6.0 reading the restored folder, which holds the bytes that 0.6.0 wrote.
"""
import contextlib
import io
import json
import secrets
import shutil
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

from app_folders import isolated_app_folders
from chat_stores import own_runners
from test_server import server

import app_paths  # the worker's folder is on the path by the imports above

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "data_0_6_0.json"
WORKER = Path(__file__).resolve().parents[1]
STARTER_SKILLS = WORKER / "starter_skills"
CHAT = "20261121T120000Z-aaaaaaaa"
SESSION = "019fc242-910a-7c92-a17d-54c014e19fc4"
SESSION_FILE = f"codex-home/sessions/rollout-x-{SESSION}.jsonl"
TITLE = "Check the hallway light"
QUESTION = "When does the hallway light turn off?"
ANSWER = "The hallway light turns off after five minutes."
CHAT_SETTINGS = {"model": "gpt-6.1-terra", "reasoning_effort": "high", "fast": True}
# The chat that a scheduled run opened. One step of the run needed a yes, so the run stopped early.
RUN_CHAT = "20261121T130000Z-bbbbbbbb"
# A chat that ended with a question the owner has not answered; the waiting-question case leaves it in the data.
WAIT_CHAT = "20261121T140000Z-11111111"
WAIT_SESSION = "019fc242-910a-7c92-a17d-54c014e19fc6"
WAIT_TITLE = "Check the porch light"
WAIT_SUMMARY = "The porch light is on every evening."
WAIT_QUESTION = "Should the porch light also turn off at midnight?"
WAIT_CHOICES = ["Yes, turn it off", "No, leave it on"]
WAIT_SETTINGS = {"model": "gpt-6.2-astra", "reasoning_effort": "low", "fast": None}
WAIT_TURN = "1" * 32
# The message that makes the first chat work, and the one sent to it while it works.
NEXT_MESSAGE = "And the porch light?"
LATER_MESSAGE = "And the garden light?"
# A slash command, as the page sends it.
SHORTEN = {"message": "/compact", "command": "compact"}
ZONE = "America/New_York"
SCHEDULE = "c" * 32
CREDENTIAL_FIELD = "token"
SCHEDULES_0_6_0 = """
CREATE TABLE schedules (id TEXT PRIMARY KEY, name TEXT NOT NULL, prompt TEXT NOT NULL, mode TEXT NOT NULL,
  spec TEXT NOT NULL, approved INTEGER NOT NULL, enabled INTEGER NOT NULL, next_due REAL, updated REAL NOT NULL,
  revision TEXT NOT NULL, author TEXT NOT NULL DEFAULT 'owner', chat_id TEXT NOT NULL DEFAULT '', model TEXT);
CREATE TABLE runs (id TEXT PRIMARY KEY, schedule_id TEXT, task_id TEXT NOT NULL, due REAL NOT NULL,
  created REAL NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', turn_id TEXT NOT NULL DEFAULT '');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version=4;
"""


def next_seven_o_clock() -> float:
    """Return the next 07:00 in the home's time zone, worked out without the scheduler's own code."""
    now = datetime.now(ZoneInfo(ZONE))
    due = now.replace(hour=7, minute=0, second=0, microsecond=0)
    return (due if due > now else due + timedelta(days=1)).timestamp()


class UpdateFrom060(unittest.TestCase):
    """The start steps and the API of this version, on the data folder of a 0.6.0 install."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_app_folders(server, root))
        # isolated_app_folders() leaves /media alone, and the start makes Codex's working folder there.
        media = root / "media"
        media.mkdir()
        self.enterContext(patch.object(server, "MEDIA_ROOT", media))
        self.enterContext(patch.object(server, "CODEX_WORKDIR", media / ".agents" / "codex"))
        self.enterContext(patch.dict(server.tasks, clear=True))
        self.enterContext(patch.object(server, "running_processes", {}))
        self.enterContext(own_runners(server))
        self.enterContext(patch.dict(server.working_folder_choice))
        # An answered question takes back its notice in Home Assistant, from a thread of its own.
        self.enterContext(patch.object(server, "dismiss_wait_notice_async"))
        self.addCleanup(server.message_queue.clear)
        self.runner = self.enterContext(patch.object(server, "start_background_task"))
        # Home Assistant answers with the time zone that the schedules were saved in.
        self.enterContext(patch.object(server.schedule_service.worker, "schedule_timezone", lambda: ZONE))
        self.data = server.DATA_ROOT
        self.write_data()

    def write_data(self):
        """Write the data folder as 0.6.0 left it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        text = FIXTURE.read_text(encoding="utf-8")
        text = text.replace("@CREATED@", (now - timedelta(hours=2)).isoformat())
        text = text.replace("@COMPLETED@", (now - timedelta(hours=1)).isoformat())
        for name, content in json.loads(text).items():
            path = self.data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2), encoding="utf-8")
        self.next_due = next_seven_o_clock()
        self.cleanup_from = time.time() - 86400
        self.run_row = {"id": "b" * 32, "schedule_id": SCHEDULE, "task_id": RUN_CHAT, "due": time.time() - 7200,
                        "created": time.time() - 7200, "status": "stopped_early", "error": "", "turn_id": "a" * 32}
        with contextlib.closing(sqlite3.connect(self.data / "schedules.sqlite3")) as db:
            db.executescript(SCHEDULES_0_6_0)
            db.execute(
                "INSERT INTO schedules VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (SCHEDULE, "Morning check", "Check the lights in /config/lights.yaml.", "read-only",
                 json.dumps({"kind": "cron", "expression": "0 7 * * *"}), 1, 1, self.next_due, time.time() - 3600,
                 "d" * 32, "owner", CHAT, "gpt-6.2-astra"))
            db.execute("INSERT INTO runs VALUES(:id,:schedule_id,:task_id,:due,:created,:status,:error,:turn_id)",
                       self.run_row)
            db.execute("INSERT INTO settings VALUES('chat_cleanup_from',?)", (str(self.cleanup_from),))
            db.execute("INSERT INTO settings VALUES('ha_timezone',?)", (ZONE,))
            db.commit()

    def leave_a_waiting_chat(self) -> bytes:
        """Leave a chat that ended with a question in the data folder, as 0.6.0 did; return the bytes of its record.

        The record and its line in the task index are written the way 0.6.0 writes them: the index holds the record
        without its prompt and its turns.
        """
        now = server.utc_now()
        answer = {"status": "waiting_for_input", "summary": WAIT_SUMMARY, "question": WAIT_QUESTION,
                  "choices": list(WAIT_CHOICES), "returncode": 0}
        record = {
            "task_id": WAIT_CHAT,
            "cancellation_requested": False,
            "cancellation_event_emitted": False,
            "title": WAIT_TITLE,
            "prompt": WAIT_TITLE,
            "chat_settings": dict(WAIT_SETTINGS),
            "permission_mode": "read-only",
            "turns": [{"turn_id": WAIT_TURN, "message": WAIT_TITLE, "created_at": now, "updated_at": now,
                       "started_at": now, "permission_mode": "read-only",
                       "execution_settings": dict(WAIT_SETTINGS), "prompt_attachments": [],
                       "details": "", "attachments": [], "error": "",
                       "changes": {"added": [], "changed": [], "deleted": []}, "validation_errors": [],
                       "config_check": {"result": "skipped", "errors": "", "warnings": ""},
                       "recovery_files": [], "lovelace_results": [], **answer}],
            "current_turn_id": WAIT_TURN,
            "created_at": now,
            "updated_at": now,
            "started_at": now,
            "error": "",
            "details": "",
            "attachments": [],
            "page_instructions": True,
            "session_id": WAIT_SESSION,
            "told_permissions": "invented-permissions",
            "told_rules": "ffffffffffffffff",
            "changes": {"added": [], "changed": [], "deleted": []},
            "validation_errors": [],
            "config_check": {"result": "skipped", "errors": "", "warnings": ""},
            "recovery_files": [],
            "lovelace_results": [],
            **answer,
        }
        text = json.dumps(record, indent=2)
        folder = self.data / "codex_tasks" / WAIT_CHAT
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "task.json").write_text(text, encoding="utf-8")
        # A chat of 0.6.0 has the rollout file of its session, as the two chats in the fixture have.
        rollout = server.CODEX_HOME / "sessions" / f"rollout-x-{WAIT_SESSION}.jsonl"
        rollout.parent.mkdir(parents=True, exist_ok=True)
        rollout.write_text("{}\n", encoding="utf-8")
        index = json.loads((self.data / "task_index.json").read_text(encoding="utf-8"))
        index[WAIT_CHAT] = {key: value for key, value in record.items() if key not in ("prompt", "turns")}
        (self.data / "task_index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
        return text.encode("utf-8")

    def start(self):
        """Run the worker's start steps that read or write this data, in its order, with nothing in memory yet."""
        server.tasks.clear()
        server.message_queue.clear()
        server.active_task_runners.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            server.migrate_task_folders()
            server.ensure_runtime_files()
            server.load_task_index()
            server.load_message_queue()
            self.schedules = server.scheduling.Store(self.data / "schedules.sqlite3", zone=ZONE)
            server.migrate_attachments()

    def request(self, method, path, **kwargs):
        """Call the worker API with the token that the start made."""
        headers = {"Authorization": f"Bearer {server.api_token()}"}
        return server.app.test_client().open(path, method=method, headers=headers, **kwargs)

    def listed_chats(self):
        """Return the chats that the API lists, by id."""
        response = self.request("GET", "/tasks")
        self.assertEqual(response.status_code, 200)
        return {task["task_id"]: task for task in response.json["tasks"]}

    def saved_state(self):
        """Return the bytes of each file in the data folder, and the content of the schedules database.

        SQLite counts writes in the file's header, so the database is compared by what it holds.
        """
        files = {path.relative_to(self.data).as_posix(): path.read_bytes() for path in self.data.rglob("*")
                 if path.is_file() and not path.name.startswith("schedules.sqlite3")}
        with contextlib.closing(sqlite3.connect(self.data / "schedules.sqlite3")) as db:
            return files, list(db.iterdump()), db.execute("PRAGMA user_version").fetchone()[0]

    # Chats

    def test_the_chat_is_in_the_list_with_its_title_answer_pin_and_choices(self):
        self.start()
        chats = self.listed_chats()
        self.assertEqual(set(chats), {CHAT, RUN_CHAT})
        chat = chats[CHAT]
        self.assertEqual((chat["title"], chat["summary"], chat["status"]), (TITLE, ANSWER, "completed"))
        self.assertIs(chat["pinned"], True)
        self.assertIs(chat["can_continue"], True)
        self.assertEqual([(turn["message"], turn["summary"]) for turn in chat["turns"]], [(QUESTION, ANSWER)])
        self.assertEqual((chat["permission_mode"], chat["chat_settings"]), ("read-only", CHAT_SETTINGS))

    def test_the_chat_of_a_scheduled_run_keeps_its_unread_mark_and_refused_step(self):
        saved = json.loads((self.data / "codex_tasks" / RUN_CHAT / "task.json").read_text(encoding="utf-8"))
        self.start()
        chat = self.listed_chats()[RUN_CHAT]
        self.assertIs(chat["unread"], True)
        self.assertEqual((chat["task_source"], chat["schedule_id"]), ("schedule", SCHEDULE))
        self.assertEqual(chat["turns"][0]["needs_yes"], saved["turns"][0]["needs_yes"])

    def test_a_message_to_the_chat_continues_its_codex_session(self):
        self.start()
        response = self.request("POST", f"/tasks/{CHAT}/continue", json={"message": "And the porch light?"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.runner.assert_called_once_with(CHAT, QUESTION, session_id=SESSION, reply="And the porch light?")
        self.assertEqual(server.tasks[CHAT]["session_id"], SESSION)
        saved = json.loads((self.data / "codex_tasks" / CHAT / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["session_id"], SESSION)
        self.assertEqual([turn["message"] for turn in saved["turns"]], [QUESTION, "And the porch light?"])
        self.assertEqual(saved["turns"][0]["summary"], ANSWER)
        self.assertEqual(saved["turns"][1]["permission_mode"], "read-only")

    def test_a_waiting_message_is_still_in_the_queue(self):
        now = server.utc_now()
        entry = {
            "queue_id": "e" * 32, "task_id": CHAT, "new_chat": False, "title": TITLE, "message": "And the porch light?",
            "chat_settings": CHAT_SETTINGS, "permission_mode": "read-only",
            "turn_id": "f" * 32, "prompt_attachments": [], "created_at": now, "updated_at": now,
        }
        path = self.data / "message_queue.json"
        path.write_text(json.dumps([entry], indent=2), encoding="utf-8")
        self.start()
        self.assertEqual(server.message_queue, [entry])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [entry])

    # Options and settings

    def test_the_options_are_kept(self):
        saved = json.loads((self.data / "options.json").read_text(encoding="utf-8"))
        self.start()
        options = server.read_options()
        self.assertEqual({name: options.get(name) for name in saved}, saved)

    def test_the_chat_and_the_options_each_resolve_to_a_model(self):
        """Which model that is may change with the model list, so only that there is one is checked."""
        self.start()
        options = server.read_options()
        for name, settings in (("chat", server.tasks[CHAT]["chat_settings"]),
                               ("options", server.DEFAULT_CHAT_SETTINGS)):
            with self.subTest(settings=name):
                self.assertTrue(server.resolve_chat_settings(settings, options)["model"])

    def test_a_new_chat_starts_on_the_last_choice(self):
        saved = json.loads((self.data / "last_chat_settings.json").read_text(encoding="utf-8"))
        self.start()
        self.assertEqual(self.request("GET", "/chat-options").json["new_chat_settings"], saved)

    # Schedules

    def test_the_schedule_keeps_its_name_chat_model_state_and_next_time(self):
        self.start()
        rows = self.schedules.schedules()
        self.assertEqual([row["id"] for row in rows], [SCHEDULE])
        row = rows[0]
        self.assertEqual((row["name"], row["chat_id"], row["mode"], row["model"]),
                         ("Morning check", CHAT, "read-only", "gpt-6.2-astra"))
        self.assertEqual(row["spec"], {"kind": "cron", "expression": "0 7 * * *"})
        self.assertEqual((row["approved"], row["enabled"]), (True, True))
        self.assertEqual(row["next_due"], self.next_due)
        self.assertEqual(self.saved_state()[2], 4)

    def test_the_run_history_and_the_start_of_the_chat_cleanup_are_kept(self):
        """Chats that schedules opened before the saved moment are never cleaned up, so an update must not move it."""
        self.start()
        self.assertEqual(self.schedules.runs(), [self.run_row])
        self.assertEqual(self.schedules.chat_cleanup_from, self.cleanup_from)

    def test_the_notice_about_old_paths_does_not_come_again(self):
        """The schedule still names an old path, and 0.6.0 already told the owner."""
        self.start()
        notify = Mock(return_value=True)
        with contextlib.redirect_stdout(io.StringIO()):
            server.old_path_scan.scan_once(self.data, server.AGENTS_PATH, server.CODEX_WORKDIR,
                                           self.schedules.schedules, notify)
        notify.assert_not_called()

    # Sign-in and later starts

    def test_the_sign_in_and_the_session_file_keep_their_bytes(self):
        names = ("codex-home/auth.json", SESSION_FILE)
        before = [(self.data / name).read_bytes() for name in names]
        self.start()
        self.assertEqual([(self.data / name).read_bytes() for name in names], before)

    def test_the_github_sign_in_reads_with_the_repository_the_owner_picked(self):
        folder = self.data / "github"
        folder.mkdir(mode=0o700)
        value = secrets.token_hex(16)
        picked, other = "example-owner/lights", "example-owner/notes"
        permissions = {"contents": "write", "metadata": "read"}
        state = {  # what the sign-in of 0.6.0 writes, with invented values
            "account": {"login": "example-owner", "id": 101}, "client_id": "example-client",
            "installations": [{"id": 102, "account": "example-owner", "permissions": permissions, "configure_url": ""}],
            "repositories": [{"full_name": name, "private": True, "push": True, "access": "Read and write"}
                             for name in (picked, other)],
            "permissions": permissions, "permission_problem": None, "repositories_capped": False,
            "token_repository": None, "working": [], "picked": [picked], "pushes": {},
            "connected_at": "2026-11-21T12:00:00Z", "expires_at": None, "missing": [], "extra": [],
            "last_check": {"at": "2026-11-21T12:00:00Z", "state": "ok", "reason": ""},
            "expected": {"repositories": [picked, other], "permissions": permissions},
        }
        credential = {"kind": "app", CREDENTIAL_FIELD: value, "created_at": "2026-11-21T12:00:00Z", "expires_at": None}
        for name, content in (("credential.json", credential), ("state.json", state)):
            (folder / name).write_text(json.dumps(content, indent=2), encoding="utf-8")
        self.start()
        status = server.github_service.status()
        self.assertEqual((status["state"], status["account"]), ("ok", {"login": "example-owner"}))
        self.assertEqual(status["usable_repositories"], [picked])
        self.assertEqual(server.github_service.store.read_token(), value)

    def test_a_second_start_changes_nothing_more(self):
        self.start()
        files, schedules, version = self.saved_state()
        self.start()
        again = self.saved_state()
        self.assertEqual(sorted(again[0]), sorted(files))
        self.assertEqual([name for name in files if again[0][name] != files[name]], [])
        self.assertEqual(again[1:], (schedules, version))

    # What this version has that 0.6.0 did not

    def test_an_option_the_old_install_never_saved_reads_with_the_value_of_the_app(self):
        """0.6.0 left no value for the options of this version. The update reads each of them with the value the
        app's defaults hold, and leaves the file 0.6.0 wrote as it is, so a restored backup holds the same file."""
        path = self.data / "options.json"
        before = path.read_bytes()
        saved = json.loads(before)
        self.start()
        options = server.read_options()
        added = sorted(set(server.DEFAULT_OPTIONS) - set(saved))
        self.assertIn("simultaneous_chats", added)  # how many chats work at the same time
        for name in added:
            with self.subTest(option=name):
                # The value of the app's defaults: tests/test_server.py sets simultaneous_chats to 1 for every test.
                self.assertEqual(options[name], server.DEFAULT_OPTIONS[name])
        self.assertEqual(path.read_bytes(), before)

    def test_a_chat_of_0_6_0_keeps_its_record_and_the_page_adds_its_own_fields(self):
        """The record on disk stays the one 0.6.0 wrote, field for field, so a restored backup holds the same chat.
        Beside it the page gets the fields it adds itself, each with the value an old record must have."""
        names = (f"codex_tasks/{CHAT}/task.json", "task_index.json")
        before = {name: (self.data / name).read_bytes() for name in names}
        self.start()
        self.assertEqual({name: (self.data / name).read_bytes() for name in names}, before)
        chat = self.listed_chats()[CHAT]
        fields = (("history_incomplete", False), ("deletion_warning", None), ("permission_required", False))
        for name, value in fields:
            with self.subTest(field=name):
                self.assertEqual(chat[name], value)

    def test_the_skills_folder_is_made_beside_the_data_of_0_6_0(self):
        """0.6.0 had no skills folder. run.sh gives the owner's folder before the worker starts, links it into Codex's
        home and puts the app's first skill there once. The start after it still loads the old data, and the sign-in
        and the sessions keep their bytes."""
        home = server.CODEX_HOME
        names = ("codex-home/auth.json", SESSION_FILE)
        before = [(self.data / name).read_bytes() for name in names]
        folder = server.ADDON_CONFIG_ROOT / "skills"
        with contextlib.redirect_stdout(io.StringIO()):
            app_paths.link_owner_skills(home, folder)
            app_paths.add_starter_skills(STARTER_SKILLS, folder, self.data / "starter_skills_added")
            self.start()
        link = home / "skills" / "owner"
        self.assertTrue(link.is_symlink())
        self.assertEqual(str(link.readlink()), str(folder))
        for skill in sorted(path.name for path in STARTER_SKILLS.iterdir() if path.is_dir()):
            with self.subTest(skill=skill):
                self.assertTrue((link / skill / "SKILL.md").is_file())
        self.assertTrue((self.data / "starter_skills_added").is_file())
        self.assertEqual([(self.data / name).read_bytes() for name in names], before)
        self.assertEqual(set(self.listed_chats()), {CHAT, RUN_CHAT})

    def test_the_working_folder_option_is_read_and_the_folder_of_0_6_0_is_still_made(self):
        """The working_folder option is new; 0.6.0 had no such value and made /media/.agents/codex at start, which
        this case still checks with no value saved. A folder the option names is made and used by the start, and the
        chats of 0.6.0 are still there."""
        chosen = server.CONFIG_ROOT / "lights project"
        cases = (
            # the value in options.json, and the folder Codex works in
            (None, server.CODEX_WORKDIR),
            (chosen.as_posix(), chosen),
        )
        for value, folder in cases:
            with self.subTest(working_folder=value):
                options = json.loads((self.data / "options.json").read_text(encoding="utf-8"))
                if value is None:
                    options.pop("working_folder", None)  # the value 0.6.0 left: none at all
                else:
                    options["working_folder"] = value
                (self.data / "options.json").write_text(json.dumps(options, indent=2), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    server.ensure_codex_workdir()
                self.assertEqual(server.working_folder(), folder)
                self.assertEqual(server.codex_workdir(), str(folder))
                self.assertTrue(folder.is_dir())
        self.start()
        self.assertEqual(set(self.listed_chats()), {CHAT, RUN_CHAT})

    def test_the_mode_picked_last_is_stored_beside_the_model_choice_of_0_6_0(self):
        """0.6.0 kept only the model, the level and Fast in this file; this version adds the permission mode."""
        path = self.data / "last_chat_settings.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.start()
        self.assertEqual(self.request("GET", "/chat-options").json["new_chat_permission_mode"], "default")
        response = self.request("POST", "/chat-options/new-chat", json={"permission_mode": "read-only"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**saved, "permission_mode": "read-only"})
        self.start()
        options = self.request("GET", "/chat-options").json
        self.assertEqual((options["new_chat_permission_mode"], options["new_chat_settings"]), ("read-only", saved))

    def send_messages_that_wait(self):
        """Let the first chat work, and send it one more message and the waiting chat its answer; both must wait."""
        requests = (
            (f"/tasks/{CHAT}/continue", {"message": NEXT_MESSAGE}, 200),
            (f"/tasks/{CHAT}/continue", {"message": LATER_MESSAGE, "queue": True}, 202),
            (f"/tasks/{WAIT_CHAT}/reply", {"choice": 0, "turn_id": WAIT_TURN, "queue": True}, 202),
        )
        for path, body, status in requests:
            response = self.request("POST", path, json=body)
            self.assertEqual(response.status_code, status, response.get_data(as_text=True))

    def test_a_question_of_0_6_0_still_waits_and_takes_an_answer_through_the_queue(self):
        """The app itself makes the queue entries with their new fields: the turn whose question a message answers,
        and the turn that ran when a message was sent. Both outlive a restart, and then run in their chats' sessions."""
        record = self.leave_a_waiting_chat()
        record_path = self.data / f"codex_tasks/{WAIT_CHAT}/task.json"
        self.start()
        chat = self.listed_chats()[WAIT_CHAT]
        self.assertEqual((chat["status"], chat["question"], chat["choices"]),
                         ("waiting_for_input", WAIT_QUESTION, WAIT_CHOICES))
        self.send_messages_that_wait()
        working_turn = server.tasks[CHAT]["current_turn_id"]
        stored = json.loads((self.data / "message_queue.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [(entry["task_id"], entry["message"], entry.get("answers_turn_id"), entry.get("sent_during_turn_id"))
             for entry in stored],
            [(CHAT, LATER_MESSAGE, None, working_turn), (WAIT_CHAT, WAIT_CHOICES[0], WAIT_TURN, None)])

        self.start()
        self.assertEqual(server.message_queue, stored)
        self.assertEqual(server.tasks[WAIT_CHAT]["status"], "waiting_for_input")
        self.assertEqual(record_path.read_bytes(), record)
        self.assertEqual(server.tasks[CHAT]["turns"][0]["summary"], ANSWER)

        self.runner.reset_mock()
        with patch.dict(server.DEFAULT_OPTIONS, {"simultaneous_chats": 2}):
            server.start_next_queued()
        self.assertEqual(self.runner.call_args_list, [
            call(CHAT, QUESTION, session_id=SESSION, reply=LATER_MESSAGE),
            call(WAIT_CHAT, WAIT_TITLE, session_id=WAIT_SESSION, reply=WAIT_CHOICES[0]),
        ])
        self.assertEqual(server.message_queue, [])
        turns = json.loads(record_path.read_text(encoding="utf-8"))["turns"]
        self.assertEqual([(turn["message"], turn["question"]) for turn in turns],
                         [(WAIT_TITLE, WAIT_QUESTION), (WAIT_CHOICES[0], "")])

    def test_a_command_waits_in_a_chat_of_0_6_0_and_is_kept_on_its_turn(self):
        """A slash command adds the field `command` to the queue entry and to the turn; the old turn stays as it was."""
        path = self.data / f"codex_tasks/{CHAT}/task.json"
        old_turn = json.loads(path.read_text(encoding="utf-8"))["turns"][0]
        self.start()
        for body, status in (({"message": NEXT_MESSAGE}, 200), ({**SHORTEN, "queue": True}, 202)):
            response = self.request("POST", f"/tasks/{CHAT}/continue", json=body)
            self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.start()
        self.assertEqual([(entry["message"], entry.get("command")) for entry in server.message_queue],
                         [(SHORTEN["message"], SHORTEN["command"])])
        self.runner.reset_mock()
        server.start_next_queued()
        self.runner.assert_called_once_with(CHAT, QUESTION, session_id=SESSION, reply=SHORTEN["message"])
        turns = json.loads(path.read_text(encoding="utf-8"))["turns"]
        self.assertEqual(turns[0], old_turn)
        self.assertEqual([(turn["message"], turn.get("command")) for turn in turns[1:]],
                         [(NEXT_MESSAGE, None), (SHORTEN["message"], SHORTEN["command"])])

    def save_schedule_mode(self, mode):
        """Save the schedule of 0.6.0 again with another permission mode, as the owner's editor does."""
        row = self.schedules.schedules()[0]
        self.schedules.save({"name": row["name"], "prompt": row["prompt"], "spec": row["spec"], "mode": mode},
                            owner=True, now=time.time(), schedule_id=row["id"])

    def test_a_schedule_of_0_6_0_takes_the_new_modes_and_keeps_the_rest(self):
        """This version lets a schedule have any permission mode; 0.6.0 knew only Ask for approval and Read only."""
        self.start()
        changed = ("mode", "updated", "revision")  # what an edit of the mode writes
        old = {key: value for key, value in self.schedules.schedules()[0].items() if key not in changed}
        for mode in ("auto-review", "full-access"):
            with self.subTest(mode=mode):
                self.save_schedule_mode(mode)
                self.start()
                rows = self.schedules.schedules()
                self.assertEqual([row["mode"] for row in rows], [mode])
                self.assertEqual({key: value for key, value in rows[0].items() if key not in changed}, old)
                self.assertEqual(self.schedules.runs(), [self.run_row])

    def test_an_expired_chat_of_0_6_0_gets_its_warning_before_it_is_deleted(self):
        """0.6.0 left neither the warning's time on a chat nor the time of the last deletion pass. The first pass
        after the update must delete nothing: it stores both, and the warning is still there after a restart."""
        path = self.data / f"codex_tasks/{RUN_CHAT}/task.json"
        index_path = self.data / "task_index.json"
        long_ago = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()  # the saved option keeps 30 days
        times = {"created_at": long_ago, "updated_at": long_ago}
        record = {**json.loads(path.read_text(encoding="utf-8")), **times}
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index[RUN_CHAT].update(times)
        index_path.write_text(json.dumps(index, indent=2), encoding="utf-8")
        self.start()
        self.assertEqual(server.delete_expired_chats(), [])
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(stored.get("deletion_warned_since"))
        self.assertEqual(stored, {**record, "deletion_warned_since": stored["deletion_warned_since"]})
        self.assertTrue((self.data / "chat_retention.json").is_file())

        self.start()
        self.assertEqual(server.delete_expired_chats(), [])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), stored)
        chats = self.listed_chats()
        self.assertEqual(set(chats), {CHAT, RUN_CHAT})
        self.assertEqual(chats[RUN_CHAT]["deletion_warning"]["days_left"], 3)
        self.assertIsNone(chats[CHAT]["deletion_warning"])

    def test_the_backup_from_before_the_update_restores_after_this_version_stored_its_data(self):
        """This version stores each new thing, then the backup replaces the app's two folders, as a restore does.

        What this version left outside those folders stays. The start on the restored data must show the state of
        0.6.0 again. It is this version that reads it: no 0.6.0 code is in the repository to run here.
        """
        self.leave_a_waiting_chat()
        folders = (self.data, server.ADDON_CONFIG_ROOT)
        backup = self.data.parent / "backup"
        for folder in folders:
            shutil.copytree(folder, backup / folder.name, symlinks=True)
        before = self.saved_state()
        saved_options = json.loads(before[0]["options.json"])

        chosen = server.CONFIG_ROOT / "lights project"
        (self.data / "options.json").write_text(json.dumps(
            {**saved_options, "working_folder": chosen.as_posix(), "simultaneous_chats": 1, "terminal": True,
             "chat_retention_days": 1}), encoding="utf-8")
        skills = server.ADDON_CONFIG_ROOT / "skills"
        with contextlib.redirect_stdout(io.StringIO()):
            app_paths.link_owner_skills(server.CODEX_HOME, skills)
            app_paths.add_starter_skills(STARTER_SKILLS, skills, self.data / "starter_skills_added")
        self.start()
        self.assertEqual(server.working_folder(), chosen)
        (chosen / "notes.txt").write_text("value", encoding="utf-8")
        response = self.request("POST", "/chat-options/new-chat", json={"permission_mode": "read-only"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.send_messages_that_wait()
        response = self.request("POST", f"/tasks/{RUN_CHAT}/continue", json={**SHORTEN, "queue": True})
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        self.save_schedule_mode("full-access")
        self.assertEqual(server.delete_expired_chats(), [])  # with one day to keep a chat, it notes the warning
        for name in ("options.json", "last_chat_settings.json", "message_queue.json", "starter_skills_added",
                     "chat_retention.json", "task_index.json", f"codex_tasks/{CHAT}/task.json",
                     f"codex_tasks/{RUN_CHAT}/task.json"):
            with self.subTest(stored=name):
                self.assertNotEqual((self.data / name).read_bytes(), before[0].get(name))
        self.assertNotEqual(self.saved_state()[1], before[1])  # the schedules database

        for folder in folders:
            shutil.rmtree(folder)
            shutil.copytree(backup / folder.name, folder, symlinks=True)
        self.assertEqual(self.saved_state(), before)
        self.start()
        chats = self.listed_chats()
        self.assertEqual(set(chats), {CHAT, RUN_CHAT, WAIT_CHAT})
        self.assertEqual([(turn["message"], turn["summary"]) for turn in chats[CHAT]["turns"]], [(QUESTION, ANSWER)])
        self.assertEqual((chats[WAIT_CHAT]["status"], chats[WAIT_CHAT]["question"], chats[WAIT_CHAT]["choices"]),
                         ("waiting_for_input", WAIT_QUESTION, WAIT_CHOICES))
        self.assertEqual(server.message_queue, [])
        for session in (SESSION, WAIT_SESSION):
            self.assertTrue(server.session_available(session))
        self.assertEqual(server.read_options(), {**server.DEFAULT_OPTIONS, **saved_options})
        self.assertEqual(self.request("GET", "/chat-options").json["new_chat_permission_mode"], "default")
        self.assertEqual([(row["id"], row["mode"]) for row in self.schedules.schedules()], [(SCHEDULE, "read-only")])
        # The folder the owner chose is not in the backup: Codex leaves it, and the owner's file in it stays.
        self.assertEqual(server.working_folder(), server.CODEX_WORKDIR)
        self.assertEqual((chosen / "notes.txt").read_text(encoding="utf-8"), "value")


if __name__ == "__main__":
    unittest.main()
