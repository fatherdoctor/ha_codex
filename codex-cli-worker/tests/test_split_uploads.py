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
import worker_constants  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]
SESSION_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"

MOVED_NAMES = ("upload_dir", "attachment_base", "generated_images_dir", "image_generation_items", "sniff_image",
               "_image_generation_source", "_write_attachment_file", "attachment_record", "store_attachment",
               "upload_name", "document_type", "parse_uploads", "_write_uploaded_document", "store_uploads",
               "prompt_attachment_paths", "collect_generated_images", "find_attachment", "cleanup_attachments",
               "migrate_attachments")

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
        """The uploads folder, the image size limit and the document writer are read at the moment of the call.

        Each row replaces one or more names on server, makes one call through the moved code and expects the
        answer of the replaced names, not of the ones the module was built with.
        """
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def fake_document(task_id, turn_id, name, content):
                """Write the document where the real writer would, and answer with the invented id."""
                target = root / "uploads" / task_id / turn_id / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                return ATTACHMENT_ID, target, "text/plain"

            def stored_as_bytes(result):
                """Reduce a stored picture to its MIME type and its bytes, or None when nothing was stored."""
                return None if result is None else (result[2], result[1].read_bytes())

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
            )
            for label, replacements, call, expected in cases:
                with self.subTest(case=label), ExitStack() as stack:
                    for name, replacement in replacements:
                        if name == "ATTACHMENT_MAX_BYTES":
                            target = worker_constants
                        elif name == "attachments_root":
                            target = server.paths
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


if __name__ == "__main__":
    unittest.main()
