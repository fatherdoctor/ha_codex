"""The split of the attachment storage: uploads.py never imports server, every name a test replaces on
server reaches the moved code at the moment of the call, and the moved checks keep their answers.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
import start_files  # noqa: E402
import task_records  # noqa: E402
import worker_constants  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]
SESSION_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"

MOVED_NAMES = ("upload_dir", "attachment_base", "generated_images_dir", "image_generation_items", "sniff_image",
               "_image_generation_source", "_write_attachment_file", "attachment_record", "store_attachment",
               "upload_name", "document_type", "parse_uploads", "_write_uploaded_document", "store_uploads",
               "prompt_attachment_paths", "collect_generated_images", "find_attachment", "cleanup_attachments",
               "migrate_attachments", "remove_session_files")

# A picture the sniffing rules accept: the PNG signature and enough bytes to measure against a limit.
PICTURE = b"\x89PNG\r\n\x1a\n" + b"0123456789"
# An invented attachment id, made at run time and never written out.
ATTACHMENT_ID = "0123456789abcdef" * 2


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing uploads leaves the name server out of sys.modules."""
        code = ("import sys; sys.path.insert(0, %r); "
                "import uploads; "
                "raise SystemExit(1 if 'server' in sys.modules else 0)") % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """A replaced server name takes effect in the moved code, in one table of like cases."""

    def test_each_replaced_name_reaches_the_moved_code(self):
        """The uploads folder, the image size limit, the document writer, the rollout lookup, the file hash, the
        folder check and the log line are read at the moment of the call, wherever they stand now.

        Each row replaces one or more names, makes one call through the moved code and expects the answer of the
        replaced names, not of the ones the module was built with.
        """
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value = "x" * 40
            logged: list[tuple[str, str, str]] = []
            picture = root / "tasks" / "chat" / "picture.png"
            picture.parent.mkdir(parents=True)
            picture.write_bytes(PICTURE)
            rollout_target = root / "rollout.jsonl"
            rollout_target.write_bytes(b"")
            item = {"id": "exec-1", "revised_prompt": "a sheep"}
            # A real plain working folder, so the folder-check row below answers the replaced predicate only:
            # with the real predicate the picture would go to /media and no worker line would be written.
            workdir = Path(temporary).resolve() / "workdir"
            workdir.mkdir()

            def fake_document(task_id, turn_id, name, content):
                """Write the document where the real writer would, and answer with the invented id."""
                target = root / "uploads" / task_id / turn_id / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                return ATTACHMENT_ID, target, "text/plain"

            def stored_as_bytes(result):
                """Reduce a stored picture to its MIME type and its bytes, or None when nothing was stored."""
                return None if result is None else (result[2], result[1].read_bytes())

            def fake_rollout(codex_home, session_id):
                """Answer with the one rollout file of this case, for the one session of this case."""
                return rollout_target if session_id == SESSION_ID else None

            def record_log(task_dir, stream, text, *, clock, redact):
                """Keep the folder, the stream and the text of one log line; the clock and the redactor stay out."""
                logged.append((str(task_dir), stream, text))

            cases = (
                # label, the replacements, the call, the expected answer
                ("the uploads folder", (("attachments_root", root / "elsewhere"),),
                 lambda: server.upload_dir("chat", "turn"),
                 root / "elsewhere" / "chat" / "turn"),
                ("the image size limit, a picture over it", (("ATTACHMENT_MAX_BYTES", len(PICTURE) - 1),),
                 lambda: server._write_attachment_file("chat", PICTURE, folder=root / "over"),
                 None),
                ("the image size limit, a picture under it", (("ATTACHMENT_MAX_BYTES", len(PICTURE) * 4),),
                 lambda: stored_as_bytes(server._write_attachment_file("chat", PICTURE, folder=root / "under")),
                 ("image/png", PICTURE)),
                ("the document writer", (("attachments_root", root / "uploads"),
                                         ("_write_uploaded_document", fake_document)),
                 lambda: [{key: record[key] for key in ("attachment_id", "kind", "name", "mime_type", "store", "path")}
                          for record in server.store_uploads("chat", "turn", [("notes.txt", b"hello")])],
                 [{"attachment_id": ATTACHMENT_ID, "kind": "file", "name": "notes.txt",
                   "mime_type": "text/plain", "store": "data", "path": "turn/notes.txt"}]),
                ("the rollout lookup", (("codex_home", root / "codex"), ("session_rollout_path", fake_rollout)),
                 lambda: (server.remove_session_files(SESSION_ID), rollout_target.exists())[1],
                 False),
                ("the file hash", (("task_root", lambda: root / "tasks"), ("file_hash", lambda path: value)),
                 lambda: server.attachment_record("chat", ATTACHMENT_ID, picture, "image/png",
                                                  name="picture.png", origin="codex")["sha256"],
                 value),
                ("the folder check and its log line",
                 (("task_root", lambda: root / "tasks"), ("codex_workdir", workdir),
                  ("is_plain_folder", lambda folder: False), ("write_task_log", record_log)),
                 lambda: (server.store_attachment("chat", PICTURE, item) is not None,
                          [entry[1] for entry in logged]),
                 (True, ["worker"])),
            )
            for label, replacements, call, expected in cases:
                with self.subTest(case=label), ExitStack() as stack:
                    for name, replacement in replacements:
                        if name == "ATTACHMENT_MAX_BYTES":
                            target = worker_constants
                        elif name in ("attachments_root", "codex_home", "codex_workdir"):
                            target = server.paths
                        elif name in ("session_rollout_path", "file_hash", "write_task_log"):
                            target = task_records
                        elif name == "is_plain_folder":
                            target = start_files
                        elif name == "_write_uploaded_document":
                            target = server.uploads_engine
                        else:
                            target = server
                        stack.enter_context(patch.object(target, name, replacement))
                    self.assertEqual(call(), expected)


class MovedCodeTests(unittest.TestCase):
    """The moved code keeps its answers: each test turns red when one condition of the moved code is turned around."""

    def setUp(self):
        """Isolate the task folders, the uploads folder, CODEX_HOME and the work folder in a temp directory."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "config_root", self.root / "config"))
        self.stack.enter_context(patch.object(server.paths, "data_root", self.root / "data"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.stack.enter_context(patch.object(server.paths, "codex_workdir", self.root / "workdir"))
        self.rollout = (server.paths.codex_home / "sessions" / "2026" / "09" / "22"
                        / f"rollout-2026-09-22T12-20-55-{SESSION_ID}.jsonl")
        self.rollout.parent.mkdir(parents=True)
        self.rollout.write_text("", encoding="utf-8")

    def rollout_line(self, item_id, data):
        """Mirror the item_completed record Codex CLI writes for one generated picture."""
        item = {"kind": "image_gen.generation", "id": item_id, "status": "completed",
                "result": base64.b64encode(data).decode(), "savedPath": ""}
        return json.dumps({"payload": {"type": "item_completed", "turn_id": "turn-1", "item": item}}) + "\n"

    def test_a_saved_picture_is_preferred_and_one_outside_the_folder_is_not(self):
        """The source of an item is the saved file only inside the session's generated images folder."""
        directory = server.generated_images_dir(SESSION_ID)
        directory.mkdir(parents=True)
        saved = directory / "exec-1.png"
        saved.write_bytes(PICTURE)
        inside = {"saved_path": str(saved), "result": ""}
        self.assertEqual(server._image_generation_source(inside, SESSION_ID), saved.resolve())
        outside = self.root / "elsewhere.png"
        outside.write_bytes(PICTURE)
        item = {"saved_path": str(outside), "result": base64.b64encode(PICTURE).decode()}
        self.assertEqual(server._image_generation_source(item, SESSION_ID), PICTURE)

    def test_storing_no_picture_answers_none(self):
        """No source answers None; a source that is not None is stored."""
        item = {"id": "exec-1", "revised_prompt": "a sheep"}
        self.assertIsNone(server.store_attachment("chat", None, item))
        self.assertIsNotNone(server.store_attachment("chat", PICTURE, item))

    def test_a_stored_picture_in_the_media_folder_is_marked_media(self):
        """A picture saved under the work folder's files folder is marked store media; its path starts from there."""
        (self.root / "workdir").mkdir()
        record = server.store_attachment("chat", PICTURE, {"id": "exec-1", "revised_prompt": "a sheep"})
        self.assertEqual(record["store"], "media")
        self.assertFalse(Path(record["path"]).is_absolute())
        self.assertTrue((self.root / "workdir" / "files" / record["path"]).is_file())

    def test_a_place_is_recorded_only_before_the_answer(self):
        """The record gets a place only when the picture comes before the answer text."""
        (self.root / "workdir").mkdir()
        item = {"id": "exec-1", "revised_prompt": "a sheep"}
        self.assertEqual(server.store_attachment("chat", PICTURE, item, before_answer=True)["place"],
                         "before_answer")
        self.assertNotIn("place", server.store_attachment("chat", PICTURE, item, before_answer=False))

    def test_document_type_tells_a_pdf_from_a_text_file(self):
        """A PDF answers its media type; a UTF-8 text file answers text/plain."""
        self.assertEqual(server.document_type("paper.pdf", b"%PDF-1.4\nhello"), "application/pdf")
        self.assertEqual(server.document_type("notes.txt", b"hello"), "text/plain")

    def test_cleanup_removes_only_the_older_files(self):
        """Cleanup removes the files older than the keep days and leaves the newer ones and the folders."""
        folder = server.paths.attachments_root / "chat" / "turn"
        folder.mkdir(parents=True)
        old = folder / "old.png"
        new = folder / "new.png"
        old.write_bytes(PICTURE)
        new.write_bytes(PICTURE)
        now = 1_000_000_000.0
        os.utime(old, (now - 8 * 86400, now - 8 * 86400))
        os.utime(new, (now - 3600, now - 3600))
        with patch.object(worker_constants, "ATTACHMENT_KEEP_DAYS", 7):
            removed = server.cleanup_attachments(now=now)
        self.assertEqual(removed, 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue(folder.is_dir())

    def test_parse_uploads_answers_the_picture_and_refuses_an_empty_one(self):
        """A valid picture comes back as bytes; empty data is refused."""
        data = base64.b64encode(PICTURE).decode()
        self.assertEqual(server.parse_uploads({"attachments": [{"name": "a.png", "data": data}]}),
                         [("a.png", PICTURE)])
        with self.assertRaises(ValueError):
            server.parse_uploads({"attachments": [{"name": "a.png", "data": ""}]})

    def test_the_per_turn_limit_keeps_only_the_first_picture(self):
        """With one picture allowed per turn, two generated pictures store only the first."""
        with self.rollout.open("a", encoding="utf-8") as handle:
            handle.write(self.rollout_line("exec-1", PICTURE) + self.rollout_line("exec-2", PICTURE))
        with patch.object(worker_constants, "ATTACHMENTS_PER_TURN_MAX", 1):
            attachments = server.collect_generated_images("chat", SESSION_ID, set(), (2, 0))
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0]["generation_id"], "exec-1")

    def test_the_move_reads_the_old_upload_from_the_store_task_folder(self):
        """migrate_attachments takes the old record from the store's task folder, moves the file and writes task.json."""
        task_id = "a" * 32
        name = "b" * 32
        task_dir = server.get_task_dir(task_id)
        legacy = task_dir / "turns" / "turn1" / "attachments" / f"{name}.png"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(PICTURE)
        record = {"attachment_id": name, "kind": "image", "origin": "user",
                  "path": legacy.relative_to(task_dir).as_posix()}
        task = {"task_id": task_id, "turns": [{"turn_id": "turn1", "prompt_attachments": [record]}]}
        with patch.dict(server.state.tasks, {task_id: task}):
            self.assertEqual(server.migrate_attachments(), 1)
        self.assertFalse(legacy.exists())
        self.assertEqual(record["store"], "data")
        self.assertEqual(record["path"], f"turn1/{name}.png")
        moved = server.paths.attachments_root / task_id / "turn1" / f"{name}.png"
        self.assertEqual(moved.read_bytes(), PICTURE)
        written = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(written["turns"][0]["prompt_attachments"][0]["store"], "data")


if __name__ == "__main__":
    unittest.main()
