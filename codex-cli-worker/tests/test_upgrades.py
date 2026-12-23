"""An update from 0.6.0 keeps the chats, the schedules, the options, the sign-in and the waiting messages.

fixtures/data_0_6_0.json holds the files that 0.6.0 leaves in /data, one key for each file, with invented content.
Its @CREATED@ and @COMPLETED@ become times just before the test runs, and the schedules database is made here with
the SQL of 0.6.0, so no fixed date can make a test fail later.

Not covered: the Supervisor's own check of the option values, and a real 0.6.0 image replaced by a newer one.
"""
import contextlib
import io
import json
import secrets
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app_folders import isolated_app_folders
from chat_stores import own_runners
from test_server import server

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

    def start(self):
        """Run the worker's start steps that read or write this data, in its order, with nothing in memory yet."""
        server.tasks.clear()
        server.message_queue.clear()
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

    def test_the_options_are_kept_and_the_policy_accepts_them(self):
        saved = json.loads((self.data / "options.json").read_text(encoding="utf-8"))
        self.start()
        options = server.read_options()
        self.assertEqual({name: options.get(name) for name in saved}, saved)
        self.assertEqual(server.protected_policy.policy_problem(options), "")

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


if __name__ == "__main__":
    unittest.main()
