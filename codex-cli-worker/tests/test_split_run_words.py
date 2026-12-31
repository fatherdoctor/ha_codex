"""The split of the run words: run_words.py never imports server, and every name a test replaces reaches the moved
code at the moment of the call, on server or where the name stands now.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, call, patch

from test_server import server  # First: it puts the worker's folder on sys.path.
import media_files  # noqa: E402
import task_records  # noqa: E402
import uploads  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "SCHEDULING_PARAGRAPH",
    "RULES_POINTER",
    "UNATTENDED_NOTE",
    "PERMISSIONS_CHANGED",
    "EXCHANGE_INFO_CHANGED",
    "SESSION_EXCHANGE_KEYS",
    "EXCHANGE_INFO_CACHE_MAX",
    "SessionDetails",
    "_document_attachment_note",
    "_image_attachment_note",
    "attached_image_note",
    "backup_instructions",
    "old_config_note",
    "builtin_instructions",
    "with_builtin_instructions",
    "build_page_instructions",
    "rules_stamp",
    "owner_instructions_revision",
    "owner_instructions_note",
    "chat_files_note",
    "permissions_note",
    "exchange_info",
    "session_details_revision",
    "_stat_sig",
    "_exchange_info_env_signature",
    "cached_exchange_info",
    "record_exchange_info_read",
    "clear_exchange_info_cache",
    "page_message",
)


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        code = (
            "import sys; sys.path.insert(0, %r); "
            "import run_words; "
            "raise SystemExit(1 if 'server' in sys.modules else 0)"
        ) % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the worker read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """Replaced names of server and of the run-words instance take effect in run_words at the moment of the call."""

    def test_replaced_server_names_reach_run_words(self):
        value = uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            agents_file = root / "AGENTS.md"
            agents_file.write_text(f"rules-{value}", encoding="utf-8")

            with ExitStack() as stack:
                stack.enter_context(patch.object(server, "_PAGE_INSTRUCTIONS_TEMPLATE",
                                                 f"Page @@WORKDIR@@ @@SCHEDULING_PARAGRAPH@@{value}"))
                stack.enter_context(patch.object(server, "BUILTIN_INSTRUCTIONS", f"Work in @@WORKDIR@@ {value}"))
                stack.enter_context(patch.object(server.start_files_engine, "working_folder", lambda: root / "work"))
                self.assertEqual(server.builtin_instructions(), f"Work in {root / 'work'} {value}")
                self.assertIn(f"Page {root / 'work'}", server.build_page_instructions())
                self.assertIn(value, server.build_page_instructions())

            with ExitStack() as stack:
                stack.enter_context(patch.object(server.paths, "agents_path", agents_file))
                self.assertIsNotNone(server.owner_instructions_revision())
                self.assertIn(str(agents_file), server.owner_instructions_note())

            with ExitStack() as stack:
                engine = server.run_words_engine
                stack.enter_context(patch.object(engine, "backup_instructions", lambda _dir: f"backup-{value}"))
                stack.enter_context(patch.object(engine, "attached_image_note", lambda _tid: f"attach-{value}"))
                stack.enter_context(patch.object(engine, "build_page_instructions", lambda: f"rules-{value}"))
                info = server.exchange_info(f"task-{value}", root / "b", include_rules=True, permissions="read")
            self.assertEqual(info["backups"], f"backup-{value}")
            self.assertEqual(info["attachments"], f"attach-{value}")
            self.assertEqual(info["rules"], f"rules-{value}")

            cache: dict = {}
            with ExitStack() as stack:
                stack.enter_context(patch.object(server.state, "exchange_info_cache", cache))
                stack.enter_context(
                    patch.object(
                        server.run_words_engine,
                        "exchange_info",
                        lambda tid, bdir, include_rules=False, permissions="": {
                            "task_id": tid,
                            "owner_instructions": f"oi-{value}",
                        },
                    )
                )
                details = server.cached_exchange_info(f"task-{value}", None)
                self.assertEqual(details.info["owner_instructions"], f"oi-{value}")
                self.assertIn(f"task-{value}", cache)
                server.clear_exchange_info_cache(f"task-{value}")
                self.assertNotIn(f"task-{value}", cache)


class DirectCallTests(unittest.TestCase):
    """RunWords reaches the plain helpers of task_records and uploads, and the store, at the moment of the call."""

    def test_replaced_helpers_and_store_reach_run_words(self):
        value = uuid.uuid4().hex
        task_id = f"task-{value}"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            document = root / "notes.txt"
            document.write_text("hello", encoding="utf-8")
            turn = {"prompt_attachments": [{"kind": "file", "path": document.name}]}
            cases = (
                # label, the module, the helper, its replacement, the call, the text its answer holds
                ("the files folder", task_records, "chat_files_dir", lambda _task_dir: root,
                 lambda: server.chat_files_note(task_id), f"{root}/"),
                ("the writable root", task_records, "private_writable_root", lambda folder, _task_root: [str(folder)],
                 lambda: server.chat_files_note(task_id), f"{root / task_id}/"),
                ("the attachment folder", uploads, "attachment_base", lambda *_args: root,
                 lambda: server._document_attachment_note(task_id, turn), str(document)),
            )
            for label, module, name, replacement, read, expected in cases:
                with (self.subTest(case=label), patch.object(server, "task_root", return_value=root),
                      patch.object(module, name, replacement)):
                    self.assertIn(expected, read())

        for notes, writes in ((None, []), ({}, [call(task_id, {"told_exchange_info": value}, touch=True)])):
            with (self.subTest(read=notes is not None), patch.object(server.store, "update") as update,
                  patch.object(server.ha_data, "exchange_info_read", return_value=notes)):
                server.record_exchange_info_read(task_id, value)
                self.assertEqual(update.call_args_list, writes)

    def test_the_folders_are_read_only_when_they_are_needed(self):
        """The task root is read only for a real folder, and the task's folder only for a record without a store."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            folder = root / "folder"
            folder.mkdir()
            link = root / "link"
            link.symlink_to(folder, target_is_directory=True)
            task_root = Mock(return_value=root)
            for label, path, expected, reads in (("a link", link, [], 0), ("no folder", root / "gone", [], 0),
                                                 ("a folder", folder, [str(folder)], 1)):
                with self.subTest(case=label):
                    task_root.reset_mock()
                    self.assertEqual(task_records.private_writable_root(path, task_root), expected)
                    self.assertEqual(task_root.call_count, reads)

            task_dir = Mock(return_value=folder)
            for record, expected, reads in (
                    ({"store": "data"}, server.paths.attachments_root / "chat", 0),
                    ({"store": "media"}, media_files.files_root(server.paths.codex_workdir), 0),
                    ({}, folder, 1)):
                with self.subTest(record=record):
                    task_dir.reset_mock()
                    self.assertEqual(uploads.attachment_base(server.paths, task_dir, "chat", record), expected)
                    self.assertEqual(task_dir.call_count, reads)


if __name__ == "__main__":
    unittest.main()
