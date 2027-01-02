"""The split of the task records and snapshot helpers: task_records.py never imports server,
every name a test replaces on server reaches the moved code at the moment of the call,
and legacy records and snapshots keep their exact fields and order.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
from app_folders import isolated_app_folders
from chat_stores import own_runners
import message_stop
import task_records

WORKER = Path(__file__).resolve().parents[1]
SESSION_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"

MOVED_NAMES = (
    "save_task_index", "load_task_index", "restore_saved_task", "stored_secret_diff",
    "expire_saved_approvals", "write_task_log", "get_task_dir", "no_turn_checks",
    "atomic_json_write", "new_turn", "parse_command", "turn_command", "command_fields",
    "check_command", "get_run_dir", "session_rollout_path", "session_available",
    "public_check", "retention_context", "task_payload", "update_task",
    "normalize_title", "save_task_fields",
    "task_cancellation_requested", "_active_task_ids_locked", "_ordered_active_ids_locked",
    "full_locked", "working_chats_locked", "active_task_id", "active_task_count",
    "file_hash", "config_entries", "create_snapshot", "secret_file_path",
    "codex_backup_dir", "private_writable_root", "chat_files_dir",
    "prepare_chat_files_dir", "_visible_part", "chat_files", "open_chat_file",
    "safe_relative_path", "copied_files", "drop_credential_backups",
    "secret_config_path", "forget_secret_diffs",
)


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing task_records leaves the name server out of sys.modules."""
        code = ("import sys; sys.path.insert(0, %r); "
                "import task_records; "
                "raise SystemExit(1 if 'server' in sys.modules else 0)") % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class RolloutLookupTests(unittest.TestCase):
    """The TaskRecords rollout entry point delegates to the plain lookup of the module, with CODEX_HOME."""

    def test_the_entry_point_finds_the_session_through_the_plain_lookup(self):
        """The method reads CODEX_HOME at the moment of the call, answers what the plain lookup answers, and
        calls the module's plain function when a test replaces it."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            home = root / "codex"
            rollout = home / "sessions" / "2026" / "09" / "22" / f"rollout-2026-09-22T12-20-55-{SESSION_ID}.jsonl"
            rollout.parent.mkdir(parents=True)
            rollout.write_text("", encoding="utf-8")
            unknown = uuid.uuid4().hex
            with patch.object(server.paths, "codex_home", home):
                self.assertEqual(server.session_rollout_path(SESSION_ID), rollout)
                self.assertTrue(server.session_available(SESSION_ID))
                self.assertIsNone(server.session_rollout_path(unknown))
                self.assertFalse(server.session_available(unknown))
            seen: list[tuple[Path, str]] = []

            def fake_lookup(codex_home, session_id):
                """Record its two inputs and answer with a marker of its own, whatever the folders hold."""
                seen.append((codex_home, session_id))
                return root / "marked.jsonl"

            with (patch.object(server.paths, "codex_home", home),
                  patch.object(task_records, "session_rollout_path", fake_lookup)):
                self.assertEqual(server.session_rollout_path(SESSION_ID), root / "marked.jsonl")
                self.assertEqual(seen, [(home, SESSION_ID)])
                self.assertTrue(server.session_available(SESSION_ID))


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names reach the moved task record helpers at the moment of the call."""

    def test_each_replaced_name_reaches_the_moved_code(self):
        """Folders, task state, lock, limit, and redact replacements take effect through server."""
        value = uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            tasks_dir = root / "alt_tasks"
            config_dir = root / "alt_config"
            config_dir.mkdir()
            (config_dir / "automations.yaml").write_text("- alias: porch\n", encoding="utf-8")
            (config_dir / "secrets.yaml").write_text(f"note: {value}\n", encoding="utf-8")
            run_dir = root / "alt_run"
            run_dir.mkdir()

            class SpyLock:
                def __init__(self):
                    self._inner = threading.RLock()
                    self.entered = 0

                def __enter__(self):
                    self.entered += 1
                    return self._inner.__enter__()

                def __exit__(self, *args):
                    return self._inner.__exit__(*args)

            spy_lock = SpyLock()
            custom_tasks = {
                "chat-1": {"task_id": "chat-1", "status": "running", "turns": []},
                "chat-2": {"task_id": "chat-2", "status": "queued", "turns": []},
            }

            with ExitStack() as stack:
                stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
                stack.enter_context(patch.object(server.paths, "config_root", config_dir))
                stack.enter_context(patch.object(server.task_records_engine, "get_run_dir", return_value=run_dir))
                stack.enter_context(patch.object(server.state, "tasks", custom_tasks))
                stack.enter_context(patch.object(server.state, "lock", spy_lock))
                stack.enter_context(own_runners(server))
                stack.enter_context(patch.object(server.state, "running_processes", {}))
                stack.enter_context(patch.object(server.model_settings_engine, "simultaneous_chats", return_value=3))
                stack.enter_context(patch.object(server, "redact", lambda text: text.replace(value, "[masked]")))

                self.assertEqual(server.get_task_dir("chat-1"), tasks_dir / "chat-1")
                self.assertEqual(server.chat_files_dir("chat-1"), tasks_dir / "chat-1" / server.CHAT_FILES_DIR)
                self.assertEqual(server.active_task_id(), "chat-1")
                self.assertEqual(server.active_task_count(), 2)
                self.assertGreaterEqual(spy_lock.entered, 2)
                with server.state.lock:
                    self.assertFalse(server.full_locked("chat-3"))
                server.write_task_log("chat-1", "worker", f"seen {value}")
                log_text = (tasks_dir / "chat-1" / "codex.log").read_text(encoding="utf-8")
                self.assertIn("[masked]", log_text)
                self.assertNotIn(value, log_text)

                snapshot = server.create_snapshot("chat-1")
                self.assertEqual(Path(snapshot["path"]).parent, run_dir)
                self.assertEqual(snapshot["file_count"], 1)


class LegacyRecordAndSnapshotTests(unittest.TestCase):
    """Legacy task records keep every field on reload, and snapshots keep exact shape and field order."""

    def test_legacy_task_record_written_before_move_keeps_every_field(self):
        """Loading a pre-history task.json preserves all original fields and rebuilds legacy turns."""
        turn_id = uuid.uuid4().hex
        value = uuid.uuid4().hex
        legacy = {
            "task_id": "20261001T120000Z-a1b2c3d4",
            "prompt": "Check the porch light",
            "created_at": "2026-10-01T12:00:00+00:00",
            "updated_at": "2026-10-01T12:05:00+00:00",
            "status": "completed",
            "summary": "Porch light is off.",
            "details": "Checked entity state.",
            "question": "",
            "choices": [],
            "started_at": "2026-10-01T12:00:01+00:00",
            "completed_at": "2026-10-01T12:05:00+00:00",
            "returncode": 0,
            "changes": {"added": [], "changed": ["automations.yaml"], "deleted": []},
            "validation_errors": [],
            "lovelace_results": [],
            "error": "",
            "attachments": [],
            "config_check": {"result": "skipped", "errors": "", "warnings": ""},
            "recovery_files": [],
            "backups": [],
            "verification": [{
                "kind": "dashboard",
                "permission_scope": ["states"],
                "permission_grants": ["read"],
                "permission_decision": {"approved": [{"label": "Read states", "raw": value}]},
            }],
            "verification_attachments": [],
            "approvals": [],
            "reply_history": [{"reply": "Check garage too", "at": "2026-10-01T12:02:00+00:00"}],
            "current_turn_id": turn_id,
            "session_id": SESSION_ID,
            "title": "Porch light",
            "pinned": True,
        }
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            tasks_dir = root / "tasks"
            task_dir = tasks_dir / legacy["task_id"]
            task_dir.mkdir(parents=True)
            (task_dir / "task.json").write_text(json.dumps(legacy), encoding="utf-8")

            stack.enter_context(patch.dict(server.state.tasks, clear=True))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server.paths, "task_state_file", root / "index.json"))
            stack.enter_context(patch.object(server.paths, "config_root", root / "config"))

            server.load_task_index()
            loaded = server.state.tasks[legacy["task_id"]]
            for key, expected in legacy.items():
                self.assertEqual(loaded[key], expected, key)

            full = server.task_payload(loaded, private=True)
            for key, expected in legacy.items():
                self.assertEqual(full[key], expected, key)
            self.assertTrue(full["history_incomplete"])
            self.assertEqual([t["turn_id"] for t in full["turns"]], ["legacy", turn_id])
            self.assertTrue(all(t["legacy"] for t in full["turns"]))

            public = server.task_payload(loaded, private=False)
            self.assertNotIn("permission_scope", public["verification"][0])
            self.assertEqual(public["verification"][0]["permission_decision"]["approved"],
                             [{"label": "Read states"}])

            summary = server.task_payload(loaded, summary=True)
            self.assertEqual(list(summary.keys()), [
                "task_id", "title", "status", "created_at", "updated_at", "summary", "question",
                "pinned", "archived", "unread", "deletion_warning", "can_continue", "permission_required",
            ])

    def test_snapshot_and_checks_keep_exact_shape_and_field_order(self):
        """create_snapshot and no_turn_checks keep their exact key order and sorted archive contents."""
        value = uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            config_dir = root / "config"
            tasks_dir = root / "tasks"
            run_dir = tasks_dir / "chat-1" / "turns" / "turn-1"
            (config_dir / "packages").mkdir(parents=True)
            (config_dir / ".storage").mkdir(parents=True)
            (config_dir / "scripts.yaml").write_text("a: 1\n", encoding="utf-8")
            (config_dir / "automations.yaml").write_text("[]\n", encoding="utf-8")
            (config_dir / "packages" / "lights.yaml").write_text("light: []\n", encoding="utf-8")
            (config_dir / "secrets.yaml").write_text(f"note: {value}\n", encoding="utf-8")
            (config_dir / ".storage" / "auth").write_text(value, encoding="utf-8")
            run_dir.mkdir(parents=True)

            stack.enter_context(patch.object(server.paths, "config_root", config_dir))
            stack.enter_context(patch.object(server, "task_root", return_value=tasks_dir))
            stack.enter_context(patch.object(server.task_records_engine, "get_run_dir", return_value=run_dir))

            snapshot = server.create_snapshot("chat-1")
            self.assertEqual(list(snapshot.keys()), ["path", "file_count", "created_at"])
            self.assertEqual(snapshot["file_count"], 3)
            with tarfile.open(snapshot["path"]) as archive:
                self.assertEqual(archive.getnames(), ["automations.yaml", "packages/lights.yaml", "scripts.yaml"])

        checks = server.no_turn_checks()
        self.assertEqual(list(checks.keys()),
                         ["validation_errors", "config_check", "recovery_files", "lovelace_results"])
        self.assertEqual(list(checks["config_check"].keys()), ["result", "errors", "warnings"])


class InterruptedTaskTests(unittest.TestCase):
    """A start of the app reports each task that the restart cut off, once, and says when it ended."""

    def setUp(self):
        """Give the worker its own folders, no tasks, and no wait between two tries of an event."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_app_folders(server, root))
        self.enterContext(patch.dict(server.state.tasks, clear=True))
        self.enterContext(patch.object(message_stop, "START_EVENT_RETRY_SECONDS", 0))

    def start(self, send):
        """Run main() with only its loading of the saved chats, and let the events go out through send."""
        def load_only(_data_root, *, load_chats, **_steps):
            for load in load_chats:
                load()
            return "held"  # main() serves the page at once and returns.

        server.state.tasks.clear()
        with (patch.object(server.start_files, "prepare_worker", load_only), patch.object(server, "startup_notice", ""),
              patch.object(server, "make_worker_undumpable", return_value=True), patch.object(server.app, "run"),
              patch.object(server, "fire_ha_event", side_effect=send)):
            server.main()
            for thread in threading.enumerate():
                if thread.name == "start-events":
                    thread.join(timeout=10)
                    self.assertFalse(thread.is_alive())

    def save(self, name, status, *, index_only=False, completed_at=None, updated_at=None):
        """Save one task as an earlier run left it, in its own file or in the index only; return its turn's id.

        `completed_at` and `updated_at` join the saved record when given, and `completed_at` also joins its turn.
        A field left out holds no key; one saved with "" is the empty time open_turn leaves at the task level.
        """
        turn_id = uuid.uuid4().hex
        task = {"task_id": name, "status": status, "summary": "", "current_turn_id": turn_id}
        for field, value in (("completed_at", completed_at), ("updated_at", updated_at)):
            if value is not None:
                task[field] = value
        if index_only:
            server.paths.task_state_file.parent.mkdir(parents=True, exist_ok=True)
            server.paths.task_state_file.write_text(json.dumps({name: task}), encoding="utf-8")
        else:
            folder = server.get_task_dir(name)
            folder.mkdir(parents=True)
            turn = {"turn_id": turn_id, "status": status}
            if completed_at is not None:
                turn["completed_at"] = completed_at
            (folder / "task.json").write_text(json.dumps(
                {**task, "prompt": "Check the porch", "turns": [turn]}), encoding="utf-8")
        return turn_id

    def test_a_start_sends_one_failed_event_for_each_task_that_was_cut_off(self):
        """Home Assistant refuses the first try; a second start has nothing left to send."""
        rows = (("queued", "queued", False, True), ("running", "running", False, True),
                ("completed", "completed", False, False), ("waiting", "waiting_for_input", False, False),
                ("index only", "running", True, True))
        turns = {name: self.save(name, status, index_only=index_only) for name, status, index_only, _sent in rows}
        tries, events = [], []

        def send(event, data):
            tries.append(event)
            if len(tries) == 1:
                return False, "no answer yet"
            events.append((event, data))
            return True, "ok"

        self.start(send)
        for name, status, _index_only, sent in rows:
            with self.subTest(name):
                found = [(event, data["status"], data["turn_id"], data["summary"])
                         for event, data in events if data["task_id"] == name]
                task = server.state.tasks[name]
                self.assertEqual(task["status"], "failed" if sent else status)
                self.assertEqual(found, [("codex_cli_task_result", "failed", turns[name], task["summary"])] if sent else [])
        events.clear()
        self.start(send)
        self.assertEqual(events, [])

    def test_an_event_that_never_goes_out_is_logged(self):
        self.save("porch", "running")
        with patch("builtins.print") as printed:
            self.start(lambda _event, _data: (False, "no answer"))
        self.assertTrue(any("porch" in str(line) and "no answer" in str(line) for line in printed.call_args_list))

    def test_a_cut_task_says_when_it_ended_in_its_record_and_in_its_event(self):
        """One start loads every saved chat of the table; the event it sends and the record it leaves say when it ended.

        A chat the restart cut off ends there: it takes the time of its last saved update, or the time of this start
        when it saved none, in its own record and in its event, and in its turn too when it holds one, since a chat
        saved in the index alone holds no turns. A time the record already held is not kept, since a turn that was
        still working has no end of its own. A chat that had ended keeps the time it saved, and one that waits for
        its answer keeps none.
        """
        saved_at = "2026-03-04T04:05:06+00:00"  # The time an earlier run last saved for this chat.
        cut_at = "2026-03-04T05:06:07+00:00"    # What this start answers as now, for a chat that saved no time.
        held_at = "2026-03-04T03:04:05+00:00"   # An end time a record of a chat that was still working holds.
        # name, saved status, index only, saved completed_at, saved updated_at, one event, status after, time after
        # The chat saved in the index comes last, since save() writes that one chat into the index file.
        rows = (
            ("cut while running", "running", False, "", saved_at, True, "failed", saved_at),
            ("cut while queued", "queued", False, None, None, True, "failed", cut_at),
            ("cut with a time of its own", "running", False, held_at, saved_at, True, "failed", saved_at),
            ("ended before the restart", "completed", False, saved_at, saved_at, False, "completed", saved_at),
            ("waiting for its answer", "waiting_for_input", False, "", saved_at, False, "waiting_for_input", ""),
            ("cut in the index only", "running", True, None, None, True, "failed", cut_at),
        )
        for name, status, index_only, completed, updated, _sent, _after, _time in rows:
            self.save(name, status, index_only=index_only, completed_at=completed, updated_at=updated)
        events: list[tuple[str, str, str]] = []

        def send(_event, data):
            events.append((data["task_id"], data["status"], data["completed_at"]))
            return True, "ok"

        with patch.object(server, "utc_now", return_value=cut_at):
            self.start(send)
        # The index holds every chat of this start, and keeps the fields that say when a chat ended.
        index = json.loads(server.paths.task_state_file.read_text(encoding="utf-8"))
        for name, _status, index_only, completed, _updated, sent, status, ended in rows:
            with self.subTest(name):
                task = server.state.tasks[name]
                self.assertEqual((task.get("status"), task.get("completed_at")), (status, ended),
                                 f"{name}: the record must say when the chat ended")
                self.assertEqual([event for event in events if event[0] == name],
                                 [(name, "failed", ended)] if sent else [],
                                 f"{name}: the event of this start must carry the time the chat ended")
                self.assertEqual((index[name].get("status"), index[name].get("completed_at")), (status, ended),
                                 f"{name}: the task index must say when the chat ended")
                if index_only:
                    continue  # The index holds no turns, so no turn of this chat can carry the time.
                saved_task = json.loads((server.get_task_dir(name) / "task.json").read_text(encoding="utf-8"))
                self.assertEqual((saved_task.get("status"), saved_task.get("completed_at")), (status, ended),
                                 f"{name}: the saved record must say when the chat ended")
                self.assertEqual(saved_task["turns"][-1]["completed_at"], ended if sent else completed,
                                 f"{name}: the turn must carry the time of its exchange")


class RestoreCutTaskTests(unittest.TestCase):
    """restore_saved_task on its own: what a saved record holds after a start has read it."""

    def test_a_cut_chat_ends_with_a_time_and_the_others_keep_theirs(self):
        """The method itself, on the records of the table, with a clock of its own and no start around it.

        A chat that was queued or running ends here and takes the time of its last saved update, or the time the
        clock answers when the record saved none, in the record and in its turn. The other two keep what they saved:
        a chat that ended holds its own time, and one that waits for its answer holds none.
        """
        saved_at = "2026-03-04T04:05:06+00:00"  # The time the chat's last saved update carried.
        start_at = "2026-03-04T05:06:07+00:00"  # What the clock answers now, for a record that saved no time.
        # name, saved status, saved completed_at, saved updated_at, status after, time after
        rows = (
            ("running", "running", "", saved_at, "failed", saved_at),
            ("queued with no time", "queued", None, None, "failed", start_at),
            ("waiting for its answer", "waiting_for_input", "", saved_at, "waiting_for_input", ""),
            ("already ended", "completed", saved_at, saved_at, "completed", saved_at),
        )
        with patch.object(server, "utc_now", return_value=start_at):
            for name, status, completed, updated, after, ended in rows:
                with self.subTest(name):
                    task = {"task_id": name, "status": status, "current_turn_id": "t",
                            "turns": [{"turn_id": "t", "status": status}]}
                    for field, value in (("completed_at", completed), ("updated_at", updated)):
                        if value is not None:
                            task[field] = value
                            if field == "completed_at":
                                task["turns"][0][field] = value
                    server.restore_saved_task(name, task)
                    self.assertEqual((task["status"], task.get("completed_at")), (after, ended),
                                     f"{name}: the record must say when the chat ended")
                    self.assertEqual(task["turns"][0].get("completed_at"), ended,
                                     f"{name}: the turn must carry the time of its exchange")


if __name__ == "__main__":
    unittest.main()
