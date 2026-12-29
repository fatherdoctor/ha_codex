"""User-uploaded image storage, cleanup, migration, backup exclusions, validation, and partial writes.

Moved from test_attachments.py with no test changed and none added; the shared setup, constants and helpers stay
there, and AttachmentTests is not imported into this module's globals so no test runs twice.
"""
from __future__ import annotations

import base64
import os
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from app_server_fixture import StubAppServer
import test_attachments as attachments
from test_attachments import CODEX_HOME_NAME, SESSION_ID, UPLOAD_FOLDER_NAME, png_bytes
from test_server import server


class UploadedAttachmentTests(unittest.TestCase):
    """Images the user attaches to a message, upload cleanup and migration, and partial attachment writes."""

    # The same isolated worker setup and helpers as AttachmentTests, without running its tests a second time.
    setUp = attachments.AttachmentTests.setUp
    create = attachments.AttachmentTests.create
    run_codex = attachments.AttachmentTests.run_codex

    def upload(self, name, data):
        """Build one attachment entry for a message request."""
        return {"name": name, "data": base64.b64encode(data).decode()}

    def test_uploads_live_outside_the_task_folder(self):
        """A photo is stored under the app's data folder, never under the task folder in /homeassistant."""
        response = self.client.post("/tasks", json={"prompt": "Look", "attachments": [self.upload("a.png", png_bytes())]},
                                    headers=self.headers)
        task_id = response.json["task_id"]
        item = server.tasks[task_id]["turns"][0]["prompt_attachments"][0]
        stored = server.ATTACHMENTS_ROOT / task_id / item["path"]
        self.assertTrue(stored.is_file())
        self.assertFalse(stored.is_relative_to(server.get_task_dir(task_id)))
        self.assertFalse(list(server.get_task_dir(task_id).rglob("*.png")))
        server.tasks[task_id]["status"] = "completed"
        server.active_task_runners.discard(task_id)
        self.assertEqual(self.client.delete(f"/tasks/{task_id}", headers=self.headers).status_code, 200)
        self.assertFalse((server.ATTACHMENTS_ROOT / task_id).exists())

    def test_cleanup_removes_only_uploads_older_than_seven_days(self):
        """The cleanup age is 7 days by file time; newer files and the folder tree stay."""
        old = server.ATTACHMENTS_ROOT / "t1" / "turn1" / "old.png"
        new = server.ATTACHMENTS_ROOT / "t1" / "turn2" / "new.png"
        for path in (old, new):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"x")
        now = 10_000_000.0
        os.utime(old, (now - 7 * 86400 - 60,) * 2)
        os.utime(new, (now - 6 * 86400,) * 2)
        self.assertEqual(server.cleanup_attachments(now), 1)
        self.assertFalse(old.exists())
        # The emptied folder was just changed, so the next run removes it.
        os.utime(old.parent, (now - 7200,) * 2)
        self.assertEqual(server.cleanup_attachments(now), 0)
        self.assertFalse(old.parent.exists())
        self.assertTrue(new.is_file())

    def test_cleanup_keeps_the_empty_folder_of_a_new_upload(self):
        """A folder just made for an upload, with its file not yet written, is not removed."""
        folder = server.ATTACHMENTS_ROOT / "t1" / "turn1"
        folder.mkdir(parents=True)
        self.assertEqual(server.cleanup_attachments(), 0)
        self.assertTrue(folder.is_dir())

    def legacy_upload(self, task_id):
        """Put an upload where earlier versions kept it, under the task folder, and record it on a new chat."""
        task_dir = server.get_task_dir(task_id)
        legacy = task_dir / "turns" / "turn1" / "attachments" / ("b" * 32 + ".png")
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(png_bytes())
        record = {"attachment_id": "b" * 32, "kind": "image", "origin": "user",
                  "path": legacy.relative_to(task_dir).as_posix()}
        server.tasks[task_id] = {"task_id": task_id, "turns": [{"turn_id": "turn1", "prompt_attachments": [record]}]}
        return legacy, record

    def test_a_failed_move_is_tried_again_at_the_next_start(self):
        """When a file does not move, the record keeps its old path, and the next start moves it."""
        legacy, record = self.legacy_upload("a" * 32)
        with patch.object(server.shutil, "move", side_effect=OSError("disk full")):
            self.assertEqual(server.migrate_attachments(), 0)
        self.assertTrue(legacy.is_file())
        self.assertNotIn("store", record)
        self.assertEqual(server.migrate_attachments(), 1)
        self.assertEqual(record["store"], "data")

    def test_a_chat_that_appears_at_a_later_start_gets_its_uploads_moved(self):
        """A chat that moves out of /homeassistant only at the second start still has its old uploads moved then."""
        self.assertEqual(server.migrate_attachments(), 0)
        legacy, record = self.legacy_upload("c" * 32)
        self.assertEqual(server.migrate_attachments(), 1)
        self.assertFalse(legacy.exists())
        self.assertTrue((server.ATTACHMENTS_ROOT / ("c" * 32) / record["path"]).is_file())

    def test_removed_upload_answers_with_the_removal_message(self):
        """A chat whose upload was cleaned up gets 410 and the plain message, not a broken image."""
        response = self.client.post("/tasks", json={"prompt": "Look", "attachments": [self.upload("a.png", png_bytes())]},
                                    headers=self.headers)
        task_id = response.json["task_id"]
        item = server.tasks[task_id]["turns"][0]["prompt_attachments"][0]
        (server.ATTACHMENTS_ROOT / task_id / item["path"]).unlink()
        gone = self.client.get(item["url"], headers=self.headers)
        self.assertEqual(gone.status_code, 410)
        self.assertEqual(gone.json["error"], "attachment removed after 7 days")

    def test_old_uploads_move_out_of_the_task_folder_once(self):
        """An upload that an earlier version kept under the task folder moves once, and the record follows."""
        task_id = "a" * 32
        legacy, record = self.legacy_upload(task_id)
        self.assertEqual(server.migrate_attachments(), 1)
        self.assertFalse(legacy.exists())
        self.assertEqual(record["store"], "data")
        self.assertTrue((server.ATTACHMENTS_ROOT / task_id / record["path"]).is_file())
        self.assertEqual(server.migrate_attachments(), 0)

    def test_the_backup_leaves_out_uploads_and_codex_own_pictures_but_not_the_chat(self):
        """The backup_exclude patterns leave out the uploads and Codex's own pictures; the chat and its session stay in.

        The Supervisor tests every path it archives with PurePath.match, which matches a relative pattern from the
        right of the full path, and it does not enter a folder it leaves out. So a path is left out when it or any
        folder above it matches a pattern. The data path below is made up; only the part from /data on is the app's.
        """
        config = server.yaml.safe_load(Path(server.__file__).with_name("config.yaml").read_text(encoding="utf-8"))
        patterns = config["backup_exclude"]
        data = PurePosixPath("/mnt/data/supervisor/apps/data/local_codex_cli")
        uploads = data / UPLOAD_FOLDER_NAME

        def left_out(path):
            """True when the Supervisor would leave this path out of the app backup."""
            folders = [path, *path.parents]
            return any(folder.match(pattern) for folder in folders if folder.is_relative_to(data) for pattern in patterns)

        chat = data / "codex_tasks" / ("a" * 32)
        self.assertTrue(left_out(uploads))
        self.assertTrue(left_out(uploads / ("a" * 32) / "turn1" / ("b" * 32 + ".png")))
        # This test's CODEX_HOME is a temporary folder, so only the part of each path below it is taken.
        codex_home = data / CODEX_HOME_NAME
        pictures = codex_home / server.generated_images_dir(SESSION_ID).relative_to(server.CODEX_HOME)
        self.assertTrue(left_out(pictures.parent))
        self.assertTrue(left_out(pictures / "exec-1.png"))
        self.assertFalse(left_out(codex_home / self.rollout.relative_to(server.CODEX_HOME)))
        self.assertFalse(left_out(chat / "turns" / "turn1" / "attachments" / ("c" * 32 + ".png")))
        self.assertFalse(left_out(chat / "turns" / "turn1" / "attachments"))
        self.assertFalse(left_out(chat / "codex.log"))
        self.assertFalse(left_out(chat / "task.json"))

    def test_attached_images_are_stored_served_and_passed_to_codex(self):
        """Images attached to a message stay with the exchange and reach Codex as localImage inputs."""
        png, jpeg = png_bytes(), b"\xff\xd8\xff\xe0" + b"\x00" * 64
        response = self.client.post(
            "/tasks",
            json={"prompt": "Fix the card in this screenshot",
                  "attachments": [self.upload("../../Screen shot.PNG", png), self.upload("photo", jpeg)]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        task_id = response.json["task_id"]
        turn = server.tasks[task_id]["turns"][0]
        sent = turn["prompt_attachments"]
        self.assertEqual([(item["name"], item["mime_type"], item["origin"]) for item in sent],
                         [("Screen shot.PNG", "image/png", "user"), ("photo.jpg", "image/jpeg", "user")])
        for item in sent:
            path = server.ATTACHMENTS_ROOT / task_id / item["path"]
            self.assertTrue(path.is_file())
            self.assertEqual(path.parent.name, turn["turn_id"])
            self.assertEqual(item["store"], "data")
        # Served like generated images, and reported by the task API.
        served = self.client.get(f"/tasks/{task_id}/attachments/{sent[0]['attachment_id']}", headers=self.headers)
        self.assertEqual((served.status_code, served.mimetype, served.data), (200, "image/png", png))
        self.assertEqual(self.client.get(sent[0]["url"]).status_code, 401)
        payload = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual([item["attachment_id"] for item in payload["turns"][0]["prompt_attachments"]],
                         [item["attachment_id"] for item in sent])
        self.assertEqual(payload["attachments"], [])
        # exchange_info names the images and Codex receives them with that turn.
        info = server.exchange_info(task_id, None)
        self.assertIn("attached 2 image(s) to this message: Screen shot.PNG, photo.jpg", info["attachments"])
        options = {"codex_sandbox": "workspace-write"}
        session = server.create_approval_session(task_id, StubAppServer(SESSION_ID), "Fix the card", Path("final"), None, {}, options)
        paths = [str((server.ATTACHMENTS_ROOT / task_id / item["path"]).resolve()) for item in sent]
        self.assertEqual(session.turn_params["input"][1:], [{"type": "localImage", "path": path} for path in paths])
        # A continued exchange supplies its own images.
        self.run_codex(task_id)
        response = self.client.post(
            f"/tasks/{task_id}/continue",
            json={"message": "And this one?", "attachments": [self.upload("second.png", png)]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        second = server.tasks[task_id]["turns"][1]["prompt_attachments"]
        self.assertEqual([item["name"] for item in second], ["second.png"])
        self.assertEqual(server.tasks[task_id]["turns"][0]["prompt_attachments"], sent)
        self.assertIn("attached 1 image(s) to this message: second.png", server.exchange_info(task_id, None)["attachments"])
        session = server.create_approval_session(task_id, StubAppServer(SESSION_ID), "Follow up", Path("final"), SESSION_ID, {}, options)
        second_path = str((server.ATTACHMENTS_ROOT / task_id / second[0]["path"]).resolve())
        self.assertEqual(session.thread_params["threadId"], SESSION_ID)
        self.assertEqual(session.turn_params["input"][1:], [{"type": "localImage", "path": second_path}])
        # Uploads survive a worker restart and both kinds resolve through find_attachment.
        server.tasks.clear()
        server.load_task_index()
        loaded = server.tasks[task_id]
        self.assertEqual([item["name"] for item in loaded["turns"][1]["prompt_attachments"]], ["second.png"])
        self.assertEqual(server.find_attachment(loaded, sent[1]["attachment_id"])["name"], "photo.jpg")
        self.assertEqual(self.client.get(sent[1]["url"], headers=self.headers).mimetype, "image/jpeg")
        # A message without attachments records an empty list and passes no images.
        self.run_codex(task_id, session_id=SESSION_ID, reply="And this one?")
        self.client.post(f"/tasks/{task_id}/continue", json={"message": "Thanks"}, headers=self.headers)
        self.assertEqual(server.tasks[task_id]["turns"][2]["prompt_attachments"], [])
        session = server.create_approval_session(task_id, StubAppServer(SESSION_ID), "Follow up", Path("final"), SESSION_ID, {}, options)
        self.assertEqual(session.turn_params["input"], [{"type": "text", "text": "Follow up"}])
        self.assertNotIn("attachments", server.exchange_info(task_id, None))

    def test_attached_image_validation(self):
        """Bad attachments are rejected with HTTP 400 before any task is created."""
        png = png_bytes()
        cases = [
            ({"attachments": "nope"}, "attachments must be a list"),
            ({"attachments": [self.upload("a.png", png)] * (server.UPLOADS_PER_MESSAGE_MAX + 1)}, "at most 6 images"),
            ({"attachments": [{"name": "a.png"}]}, "needs base64"),
            ({"attachments": [{"name": "a.png", "data": "not base64!"}]}, "not valid base64"),
            ({"attachments": [self.upload("notes.txt", b"just text")]}, "Only PNG, JPEG, GIF, and WebP"),
            ({"attachments": [self.upload("empty.png", b"")]}, "is empty"),
        ]
        for extra, message in cases:
            with self.subTest(message=message):
                response = self.client.post("/tasks", json={"prompt": "Look", **extra}, headers=self.headers)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.json["error"])
        with patch.object(server, "UPLOAD_MAX_BYTES", 64):
            response = self.client.post(
                "/tasks", json={"prompt": "Look", "attachments": [self.upload("big.png", png_bytes(width=64, height=64))]},
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("MB or smaller", response.json["error"])
        self.assertEqual(server.tasks, {})
        self.assertFalse((self.root / "tasks").exists())
        # Names are reduced to a safe basename and get the sniffed suffix.
        self.assertEqual(server.upload_name("  C:\\Users\\me\\..\\..\\Shot: 1?.png ", ".png"), "Shot 1.png")
        self.assertEqual(server.upload_name("", ".jpg"), "image.jpg")
        self.assertEqual(server.upload_name("x" * 300, ".png"), "x" * server.UPLOAD_NAME_MAX_LENGTH + ".png")
        self.assertEqual(server.upload_name("line\nbreak.gif", ".gif"), "linebreak.gif")
        # Data URLs are accepted; a request beyond the size limit is refused outright.
        data_url = "data:image/png;base64," + base64.b64encode(png).decode()
        response = self.client.post(
            "/tasks", json={"prompt": "Look", "attachments": [{"name": "shot.png", "data": data_url}]}, headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        with patch.dict(server.app.config, {"MAX_CONTENT_LENGTH": 100}):
            response = self.client.post(
                "/tasks", json={"prompt": "Look", "attachments": [self.upload("a.png", png)]}, headers=self.headers,
            )
        self.assertEqual(response.status_code, 413)
        # Continuing checks the same rules and leaves the conversation untouched on failure.
        task_id = self.client.get("/tasks?summary=true", headers=self.headers).json["tasks"][0]["task_id"]
        self.run_codex(task_id)
        response = self.client.post(
            f"/tasks/{task_id}/continue", json={"message": "Again", "attachments": [self.upload("notes.txt", b"text")]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(server.tasks[task_id]["turns"]), 1)
        self.assertEqual(server.tasks[task_id]["status"], "completed")

    def test_partial_attachment_writes_remove_only_the_failed_target(self):
        """Remove partial byte writes and copies while preserving the original exception and existing images."""
        task_id = self.create()
        png = png_bytes()
        _, existing, _ = server._write_attachment_file(task_id, png)
        source = self.root / "source.png"
        source.write_bytes(png)
        write_bytes = Path.write_bytes
        for value in (png, source):
            with self.subTest(source_type=type(value).__name__):
                failure = OSError("Partial attachment write")
                failed = []

                def partial_write(first, second):
                    """Write a partial unique attachment before simulating its I/O failure."""
                    target = second if isinstance(value, Path) else first
                    failed.append(target)
                    write_bytes(target, b"partial")
                    raise failure

                operation = patch.object(server.shutil, "copyfile", side_effect=partial_write) if isinstance(value, Path) else patch.object(Path, "write_bytes", autospec=True, side_effect=partial_write)
                with operation, self.assertRaises(OSError) as raised:
                    server._write_attachment_file(task_id, value)
                self.assertIs(raised.exception, failure)
                self.assertFalse(failed[0].exists())
                self.assertEqual(list(existing.parent.iterdir()), [existing])
                self.assertEqual(existing.read_bytes(), png)
                self.assertEqual(source.read_bytes(), png)

    def test_attachment_cleanup_failure_preserves_the_write_exception(self):
        """Raise the original attachment write error even when removing its partial target also fails."""
        task_id = self.create()
        failure = OSError("Original write failure")
        write_bytes = Path.write_bytes

        def partial_write(target, data):
            """Leave partial image bytes before raising the original I/O exception."""
            write_bytes(target, data[:8])
            raise failure

        with patch.object(Path, "write_bytes", autospec=True, side_effect=partial_write), \
             patch.object(Path, "unlink", side_effect=OSError("Cleanup failure")), \
             self.assertRaises(OSError) as raised:
            server._write_attachment_file(task_id, png_bytes())
        self.assertIs(raised.exception, failure)


if __name__ == "__main__":
    unittest.main()
