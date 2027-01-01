"""Per-file backups, the backup list of the app, the optional full snapshot, and backup cleanup."""
from __future__ import annotations

import json
import os
import sys
import tarfile
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from app_server_fixture import StubAppServer
from app_folders import isolated_app_folders
from test_server import server
from chat_stores import own_runners


def sha(path: Path) -> str:
    """The hash the worker records for a file."""
    return server.file_hash(path)


@contextmanager
def audited(watch):
    """Call watch(event, arguments) for each audit event of Python while the block runs, in every thread."""
    active = [True]
    sys.addaudithook(lambda event, arguments: watch(event, arguments) if active else None)  # It cannot be removed.
    try:
        yield
    finally:
        active.clear()


# The paths the Supervisor matches in the app's backup: the app's data folder and the app's own folder, as they
# stand on the host of the archive. The host part in front is made up; only the part from the app's folders on is
# the app's. A run on a box reports the folder names of a real house and what one restore of a skill shows.
DATA_FOLDER = PurePosixPath("/mnt/data/supervisor/apps/data/local_codex_cli")
OWN_FOLDER = PurePosixPath("/mnt/data/supervisor/apps/config/local_codex_cli")
SKILLS_FOLDER = OWN_FOLDER / "skills"


def backup_patterns():
    """The patterns of backup_exclude in config.yaml, in the order the file lists them."""
    config = server.yaml.safe_load(Path(server.__file__).with_name("config.yaml").read_text(encoding="utf-8"))
    return config["backup_exclude"]


def left_out(path, patterns):
    """True when the Supervisor leaves this path out of the app backup.

    It matches every pattern from the right of the whole path with PurePath.match, and it does not enter a folder it
    leaves out: a path is out when it or any folder above it matches a pattern.
    """
    folders = [folder for folder in (path, *path.parents)
               if folder.is_relative_to(DATA_FOLDER) or folder.is_relative_to(OWN_FOLDER)]
    return any(folder.match(pattern) for folder in folders for pattern in patterns)


# The other way the Supervisor may match: the path inside the archive, not the path on the host. There the app's data
# folder and its own folder are the folders "data" and "config", and the path is relative, with nothing in front of
# them. The same rule holds there: the pattern matches from the right, and a folder it leaves out is not entered.
ARCHIVE_FOLDERS = ((DATA_FOLDER, PurePosixPath("data")), (OWN_FOLDER, PurePosixPath("config")))


def left_out_in_the_archive(path, patterns):
    """True when the Supervisor leaves this path out while it matches the path inside the archive."""
    inside = next((archived / path.relative_to(root) for root, archived in ARCHIVE_FOLDERS
                   if path.is_relative_to(root)), None)
    if inside is None:
        return False
    folders = (inside, *inside.parents)
    return any(folder.match(pattern) for folder in folders for pattern in patterns)


# One row for every folder below the data folder that the list names twice, once for each way of matching: the pattern
# for the whole path on the host, the pattern for the path inside the archive, that folder, the same name below the
# app's own folder, and one of the owner's skill folders.
BACKUP_EXCLUDE_ROWS = (
    ("data/*/ha-docs*", "data/ha-docs*",
     DATA_FOLDER / "ha-docs", OWN_FOLDER / "ha-docs", SKILLS_FOLDER / "ha-docs-reader"),
    ("data/*/ha-data*", "data/ha-data*",
     DATA_FOLDER / "ha-data", OWN_FOLDER / "ha-data", SKILLS_FOLDER / "ha-data-audit"),
    ("data/*/.ssh", "data/.ssh",
     DATA_FOLDER / ".ssh", OWN_FOLDER / ".ssh", SKILLS_FOLDER / ".ssh"),
    ("data/*/github", "data/github",
     DATA_FOLDER / "github", OWN_FOLDER / "github", SKILLS_FOLDER / "github"),
)


class BackupExcludeTests(unittest.TestCase):
    """The list the Supervisor reads: the folders it names below the app's data folder go, whether it matches the
    whole path on the host or the path inside the archive, and the app's own folder with the owner's skills stays."""

    def test_each_pattern_names_the_data_folder_and_nothing_of_the_apps_own_folder(self):
        """Every row of the table above, read against the list in config.yaml, in both ways of matching."""
        patterns = backup_patterns()
        # A short form that reaches from the right of the whole path took a folder of the same name below the app's
        # own folder too.
        for short in ("*/ha-docs*", "*/ha-data*", "*/.ssh", "*/github"):
            self.assertNotIn(short, patterns, f"config.yaml still takes the app's own folder out: {short}")
        for whole_path, in_the_archive, below_data, below_own_folder, skill in BACKUP_EXCLUDE_ROWS:
            with self.subTest(whole_path=whole_path, in_the_archive=in_the_archive):
                self.assertIn(whole_path, patterns, f"config.yaml no longer lists {whole_path}")
                self.assertIn(in_the_archive, patterns, f"config.yaml no longer lists {in_the_archive}")
                self.assertTrue(left_out(below_data, patterns), below_data)
                self.assertTrue(left_out(below_data / "one", patterns), below_data)
                self.assertFalse(left_out(below_own_folder, patterns), below_own_folder)
                self.assertFalse(left_out(skill, patterns), skill)
                self.assertTrue(left_out_in_the_archive(below_data, patterns), below_data)
                self.assertTrue(left_out_in_the_archive(below_data / "one", patterns), below_data)
                self.assertFalse(left_out_in_the_archive(below_own_folder, patterns), below_own_folder)
                self.assertFalse(left_out_in_the_archive(skill, patterns), skill)

    def test_the_list_decides_only_inside_the_apps_two_folders(self):
        """A folder above them is not the app's, so no pattern of the list reaches it; the same name inside is.

        The first path is made up: it only shows where the list stops. The rule is the one
        test_attachments.py states for the paths the Supervisor archives.
        """
        patterns = backup_patterns()
        self.assertFalse(left_out(PurePosixPath("/backup/chat_uploads/turn1/picture.png"), patterns))
        self.assertTrue(left_out(DATA_FOLDER / "chat_uploads" / "turn1" / "picture.png", patterns))
        # The archive model only knows the app's two folders: a path of another folder stays in the backup too.
        elsewhere = PurePosixPath("/backup/share/ha-docs")
        self.assertFalse(left_out(elsewhere, patterns))
        self.assertFalse(left_out_in_the_archive(elsewhere, patterns))


class SSHBackupExclusionTests(unittest.TestCase):
    """Keep persistent connection credentials out of Supervisor app archives."""

    def test_ssh_directory_is_pruned_from_app_backup(self):
        """Prune the whole SSH folder: nothing of it and nothing below it enters the archive."""
        patterns = backup_patterns()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "app-data"
            for relative in (".ssh/config", ".ssh/key", ".ssh/nested/key", ".ssh-notes", "tasks/kept.txt"):
                file = data / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("fixture", encoding="utf-8")

            def exclude(info):
                """Prune matching directories before visiting any of their contents."""
                # This model matches the whole path on the host; the way inside the archive is checked in
                # BackupExcludeTests.
                folder = DATA_FOLDER
                if info.name != "data":
                    folder = DATA_FOLDER / PurePosixPath(info.name).relative_to("data")
                return None if left_out(folder, patterns) else info

            with tarfile.open(root / "app.tar", "w") as archive:
                archive.add(data, arcname="data", filter=exclude)
            with tarfile.open(root / "app.tar") as archive:
                names = archive.getnames()
        self.assertIn("data/.ssh-notes", names)
        self.assertIn("data/tasks/kept.txt", names)
        self.assertFalse(any(name == "data/.ssh" or name.startswith("data/.ssh/") for name in names), names)


class CredentialCopyTests(unittest.TestCase):
    """Copies of credential files in the backup folder are removed, whoever wrote them."""

    def setUp(self):
        """Use the folder of one exchange."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.run_dir = Path(self.stack.enter_context(tempfile.TemporaryDirectory())) / "run"
        self.backups = self.run_dir / server.BACKUP_DIR
        self.backups.mkdir(parents=True)

    def copy(self, rel, content):
        """Write a copy into the backup folder as Codex would."""
        path = self.backups / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_credential_copies_are_removed_and_other_copies_stay(self):
        """Copies of secrets.yaml and of files under .storage are deleted; a copy of another file stays."""
        self.copy("secrets.yaml", "token: old\n")
        self.copy(".storage/auth", "{}")
        kept = self.copy("automations.yaml", "x")
        server.drop_credential_backups(self.run_dir)
        self.assertFalse((self.backups / "secrets.yaml").exists())
        self.assertFalse((self.backups / ".storage" / "auth").exists())
        self.assertTrue(kept.exists())


class BackupFolderTests(unittest.TestCase):
    """Where Codex is told to put its copies, and when it is not told at all."""

    def test_backup_folder_follows_the_chat_mode_and_app_option(self):
        cases = (
            ("full-access", "workspace-write", True),
            ("full-access", "read-only", True),
            ("read-only", "workspace-write", False),
            ("read-only", "read-only", False),
            ("default", "workspace-write", True),
            ("default", "read-only", False),
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(server, "task_root", return_value=Path(temp)),
            patch.object(server.full_access, "is_on", return_value=True),
            patch.dict(server.state.tasks, clear=True),
        ):
            for mode, option, expected in cases:
                with self.subTest(mode=mode, option=option):
                    server.state.tasks["chat"] = {"permission_mode": mode}
                    run_dir = Path(temp) / mode / option
                    with patch.object(server, "read_options", return_value={"codex_sandbox": option}):
                        options = server.task_options("chat")
                    server.make_backup_dir("chat", run_dir, options)
                    self.assertEqual((run_dir / "backups").is_dir(), expected)

    def test_folder_depends_on_the_sandbox_and_the_task_folder(self):
        """Codex gets a backup folder only where its sandbox lets it write."""
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            outside = Path(temp) / "config" / "codex_tasks" / "t"
            with patch.object(server.paths, "data_root", data):
                self.assertIsNone(server.codex_backup_dir(outside, "workspace-write"))
                self.assertEqual(server.codex_backup_dir(outside, "danger-full-access"), outside / "backups")

    def test_exchange_info_carries_the_backup_folder_only_when_there_is_one(self):
        """exchange_info gives the backup instruction when a folder is given, and says to make no copies without one."""
        with patch.dict(server.state.tasks, {}, clear=True):
            folder = Path("/data/codex_tasks/t/turns/a/backups")
            backups = server.exchange_info("t", folder)["backups"]
            self.assertIn(f"copy it to {folder} under the same relative path", backups)
            self.assertIn(f"{folder}/automations.yaml", backups)
            self.assertIn("Never copy secrets.yaml", backups)
            self.assertEqual(server.exchange_info("t", None)["backups"],
                             "This message has no backup folder. Make no backup copies.")
            # The folder changes with each message, so the fixed instructions never name one.
            self.assertNotIn("copy it to", server.PAGE_INSTRUCTIONS)

    def test_retention_setting_is_clamped_and_published(self):
        """The retention setting stays within its range and reaches the web UI."""
        cases = ((None, 7), ("x", 7), (0, 1), (2, 2), ("30", 30), (9999, 365))
        for configured, expected in cases:
            with self.subTest(configured=configured):
                self.assertEqual(server.backup_retention_days({"backup_retention_days": configured}), expected)
        with (
            patch.object(server, "read_options", return_value={"backup_retention_days": 2}),
            patch.object(server, "api_token", return_value="test-token"),
        ):
            response = server.app.test_client().get("/chat-options", headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.json["backup_retention_days"], 2)


class ConfigEntriesTests(unittest.TestCase):
    """The files that a full snapshot may hold."""

    def setUp(self):
        """Make a small configuration folder with one file of each kind."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / "config"
        for rel, content in (("automations.yaml", "- alias: old\n"), ("packages/lights.yaml", "light: []\n"),
                             ("www/card.js", "card"), ("notes.log", "log"), ("home-assistant_v2.db", "db"),
                             ("secrets.yaml", "invented: value\n"), (".storage/lovelace", "{}"),
                             ("my_tasks/t/task.json", "{}"), ("my_tasks/t/turns/a/backups/automations.yaml", "- alias: old\n")):
            path = self.config / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        (self.config / "big.yaml").write_bytes(b"#" * (server.SNAPSHOT_MAX_BYTES + 1))
        (self.config / "linked.yaml").symlink_to(self.config / "automations.yaml")
        self.enterContext(patch.object(server.paths, "config_root", self.config))
        self.enterContext(patch.object(server, "task_root", return_value=self.config / "my_tasks"))

    def test_the_archive_leaves_out_links_excluded_and_secret_files(self):
        run_dir = self.root / "run"
        run_dir.mkdir()
        with patch.object(server.task_records_engine, "get_run_dir", return_value=run_dir):
            snapshot = server.create_snapshot("chat")
        with tarfile.open(snapshot["path"]) as archive:
            self.assertEqual(archive.getnames(), ["automations.yaml", "packages/lights.yaml"])
        self.assertEqual(snapshot["file_count"], 2)

    def test_the_task_folder_is_left_out_under_any_name(self):
        """The worker's task files never go into a snapshot; a secret file is listed, and create_snapshot skips it."""
        names = sorted(rel for rel, _path, _stat in server.config_entries(self.config, str(self.config / "my_tasks")))
        self.assertEqual(names, [".storage/lovelace", "automations.yaml", "packages/lights.yaml", "secrets.yaml"])


class RunTests(unittest.TestCase):
    """A whole exchange: Codex's copies, the result, and the steps shown in the chat."""

    def setUp(self):
        """Run against a temporary config tree with Codex and Home Assistant faked."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(isolated_app_folders(server, self.root / "app"))  # the interaction log and others
        self.config = self.root / "config"
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        for name, value in (("task_activity", {}), ("running_processes", {})):
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server.paths, "config_root", self.config))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.config / "codex_tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.options = {"task_timeout_seconds": 30, "auto_save_lovelace": False, "config_check": False}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "codex_env", return_value={}))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.events = []
        self.stack.enter_context(patch.object(
            server, "fire_ha_event", side_effect=lambda _event, data: (self.events.append(data) or True, "")))
        for rel, content in (("automations.yaml", "- alias: old\n"), ("scripts.yaml", "a: 1\n"),
                             (".storage/core.restore_state", '{"data": 1}')):
            path = self.config / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.task_id = "20261002T000000Z-abcdef12"
        self.turn_id = "0123456789abcdef0123456789abcdef"
        # A chat whose thread is from 0.3.2 or earlier: the JSON answers of these stand-ins carry a status and details.
        server.state.tasks[self.task_id] = {
            "task_id": self.task_id, "status": "queued", "current_turn_id": self.turn_id,
            "session_id": "019fc242-910a-7c92-a17d-54c014e19fc4",
            "turns": [{"turn_id": self.turn_id, "message": "Rename the automation", "status": "queued"}],
        }
        self.run_dir = self.config / "codex_tasks" / self.task_id / "turns" / self.turn_id

    def codex(self, *, keep_copy):
        """A fake Codex that edits two files and a Home Assistant that rewrites its own state meanwhile."""
        def change_files():
            if keep_copy:
                (self.run_dir / "backups" / "automations.yaml").write_text("- alias: old\n", encoding="utf-8")
            (self.config / "automations.yaml").write_text("- alias: new\n", encoding="utf-8")
            (self.config / "scripts.yaml").write_text("a: 2\n", encoding="utf-8")
            (self.config / "packages").mkdir(exist_ok=True)
            (self.config / "packages" / "new.yaml").write_text("sensor: []\n", encoding="utf-8")
            (self.config / ".storage" / "core.restore_state").write_text('{"data": 2}', encoding="utf-8")

        file_change = {"id": "item_0", "type": "fileChange", "status": "completed", "changes": [
            {"path": str(self.config / "scripts.yaml"), "kind": {"type": "update"}},
            {"path": str(self.config / "packages" / "new.yaml"), "kind": {"type": "add"}},
        ]}
        process = StubAppServer(
            "019fc242-910a-7c92-a17d-54c014e19fc4",
            {"status": "completed", "summary": "Renamed", "question": "", "details": "Notes"},
            items=[file_change], on_turn=change_files,
        )
        return patch.object(server.subprocess, "Popen", return_value=process)

    def steps(self):
        """The kind, text, and status of the steps recorded for the exchange."""
        with server.state.lock:
            return [(step["kind"], step["text"], step["status"]) for step in server.state.task_activity[self.task_id]["steps"]]

    def test_per_file_copies_are_kept_and_not_judged(self):
        """By default no archive is made; Codex's copies stay in the folder and the turn carries no verdict on them."""
        recorded = []
        keep = server.ha_data.set_exchange_info
        with self.codex(keep_copy=True), \
             patch.object(server.ha_data, "set_exchange_info", side_effect=lambda *a: (recorded.append(a), keep(*a))):
            server.run_task(self.task_id, "Rename the automation")
        task = server.state.tasks[self.task_id]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["changes"], {"added": [], "changed": [], "deleted": []})
        saved = self.run_dir / "backups" / "automations.yaml"
        self.assertEqual(saved.read_text(encoding="utf-8"), "- alias: old\n")
        self.assertNotIn("backups", task)
        self.assertNotIn("backups", task["turns"][0])
        self.assertNotIn("backups", self.events[-1])
        self.assertNotIn("unchecked_edits", task)
        self.assertEqual(task["details"], "Notes")
        self.assertFalse((self.run_dir / server.SNAPSHOT_FILE).exists())
        self.assertNotIn("snapshot", task)
        for name in (server.BASELINE_FILE, "manifest-after.json", "changes.json"):
            self.assertFalse((self.run_dir / name).exists(), name)
        # The backup folder reaches Codex through exchange_info; the message holds only the user's words.
        self.assertEqual([task_id for task_id, _ in recorded], [self.task_id])
        self.assertIn(f"copy it to {self.run_dir / 'backups'} under", recorded[0][1]["backups"])
        self.assertEqual((self.run_dir / "prompt.txt").read_text(encoding="utf-8"), "Rename the automation")
        self.assertEqual(self.steps(), [
            ("phase", "Starting Codex", "done"),
            ("phase", "Codex is thinking", "done"),
            ("file_change", "Edited scripts.yaml, Added packages/new.yaml", "done"),
            ("phase", "Checking the changes", "done"),
        ])

    def test_a_turn_reads_no_configuration_file(self):
        """With full snapshots off, the app neither lists nor opens the configuration folder around a turn."""
        read = []

        def watch(event, arguments):
            if event in ("open", "os.scandir", "os.listdir") and isinstance(arguments[0], (str, os.PathLike)):
                path = Path(arguments[0])
                if path == self.config or (path.is_relative_to(self.config)
                                           and not path.is_relative_to(self.config / "codex_tasks")):
                    read.append((event, str(path)))

        process = StubAppServer("019fc242-910a-7c92-a17d-54c014e19fc4", {"status": "completed", "summary": "Done"})
        with patch.object(server.subprocess, "Popen", return_value=process), audited(watch):
            server.run_task(self.task_id, "Which lights are on?")
        self.assertEqual(server.state.tasks[self.task_id]["status"], "completed")
        self.assertEqual(read, [])

    def test_full_snapshot_is_archived_and_not_reported(self):
        """With the option on, the archive is made; the answer says nothing about which copies exist."""
        self.options["full_snapshot"] = True
        with self.codex(keep_copy=False):
            server.run_task(self.task_id, "Rename the automation")
        task = server.state.tasks[self.task_id]
        self.assertNotIn("backups", task)
        self.assertEqual(task["details"], "Notes")
        # Files under .storage hold secrets and stay out of the archive (test_secret_guard.py).
        self.assertEqual(task["snapshot"]["file_count"], 2)
        with tarfile.open(self.run_dir / server.SNAPSHOT_FILE) as archive:
            self.assertEqual(sorted(archive.getnames()), ["automations.yaml", "scripts.yaml"])
        self.assertIn(("phase", "Saving a full snapshot of your configuration", "done"), self.steps())

    def test_read_only_runs_get_no_backup_folder(self):
        """A read-only run is given no backup folder and no instruction."""
        self.options["codex_sandbox"] = "read-only"
        with self.codex(keep_copy=False):
            server.run_task(self.task_id, "Rename the automation")
        self.assertFalse((self.run_dir / "backups").exists())
        self.assertNotIn("copy it to", (self.run_dir / "prompt.txt").read_text(encoding="utf-8"))

    def test_a_snapshot_that_fails_is_not_shown_as_done(self):
        """A failed full snapshot stays marked as failed when the exchange itself ends well."""
        self.options["full_snapshot"] = True
        with self.codex(keep_copy=True), patch.object(server, "create_snapshot", side_effect=OSError("disk full")):
            server.run_task(self.task_id, "Rename the automation")
        task = server.state.tasks[self.task_id]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["snapshot_error"], "disk full")
        failed = ("phase", "Saving a full snapshot of your configuration", "failed")
        self.assertIn(failed, self.steps())
        server.finish_activity(self.task_id)
        stored = json.loads((self.run_dir / server.ACTIVITY_FILE).read_text(encoding="utf-8"))
        self.assertIn(failed, [(step["kind"], step["text"], step["status"]) for step in stored["steps"]])

    def test_working_files_are_removed_when_the_exchange_ends(self):
        """A file list that an older version left is deleted after the run while the copies stay."""
        self.run_dir.mkdir(parents=True)
        (self.run_dir / server.BASELINE_FILE).write_text("{}", encoding="utf-8")
        with self.codex(keep_copy=True):
            server._run_background_task(self.task_id, "Rename the automation", None, None)
        self.assertEqual(server.state.tasks[self.task_id]["status"], "completed")
        self.assertFalse((self.run_dir / server.BASELINE_FILE).exists())
        self.assertTrue((self.run_dir / "backups" / "automations.yaml").is_file())
        stored = json.loads((self.run_dir / server.ACTIVITY_FILE).read_text(encoding="utf-8"))
        self.assertTrue(all(step["status"] == "done" for step in stored["steps"]))
        self.assertNotIn("elapsed_ms", stored)


class CleanupTests(unittest.TestCase):
    """Backups are removed once their exchange is older than the retention setting."""

    def setUp(self):
        """Keep three exchanges of one chat, and one chat from before conversation history."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())) / "tasks"
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root))
        self.options = {}
        self.stack.enter_context(patch.object(server, "read_options", side_effect=lambda: dict(self.options)))
        self.old, self.recent, self.current = "a" * 32, "b" * 32, "c" * 32
        self.task_id = "20261002T000000Z-abcdef12"
        server.state.tasks[self.task_id] = {
            "task_id": self.task_id, "status": "completed", "current_turn_id": self.current,
            "updated_at": "2026-10-02T00:00:00+00:00",
            "turns": [
                {"turn_id": self.old, "status": "completed", "completed_at": self.ago(days=8)},
                {"turn_id": self.recent, "status": "completed", "completed_at": self.ago(days=6)},
                {"turn_id": self.current, "status": "waiting_for_input", "completed_at": "", "updated_at": self.ago(days=30)},
            ],
        }
        server.state.tasks["legacy"] = {"task_id": "legacy", "status": "completed", "completed_at": self.ago(days=40), "prompt": "Old"}
        for turn_id in (self.old, self.recent, self.current):
            self.fill(self.root / self.task_id / "turns" / turn_id)
        self.fill(self.root / "legacy")

    @staticmethod
    def ago(**delta):
        """An ISO timestamp the given time before now."""
        return (datetime.now(timezone.utc) - timedelta(**delta)).replace(microsecond=0).isoformat()

    @staticmethod
    def fill(run_dir):
        """Give an exchange every kind of file the worker may have left in it."""
        (run_dir / "backups" / ".storage").mkdir(parents=True)
        (run_dir / "backups" / ".storage" / "lovelace.kitchen").write_text("{}")
        (run_dir / "recovery").mkdir()
        (run_dir / "recovery" / "automations.yaml").write_text("old")
        for name in ("snapshot-before.tar.gz", "manifest-before.json", "manifest-after.json", "prompt.txt", "changes.json"):
            (run_dir / name).write_text("x")

    def names(self, run_dir):
        """The files and folders left in an exchange's folder."""
        return sorted(path.name for path in run_dir.iterdir() if path.name not in {"turns", "task.json"})

    def test_expired_backups_go_and_the_rest_stays(self):
        """Old backups are deleted and marked without moving the chat or touching other files."""
        server.cleanup_backups()
        turns = self.root / self.task_id / "turns"
        self.assertEqual(self.names(turns / self.old), ["changes.json", "prompt.txt"])
        self.assertEqual(self.names(turns / self.recent), ["backups", "changes.json", "prompt.txt", "recovery", "snapshot-before.tar.gz"])
        self.assertEqual(self.names(turns / self.current), ["changes.json", "prompt.txt"])
        self.assertEqual(self.names(self.root / "legacy"), ["changes.json", "prompt.txt"])
        task = server.state.tasks[self.task_id]
        self.assertEqual([turn.get("backups_removed", False) for turn in task["turns"]], [True, False, True])
        self.assertTrue(server.state.tasks["legacy"]["backups_removed"])
        self.assertEqual(task["updated_at"], "2026-10-02T00:00:00+00:00")
        stored = json.loads((self.root / self.task_id / "task.json").read_text(encoding="utf-8"))
        self.assertTrue(stored["turns"][0]["backups_removed"])
        self.assertEqual(stored["updated_at"], "2026-10-02T00:00:00+00:00")
        server.cleanup_backups()
        self.assertEqual(self.names(turns / self.recent), ["backups", "changes.json", "prompt.txt", "recovery", "snapshot-before.tar.gz"])

    def test_the_running_exchange_is_left_alone(self):
        """Nothing of the exchange that is running is removed."""
        server.state.tasks[self.task_id]["status"] = "running"
        server.cleanup_backups()
        turns = self.root / self.task_id / "turns"
        self.assertEqual(len(self.names(turns / self.current)), 7)
        self.assertEqual(self.names(turns / self.old), ["changes.json", "prompt.txt"])
        self.assertNotIn("backups_removed", server.state.tasks[self.task_id]["turns"][2])

    def test_the_setting_decides_how_long_backups_are_kept(self):
        """A shorter retention setting removes more recent backups."""
        self.options["backup_retention_days"] = 5
        server.cleanup_backups()
        turns = self.root / self.task_id / "turns"
        self.assertEqual(self.names(turns / self.recent), ["changes.json", "prompt.txt"])

    def test_a_continued_chat_from_before_history_loses_its_old_archive(self):
        """The chat's own folder is cleaned for early exchanges, also after the chat was continued."""
        newer = "d" * 32
        server.state.tasks["continued"] = {
            "task_id": "continued", "status": "running", "current_turn_id": newer,
            "turns": [
                {"turn_id": "legacy", "created_at": self.ago(days=50), "legacy": True},
                {"turn_id": "legacy-1", "created_at": self.ago(days=45), "completed_at": self.ago(days=40), "legacy": True},
                {"turn_id": newer, "status": "running", "created_at": self.ago(minutes=1)},
            ],
        }
        self.fill(self.root / "continued")
        self.fill(self.root / "continued" / "turns" / newer)
        server.cleanup_backups()
        self.assertEqual(self.names(self.root / "continued"), ["changes.json", "prompt.txt"])
        self.assertEqual(len(self.names(self.root / "continued" / "turns" / newer)), 7)
        task = server.state.tasks["continued"]
        self.assertTrue(task["backups_removed"])
        self.assertFalse(any("backups_removed" in turn for turn in task["turns"]))
        # Early exchanges that are still recent keep their backups and lose only the working files.
        server.state.tasks["younger"] = {"task_id": "younger", "status": "completed", "current_turn_id": newer, "turns": [
            {"turn_id": "legacy", "completed_at": self.ago(days=2), "legacy": True},
            {"turn_id": newer, "status": "completed", "completed_at": self.ago(days=1)},
        ]}
        self.fill(self.root / "younger")
        server.cleanup_backups()
        self.assertEqual(self.names(self.root / "younger"), ["backups", "changes.json", "prompt.txt", "recovery", "snapshot-before.tar.gz"])
        self.assertNotIn("backups_removed", server.state.tasks["younger"])

    def test_a_linked_backup_folder_is_unlinked_not_emptied(self):
        """A link in place of the backup folder is removed without deleting its target."""
        target = self.root.parent / "elsewhere"
        target.mkdir()
        (target / "keep.yaml").write_text("keep")
        run_dir = self.root / self.task_id / "turns" / self.old
        server.remove_run_artifacts(run_dir, ("backups",))
        (run_dir / "backups").symlink_to(target, target_is_directory=True)
        server.cleanup_backups()
        self.assertFalse((run_dir / "backups").exists())
        self.assertTrue((target / "keep.yaml").is_file())

    def test_unusual_task_and_turn_names_are_never_used_as_paths(self):
        """Names that could lead outside the task folder are skipped."""
        server.state.tasks["../escape"] = {"task_id": "../escape", "status": "completed", "completed_at": self.ago(days=40)}
        server.state.tasks[self.task_id]["turns"].append({"turn_id": "../../x", "status": "completed", "completed_at": self.ago(days=40)})
        outside = self.root.parent / "escape"
        self.fill(outside)
        server.cleanup_backups()
        self.assertEqual(len(self.names(outside)), 7)


class ActivityPhaseTests(unittest.TestCase):
    """The worker's own steps and the timer the chat shows while an exchange runs."""

    def setUp(self):
        """Start collecting steps for one running exchange."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "task_activity", {}))
        self.stack.enter_context(own_runners(server))
        server.state.tasks["t"] = {"task_id": "t", "status": "running", "current_turn_id": "turn-1"}
        server.start_activity("t", "turn-1")

    def payload(self):
        """What the activity endpoint would return now."""
        with server.state.lock:
            return server.activity_payload_locked(server.state.task_activity["t"])

    def test_phases_follow_the_start_of_codex(self):
        """The worker's steps close as Codex starts, thinks, and reports its first step."""
        server.start_phase("t", "launch", "Starting Codex")
        self.assertEqual([(s["kind"], s["text"], s["status"]) for s in self.payload()["steps"]],
                         [("phase", "Starting Codex", "running")])
        server.record_activity_event("t", {"type": "thread.started", "thread_id": "x"})
        server.record_activity_event("t", {"type": "turn.started"})
        self.assertEqual([(s["text"], s["status"]) for s in self.payload()["steps"]],
                         [("Starting Codex", "done"), ("Codex is thinking", "running")])
        server.record_activity_event("t", {"type": "item.completed", "item": {"id": "r0", "type": "reasoning", "text": "Looking"}})
        steps = self.payload()["steps"]
        self.assertEqual([(s["text"], s["status"]) for s in steps],
                         [("Starting Codex", "done"), ("Codex is thinking", "done"), ("Looking", "done")])
        self.assertIsInstance(steps[0]["duration_ms"], int)
        server.finish_phase("t", "launch", "never-started")
        self.assertEqual(self.payload()["total"], 3)

    def test_timer_is_reported_only_while_running(self):
        """The running time is sent while the exchange lasts and not afterwards."""
        with patch.object(server.time, "monotonic", return_value=server.state.task_activity["t"]["started"] + 12.5):
            self.assertEqual(self.payload()["elapsed_ms"], 12500)
        server.state.task_activity["t"]["running"] = False
        self.assertNotIn("elapsed_ms", self.payload())

    def test_open_worker_steps_close_with_a_successful_exchange(self):
        """A worker step still open at a successful end is saved as done."""
        server.start_phase("t", "review", "Checking the changes")
        server.state.tasks["t"]["status"] = "completed"
        with tempfile.TemporaryDirectory() as folder, patch.object(server.task_store, "atomic_json_write") as write, \
                patch.object(server, "task_root", return_value=Path(folder)):
            server.finish_activity("t")
        self.assertEqual([step["status"] for step in write.call_args.args[1]["steps"]], ["done"])


if __name__ == "__main__":
    unittest.main()
