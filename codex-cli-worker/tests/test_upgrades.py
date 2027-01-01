"""An update from 0.6.0 or 0.7.1 keeps the chats, the schedules, the options, the sign-in and the waiting messages.

fixtures/upgrade-071.json holds what a busy 0.7.1 install has saved before the first start of this version: two open
questions with a follow-up behind each, the last model and mode, a Full access chat and schedule, and Remote Control. Its
@<n>m@ becomes the time n minutes before the test. UpdateFrom071 starts twice on it. The rest is about 0.6.0:

fixtures/data_0_6_0.json holds the files that 0.6.0 leaves in /data, one key for each file, with invented content.
Its @CREATED@ and @COMPLETED@ become times just before the test runs, and the schedules database is made here with
the SQL of 0.6.0, so no fixed date can make a test fail later.

0.6.0 holds Codex 0.179.0. That the pinned Codex goes on with a chat of 0.179.0 needs the real program, so that proof
is in test_live_proofs_more.py.

What 0.7 stores and 0.6.0 did not has its own cases: new options, new chat and queue fields, the picked permission
mode, the deletion note, the wider schedule modes, the skills folder and the chosen working folder. The last case goes
back by restoring the backup from before the update, and then updates again.

Not covered: the Supervisor's own check of the option values, a real older image replaced by a newer one, a real sign-in,
and the code of 0.6.0 itself on the restored data.
"""
import contextlib
import io
import json
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

from app_folders import isolated_app_folders
from chat_stores import own_runners
from test_remote_paused import FakeCodex
from test_server import SHIPPED_SIMULTANEOUS_CHATS, server
import app_paths

WORKER = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "data_0_6_0.json"
CHAT = "20261121T120000Z-aaaaaaaa"
SESSION = "019fc242-910a-7c92-a17d-54c014e19fc4"
SESSION_FILE = f"codex-home/sessions/rollout-x-{SESSION}.jsonl"
TITLE = "Check the hallway light"
QUESTION = "When does the hallway light turn off?"
ANSWER = "The hallway light turns off after five minutes."
CHAT_SETTINGS = {"model": "gpt-6.1-terra", "reasoning_effort": "high", "fast": True}
# The chat that a scheduled run opened. One step of the run needed a yes, so the run stopped early.
RUN_CHAT = "20261121T130000Z-bbbbbbbb"
ZONE = "America/New_York"
SCHEDULE = "c" * 32
CREDENTIAL_FIELD = "token"
USAGE_FIELD = "token_usage"
CHOICES = ["Five minutes", "Ten minutes"]
STARTER_SKILL = "deep-research"
SCHEDULES_0_6_0 = """
CREATE TABLE schedules (id TEXT PRIMARY KEY, name TEXT NOT NULL, prompt TEXT NOT NULL, mode TEXT NOT NULL,
  spec TEXT NOT NULL, approved INTEGER NOT NULL, enabled INTEGER NOT NULL, next_due REAL, updated REAL NOT NULL,
  revision TEXT NOT NULL, author TEXT NOT NULL DEFAULT 'owner', chat_id TEXT NOT NULL DEFAULT '', model TEXT);
CREATE TABLE runs (id TEXT PRIMARY KEY, schedule_id TEXT, task_id TEXT NOT NULL, due REAL NOT NULL,
  created REAL NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', turn_id TEXT NOT NULL DEFAULT '');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version=4;
"""
FIXTURE_071 = FIXTURE.with_name("upgrade-071.json")
SCHEDULES_0_7_1 = SCHEDULES_0_6_0  # The tables are still version 4.


def next_seven_o_clock() -> float:
    """Return the next 07:00 in the home's time zone, worked out without the scheduler's own code."""
    now = datetime.now(ZoneInfo(ZONE))
    due = now.replace(hour=7, minute=0, second=0, microsecond=0)
    return (due if due > now else due + timedelta(days=1)).timestamp()


class UpdateCase(unittest.TestCase):
    """The start steps and the API of this version, on the data folder that a subclass writes in write_data()."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_app_folders(server, root))
        self.enterContext(patch.object(server.remote_host, "socket_folder", return_value=root / "remote-socket"))
        # isolated_app_folders() leaves /media alone, and the start makes Codex's working folder there.
        media = root / "media"
        media.mkdir()
        self.enterContext(patch.object(server.paths, "media_root", media))
        self.enterContext(patch.object(server.paths, "codex_workdir", media / ".agents" / "codex"))
        self.share = root / "share"
        self.share.mkdir()
        self.enterContext(patch.object(server.paths, "share_root", self.share))
        self.enterContext(patch.dict(server.state.working_folder_choice))
        self.skills = server.paths.addon_config_root / "skills"
        self.enterContext(patch.dict(server.state.tasks, clear=True))
        self.enterContext(patch.object(server.state, "running_processes", {}))
        self.enterContext(own_runners(server))
        self.addCleanup(server.state.message_queue.clear)
        self.runner = self.enterContext(patch.object(server, "start_background_task"))
        # Home Assistant answers with the time zone that the schedules were saved in.
        self.enterContext(patch.object(server.schedule_service.worker, "schedule_timezone", lambda: ZONE))
        self.data = server.paths.data_root
        self.write_data()

    def write_files(self, files):
        """Write the files of a fixture into the data folder: a text as it is, anything else as JSON."""
        for name, content in files.items():
            path = self.data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2), encoding="utf-8")

    def write_schedules(self, tables, schedule, runs):
        """Make the schedules database with the released SQL, one schedule row and its runs."""
        self.cleanup_from = time.time() - 86400
        with contextlib.closing(sqlite3.connect(self.data / "schedules.sqlite3")) as db:
            db.executescript(tables)
            db.execute("INSERT INTO schedules VALUES(:id,:name,:prompt,:mode,:spec,:approved,:enabled,:next_due,:updated,"
                       ":revision,:author,:chat_id,:model)", {**schedule, "spec": json.dumps(schedule["spec"])})
            db.executemany("INSERT INTO runs VALUES(:id,:schedule_id,:task_id,:due,:created,:status,:error,:turn_id)", runs)
            db.execute("INSERT INTO settings VALUES('chat_cleanup_from',?)", (str(self.cleanup_from),))
            db.execute("INSERT INTO settings VALUES('ha_timezone',?)", (ZONE,))
            db.commit()

    def start(self):
        """Run the worker's start steps that read or write this data, in its order, with nothing in memory yet."""
        server.state.tasks.clear()
        server.state.message_queue.clear()
        server.state.active_task_runners.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            # run.sh does the skills step (app_paths.py) before it starts the server.
            app_paths.link_owner_skills(server.paths.codex_home, self.skills)
            app_paths.add_starter_skills(WORKER / "starter_skills", self.skills, self.data / "starter_skills_added")
            server.migrate_task_folders()
            self.prepare_runtime_files()
            server.load_task_index()
            server.load_message_queue()
            self.schedules = server.scheduling.Store(self.data / "schedules.sqlite3", zone=ZONE)
            server.migrate_attachments()

    def prepare_runtime_files(self):
        server.ensure_runtime_files()

    def request(self, method, path, **kwargs):
        """Call the worker API with the token that the start made."""
        headers = {"Authorization": f"Bearer {server.api_token()}"}
        return server.app.test_client().open(path, method=method, headers=headers, **kwargs)

    def saved_chat(self, task_id):
        """Return the chat's record as it is on disk."""
        return json.loads((self.data / "codex_tasks" / task_id / "task.json").read_text(encoding="utf-8"))

    def change_saved_chat(self, task_id, fields, turn_fields=None):
        """Change the record that 0.6.0 left on disk for a chat, and its last turn, before the start."""
        chat = self.saved_chat(task_id)
        chat.update(fields)
        chat["turns"][-1].update(turn_fields or {})
        (self.data / "codex_tasks" / task_id / "task.json").write_text(json.dumps(chat, indent=2), encoding="utf-8")

    def add_options(self, **options):
        """Save more options, as the Supervisor does when the owner changes the Configuration page."""
        path = self.data / "options.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**saved, **options}, indent=2), encoding="utf-8")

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


class UpdateFrom071(UpdateCase):
    """Two starts on the data of a 0.7.1 install that had every choice saved, open questions and waiting follow-ups."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(server.state.auth_state))
        self.enterContext(patch.dict(server.state.sign_in_check, {"result": "", "auth_signature": None, "checked_at": ""}))
        self.enterContext(patch.object(server.state, "auth_process", None))
        self.enterContext(patch.object(server, "refresh_usage_status_async"))
        # The stand-in for `codex login status`, which reads only the saved file.
        self.enterContext(patch.object(server, "codex_local_login_status", side_effect=self.local_sign_in))
        self.new_login = self.enterContext(patch.object(server, "start_codex_login_flow"))
        self.notice = self.enterContext(patch.object(server, "create_persistent_notification"))
        self.requirements = self.data.parent / "requirements.toml"
        self.shipped_requirements = WORKER / "gate" / "requirements.toml"
        self.enterContext(patch.multiple(server.full_access, SETTING_PATH=self.data / "full_access.json",
                                         REQUIREMENTS_PATH=self.requirements,
                                         IMAGE_REQUIREMENTS=self.shipped_requirements))
        self.enterContext(patch.object(server, "remote_control_supervisor"))
        self.enterContext(patch.object(server.state, "host_inputs", {}))
        self.enterContext(patch.object(server, "begin_shared_handoff"))  # The command stand-in has no page socket.

    def write_data(self):
        """Write the data folder as 0.7.1 left it; the sign-in is made here, so no fixture holds one."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        text = re.sub(r"@(\d+)m@", lambda match: (now - timedelta(minutes=int(match[1]))).isoformat(),
                      FIXTURE_071.read_text(encoding="utf-8"))
        saved = json.loads(text)
        self.files = saved["files"]
        self.write_files(self.files)
        self.auth_file = self.data / "codex-home" / "auth.json"
        self.auth_file.write_text(json.dumps({"auth_mode": "invented", f"{CREDENTIAL_FIELD}s": {
            f"access_{CREDENTIAL_FIELD}": secrets.token_hex(16)}}), encoding="utf-8")
        self.sign_in = self.auth_file.read_bytes()
        self.schedule = {**saved["schedule"], "next_due": next_seven_o_clock(), "updated": now.timestamp() - 14400}
        self.runs = []
        for row in saved["runs"]:
            started = now.timestamp() - 60 * row.pop("minutes_ago")
            self.runs.append({**row, "due": started, "created": started})
        self.write_schedules(SCHEDULES_0_7_1, self.schedule, self.runs)
        self.chats = {content["task_id"]: content for name, content in self.files.items() if name.endswith("/task.json")}
        self.waiting = self.files["message_queue.json"]

    def local_sign_in(self):
        """Answer as Codex's local check does: signed in while the saved sign-in is there and unchanged."""
        there = self.auth_file.is_file()
        return {"has_auth_file": there, "status_ok": there and self.auth_file.read_bytes() == self.sign_in,
                "status_known": True, "message": ""}

    def start(self):
        """Start with the image's strict rules and a fresh Remote Control host."""
        shutil.copyfile(self.shipped_requirements, self.requirements)
        self.codex = FakeCodex()
        host = server.make_remote_host()
        host.run = self.codex
        server.remote_control_supervisor = host
        super().start()
        server.state.auth_state["status"] = "idle"
        server.auto_start_login_if_needed()
        with patch.object(host, "watch"):
            server.resume_remote_control()
        deadline = time.monotonic() + 2
        while host.snapshot()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.01)
        server.start_next_queued()

    def prepare_runtime_files(self):
        super().prepare_runtime_files()
        server.write_full_access_requirements_at_start()

    def test_going_back_after_send_now(self):
        """An early 0.8 inline marker must move out of reach of the 0.7 reader on startup."""
        held, ordinary = self.waiting
        held["steer"] = {"state": "unconfirmed", "submission_id": "send-now"}
        self.write_files({"message_queue.json": self.waiting})
        self.start()
        self.assertEqual([entry["queue_id"] for entry in server.state.message_queue],
                         [held["queue_id"], ordinary["queue_id"]])
        saved = json.loads((self.data / "message_queue.json").read_text(encoding="utf-8"))
        fields = ("queue_id", "task_id", "turn_id", "message")
        eligible = [entry["queue_id"] for entry in saved
                    if all(isinstance(entry.get(field), str) and entry[field] for field in fields)]
        self.assertEqual(eligible, [ordinary["queue_id"]])

    def test_two_starts_keep_all_that_was_saved(self):
        last_choice = dict(self.files["last_chat_settings.json"])
        last_mode = last_choice.pop("permission_mode")
        for number in (1, 2):
            with self.subTest(start=number):
                self.start()
                listed = self.listed_chats()
                self.assertEqual(set(listed), set(self.chats))
                for task_id, chat in self.chats.items():
                    # The whole record: the question with its choices, the session, the mode and the earlier turns.
                    self.assertEqual(server.state.tasks[task_id], chat)
                    self.assertEqual(self.saved_chat(task_id), chat)
                    for field in ("status", "question", "choices", "can_continue"):
                        self.assertEqual(listed[task_id][field], chat.get(field, True), field)
                # Each follow-up waits for the answer to its chat's question.
                self.assertEqual(server.state.message_queue, self.waiting)
                self.assertEqual(json.loads((self.data / "message_queue.json").read_text(encoding="utf-8")), self.waiting)
                self.runner.assert_not_called()

                options = self.request("GET", "/chat-options").json
                self.assertEqual((options["new_chat_settings"], options["new_chat_permission_mode"]), (last_choice, last_mode))

                full_access = self.request("GET", "/full-access").json["full_access"]
                self.assertIs(full_access["enabled"], True)
                rules = tomllib.loads(self.requirements.read_text(encoding="utf-8"))
                self.assertIn("danger-full-access", rules["allowed_sandbox_modes"])
                self.assertTrue({"on-request", "never"}.issubset(rules["allowed_approval_policies"]))

                remote = self.request("GET", "/remote-control").json["remote_control"]
                self.assertIs(remote["enabled"], True)
                self.assertEqual(remote["state"], "ready")
                self.assertEqual(self.codex.commands.count(" ".join(server.remote_host.START)), 1)

                # The mode, the chat it continues and the next run are in the row.
                self.assertEqual(self.schedules.schedules(), [self.schedule])
                self.assertEqual(self.schedules.runs(), self.runs)
                self.assertEqual(self.schedules.chat_cleanup_from, self.cleanup_from)

                sign_in = server.auth_status_payload()
                self.assertEqual((sign_in["status"], sign_in["codex_login"]["status_ok"]), ("authenticated", True))
                self.new_login.assert_not_called()
                self.notice.assert_not_called()
                self.assertEqual(self.auth_file.read_bytes(), self.sign_in)

    def test_the_answers_and_then_the_follow_ups_go_on_in_the_saved_sessions(self):
        self.start()
        self.start()
        first, second = (self.chats[entry["task_id"]] for entry in self.waiting)
        answers = (first["choices"][1], "The kitchen")
        for chat, body in ((first, {"choice": 1}), (second, {"reply": answers[1]})):
            response = self.request("POST", f"/tasks/{chat['task_id']}/reply",
                                    json={**body, "turn_id": chat["current_turn_id"]})
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(server.state.message_queue, self.waiting)

        # Both answers end before a place is free, so only the queue decides which follow-up starts first.
        for chat in (first, second):
            server.update_task(chat["task_id"], status="completed", completed_at=server.utc_now())
        server.state.active_task_runners.clear()
        server.start_next_queued()
        follow_ups = [entry["message"] for entry in self.waiting]
        self.assertEqual(self.runner.call_args_list, [
            call(chat["task_id"], chat["prompt"], session_id=chat["session_id"], reply=text)
            for texts in (answers, follow_ups) for chat, text in zip((first, second), texts)])
        self.assertEqual(json.loads((self.data / "message_queue.json").read_text(encoding="utf-8")), [])
        for chat, answer, entry in zip((first, second), answers, self.waiting):
            saved = self.saved_chat(chat["task_id"])
            self.assertEqual(saved["session_id"], chat["session_id"])
            self.assertEqual(saved["turns"][:len(chat["turns"])], chat["turns"])
            self.assertEqual([(turn["message"], turn["permission_mode"]) for turn in saved["turns"][len(chat["turns"]):]],
                             [(answer, chat["permission_mode"]), (entry["message"], entry["permission_mode"])])


class UpdateFrom060(UpdateCase):
    """The update from 0.6.0, and what 0.7 stores beside its data."""

    def write_data(self):
        """Write the data folder as 0.6.0 left it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        text = FIXTURE.read_text(encoding="utf-8")
        text = text.replace("@CREATED@", (now - timedelta(hours=2)).isoformat())
        text = text.replace("@COMPLETED@", (now - timedelta(hours=1)).isoformat())
        self.write_files(json.loads(text))
        self.next_due = next_seven_o_clock()
        self.run_row = {"id": "b" * 32, "schedule_id": SCHEDULE, "task_id": RUN_CHAT, "due": time.time() - 7200,
                        "created": time.time() - 7200, "status": "stopped_early", "error": "", "turn_id": "a" * 32}
        self.write_schedules(SCHEDULES_0_6_0, {
            "id": SCHEDULE, "name": "Morning check", "prompt": "Check the lights in /config/lights.yaml.",
            "mode": "read-only", "spec": {"kind": "cron", "expression": "0 7 * * *"}, "approved": 1, "enabled": 1,
            "next_due": self.next_due, "updated": time.time() - 3600, "revision": "d" * 32, "author": "owner",
            "chat_id": CHAT, "model": "gpt-6.2-astra"}, [self.run_row])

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
        self.assertEqual(server.state.tasks[CHAT]["session_id"], SESSION)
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
        self.assertEqual(server.state.message_queue, [entry])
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
        for name, settings in (("chat", server.state.tasks[CHAT]["chat_settings"]),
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
            server.old_path_scan.scan_once(self.data, server.paths.agents_path, server.paths.codex_workdir,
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

    # What 0.7 stores and 0.6.0 did not

    def test_the_configuration_page_takes_the_saved_options(self):
        """The Supervisor starts no app with a saved option it does not list, or without one that it needs."""
        saved = json.loads((self.data / "options.json").read_text(encoding="utf-8"))
        config = server.yaml.safe_load((WORKER / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(saved) - set(config["schema"]), set())
        needed = {name for name, kind in config["schema"].items() if not str(kind).endswith("?")}
        self.assertEqual(needed - set(saved) - set(config["options"]), set())

    def test_the_new_options_work_with_the_old_data(self):
        """Without the new options the app works as before, apart from two chats at a time; with them nothing is lost."""
        saved = json.loads((self.data / "options.json").read_text(encoding="utf-8"))
        note = server.paths.codex_workdir / "notes.md"
        note.parent.mkdir(parents=True)
        note.write_text("Kept\n", encoding="utf-8")
        chosen = self.share / "project"
        cases = (
            ("not set", {}, server.paths.codex_workdir, SHIPPED_SIMULTANEOUS_CHATS, False),
            ("set", {"working_folder": str(chosen), "simultaneous_chats": 3, "terminal": True}, chosen, 3, True),
        )
        self.enterContext(patch.dict(server.state.default_options, {"simultaneous_chats": SHIPPED_SIMULTANEOUS_CHATS}))
        for name, new, folder, chats, terminal in cases:
            with self.subTest(name):
                self.add_options(**new)
                self.start()
                options = server.read_options()
                self.assertEqual({key: options.get(key) for key in saved}, saved)
                self.assertEqual(server.codex_workdir(), str(folder))
                self.assertTrue(folder.is_dir())
                self.assertEqual(server.simultaneous_chats(), chats)
                self.assertIs(server.terminal_door.enabled(options), terminal)
                self.assertEqual(note.read_text(encoding="utf-8"), "Kept\n")
                self.assertEqual(set(self.listed_chats()), {CHAT, RUN_CHAT})

    def test_the_new_chat_fields_are_kept_beside_the_old_ones(self):
        """A command on a turn and the size of the chat are new; what 0.6.0 saved of the chat stays."""
        before = self.saved_chat(CHAT)
        usage = {"context_window": 272000}
        self.start()
        response = self.request("POST", f"/tasks/{CHAT}/continue", json={"message": "/compact", "command": "compact"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        server.update_task(CHAT, status="completed", completed_at=server.utc_now(), **{USAGE_FIELD: usage})
        self.start()
        for name, chat in (("in memory", server.state.tasks[CHAT]), ("on disk", self.saved_chat(CHAT))):
            with self.subTest(name):
                self.assertEqual(chat["turns"][0], before["turns"][0])
                self.assertEqual([turn.get("command") for turn in chat["turns"]], [None, "compact"])
                self.assertEqual(chat[USAGE_FIELD], usage)
                for field in ("title", "prompt", "session_id", "pinned", "permission_mode", "chat_settings", "created_at"):
                    self.assertEqual(chat[field], before[field], field)

    def test_a_question_from_before_the_update_can_be_answered(self):
        asked = {"status": "waiting_for_input", "question": "How long?", "choices": CHOICES}
        self.change_saved_chat(CHAT, asked, asked)
        self.start()
        chat = self.listed_chats()[CHAT]
        self.assertEqual({name: chat[name] for name in asked}, asked)
        response = self.request("POST", f"/tasks/{CHAT}/reply", json={"choice": 1, "turn_id": chat["current_turn_id"]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.runner.assert_called_once_with(CHAT, QUESTION, session_id=SESSION, reply=CHOICES[1])
        self.assertEqual(self.saved_chat(CHAT)["turns"][0]["question"], "How long?")

    def test_a_message_sent_while_the_chat_worked_waits_behind_its_question(self):
        """The queue entry names the turn that ran and the command; both survive a restart, and so does the question."""
        self.start()
        server.update_task(CHAT, status="running")
        response = self.request("POST", f"/tasks/{CHAT}/continue",
                                json={"message": "/compact", "command": "compact", "queue": True})
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        server.update_task(CHAT, status="waiting_for_input", question="How long?", choices=CHOICES)
        asked_in = server.state.tasks[CHAT]["current_turn_id"]
        waiting = json.loads((self.data / "message_queue.json").read_text(encoding="utf-8"))
        self.assertEqual([(entry["command"], entry["sent_during_turn_id"]) for entry in waiting], [("compact", asked_in)])
        self.start()
        self.assertEqual(server.state.message_queue, waiting)
        response = self.request("POST", f"/tasks/{CHAT}/reply", json={"choice": 0, "turn_id": asked_in})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.runner.assert_called_once_with(CHAT, QUESTION, session_id=SESSION, reply=CHOICES[0])
        self.assertEqual(server.state.message_queue, waiting)

    def test_the_picked_permission_mode_is_saved_beside_the_last_choice(self):
        path = self.data / "last_chat_settings.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.start()
        self.assertEqual(self.request("GET", "/chat-options").json["new_chat_permission_mode"], "default")
        response = self.request("POST", "/chat-options/new-chat", json={"permission_mode": "read-only"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.start()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**saved, "permission_mode": "read-only"})
        options = self.request("GET", "/chat-options").json
        self.assertEqual((options["new_chat_permission_mode"], options["new_chat_settings"]), ("read-only", saved))

    def test_a_chat_past_its_time_is_not_deleted_by_the_first_pass_after_the_update(self):
        """0.6.0 noted no warning, so the chat first shows one; the note is still there after a restart."""
        old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
        self.change_saved_chat(RUN_CHAT, {"created_at": old, "updated_at": old})
        self.start()
        self.assertEqual(server.delete_expired_chats(), [])
        noted = server.state.tasks[RUN_CHAT][server.retention.WARNED_SINCE]
        self.start()
        chats = self.listed_chats()
        self.assertEqual(set(chats), {CHAT, RUN_CHAT})
        self.assertEqual(chats[RUN_CHAT][server.retention.WARNED_SINCE], noted)
        self.assertIsNotNone(chats[RUN_CHAT]["deletion_warning"])
        self.assertIsNone(chats[CHAT]["deletion_warning"])

    def test_a_schedule_in_a_new_mode_is_saved_beside_the_old_one(self):
        self.start()
        old = self.schedules.schedules()
        added = self.add_schedule()
        self.start()
        rows = {row["id"]: row for row in self.schedules.schedules()}
        self.assertEqual(rows, {SCHEDULE: old[0], added["id"]: added})
        self.assertEqual(rows[added["id"]]["mode"], "auto-review")

    def add_schedule(self):
        """Save a schedule in a mode that 0.6.0 did not offer for one."""
        return self.schedules.save({"name": "Evening check", "prompt": "Check the porch light.", "mode": "auto-review",
                                    "spec": {"kind": "cron", "expression": "0 19 * * *"}}, owner=True, now=time.time())

    def test_the_skills_folder_comes_beside_what_is_there(self):
        kept = [server.paths.codex_home / "skills" / "installed" / "SKILL.md", server.paths.addon_config_root / "AGENTS.md"]
        for path in kept:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Kept\n", encoding="utf-8")
        self.start()
        loaded = server.paths.codex_home / "skills" / "owner" / STARTER_SKILL / "SKILL.md"
        self.assertTrue(loaded.is_file())
        loaded.write_text("The owner's text\n", encoding="utf-8")
        self.start()
        self.assertEqual((self.skills / STARTER_SKILL / "SKILL.md").read_text(encoding="utf-8"), "The owner's text\n")
        self.assertEqual([path.read_text(encoding="utf-8") for path in kept], ["Kept\n"] * len(kept))

    def test_going_back_with_the_backup_and_updating_again_loses_nothing(self):
        """The backup holds /data of 0.6.0. The other folders stay as 0.7 left them, so 0.7 must not change what was there.

        The skills folder stays too, the harder case: the restored data no longer says that the first skill was added.
        """
        chosen = self.share / "project"
        outside = [server.paths.config_root / "configuration.yaml", server.paths.config_root / ".codex" / "memory" / "MEMORY.md",
                   server.paths.addon_config_root / "AGENTS.md", server.paths.codex_workdir / "notes.md", chosen / "plan.md"]
        for path in outside:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Kept\n", encoding="utf-8")
        old_chat = self.saved_chat(CHAT)
        backup = self.data.parent / "backup"
        shutil.copytree(self.data, backup, symlinks=True)

        self.add_options(working_folder=str(chosen), simultaneous_chats=3, terminal=True)
        self.start()
        self.assertEqual(server.codex_workdir(), str(chosen))
        self.add_schedule()
        for path, body in (("/chat-options/new-chat", {"permission_mode": "read-only"}),
                           (f"/tasks/{CHAT}/continue", {"message": "/compact", "command": "compact"})):
            response = self.request("POST", path, json=body)
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        skill = self.skills / STARTER_SKILL / "SKILL.md"
        skill.write_text("The owner's text\n", encoding="utf-8")
        self.assertEqual([path.read_text(encoding="utf-8") for path in outside], ["Kept\n"] * len(outside))

        shutil.rmtree(self.data)
        shutil.copytree(backup, self.data, symlinks=True)
        self.start()
        self.assertEqual(set(self.listed_chats()), {CHAT, RUN_CHAT})
        self.assertEqual(server.state.tasks[CHAT], old_chat)
        self.assertEqual([row["id"] for row in self.schedules.schedules()], [SCHEDULE])
        self.assertEqual(self.schedules.runs(), [self.run_row])
        self.assertEqual(self.request("GET", "/chat-options").json["new_chat_permission_mode"], "default")
        self.assertEqual(server.codex_workdir(), str(server.paths.codex_workdir))
        self.assertEqual(skill.read_text(encoding="utf-8"), "The owner's text\n")
        self.assertEqual([path.read_text(encoding="utf-8") for path in outside], ["Kept\n"] * len(outside))


if __name__ == "__main__":
    unittest.main()
