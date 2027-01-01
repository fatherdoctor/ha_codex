"""Generated image capture, storage, serving and persistence regressions.

User-uploaded image storage, cleanup, migration, backup exclusions, validation and partial-write regressions
moved to test_attachments_more.py; shared setup and helpers stay here in AttachmentTestBase.
"""
from __future__ import annotations

import base64
import json
import random
import struct
import tempfile
import unittest
import zlib
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app_server_fixture import StubAppServer
from test_server import server
from chat_stores import own_runners
import worker_constants

SESSION_ID = "019fc242-910a-7c92-a17d-54c014e19fc4"
# The real names of these folders, read before any test patches them to a temporary folder.
UPLOAD_FOLDER_NAME = server.paths.attachments_root.name
CODEX_HOME_NAME = server.paths.codex_home.name


def png_bytes(width=4, height=3, shade=200, noise=False):
    """Build a tiny valid PNG so tests never depend on binary fixtures; with noise it takes 3 bytes for each pixel."""
    def chunk(tag, data):
        """Frame one PNG chunk with its length and CRC."""
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    pixels = random.Random(shade)
    raw = b"".join(b"\x00" + (pixels.randbytes(3 * width) if noise else bytes([shade, 80, 40]) * width)
                   for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def rollout_line(item_id, saved_path="", result=b"", status="completed", failure=None, revised="A cartoon sheep"):
    """Mirror the item_completed record Codex CLI 0.154.0 writes for image_gen.generation."""
    item = {"type": "Extension", "kind": "image_gen.generation", "id": item_id, "status": status,
            "revisedPrompt": revised, "result": base64.b64encode(result).decode() if result else "",
            "transparentBackground": False, "failure": failure, "savedPath": saved_path}
    return json.dumps({"timestamp": "2026-09-22T09:21:54.198Z", "ordinal": 22, "type": "event_msg",
                       "payload": {"type": "item_completed", "thread_id": SESSION_ID, "turn_id": "turn-1", "item": item},
                       "started_at_ms": 1}) + "\n"


class AttachmentTestBase:
    """Shared setup and helpers for attachment tests (no test methods)."""

    def setUp(self):
        """Isolate task storage, CODEX_HOME and Home Assistant calls in a temp directory."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, clear=True))
        self.stack.enter_context(patch.object(server.state, "running_processes", {}))
        self.stack.enter_context(own_runners(server))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server.paths, "task_state_file", self.root / "index.json"))
        self.stack.enter_context(patch.object(server.paths, "attachments_root", self.root / "chat_uploads"))
        self.stack.enter_context(patch.object(server.paths, "codex_home", self.root / "codex"))
        self.stack.enter_context(patch.object(server.paths, "config_root", self.root / "config"))
        # Listing chats reads the schedule store under DATA_ROOT; keep it off the real /data.
        self.stack.enter_context(patch.object(server.paths, "data_root", self.root / "data"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "start_background_task"))
        self.stack.enter_context(patch.object(server, "sandbox_readiness", return_value={"required": True, "ready": True}))
        self.stack.enter_context(patch.object(server, "read_options", return_value={"task_timeout_seconds": 30, "auto_save_lovelace": False}))
        self.stack.enter_context(patch.object(server, "notify"))
        self.stack.enter_context(patch.object(server, "refresh_usage_status_async"))
        self.events = []
        self.stack.enter_context(patch.object(server, "fire_ha_event", side_effect=lambda _event, data: (self.events.append(data) or True, "")))
        (self.root / "config").mkdir()
        self.rollout = server.paths.codex_home / "sessions" / "2026" / "09" / "22" / f"rollout-2026-09-22T12-20-55-{SESSION_ID}.jsonl"
        self.rollout.parent.mkdir(parents=True)
        self.rollout.write_text("", encoding="utf-8")
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}

    def create(self, prompt="Draw a sheep"):
        """Create a queued task through the API and return its id."""
        response = self.client.post("/tasks", json={"prompt": prompt}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json["task_id"]

    def run_codex(self, task_id, *, prompt="Draw a sheep", on_wait=None, session_id=None, reply=None, final=None,
                  items=None):
        """Run one exchange with a fake Codex process that writes the final response, and return that process.

        With items and no final, the last message in items is the answer.
        """
        if items is None:
            final = final or {"status": "completed", "summary": "Here is your sheep.", "details": "", "question": ""}

        process = StubAppServer(SESSION_ID, final, items=items or (), on_turn=on_wait)
        with patch.object(server.subprocess, "Popen", return_value=process):
            server.run_task(task_id, prompt, session_id, reply)
        server.state.active_task_runners.discard(task_id)
        return process


class AttachmentTests(AttachmentTestBase, unittest.TestCase):
    """Images Codex generates in a chat: capture, storage, serving and persistence."""

    def save_generated(self, name, data):
        """Write a file where Codex would save a generated image."""
        directory = server.generated_images_dir(SESSION_ID)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_bytes(data)
        return path

    def append_rollout(self, *lines):
        """Append raw records to the session rollout file."""
        with self.rollout.open("a", encoding="utf-8") as handle:
            handle.write("".join(lines))

    def generate_first_image(self, task_id, name="exec-1.png", data=None):
        """Complete a first exchange that produces one generated image."""
        data = data or png_bytes()

        def on_wait():
            """Simulate Codex saving an image and recording it in the rollout."""
            path = self.save_generated(name, data)
            self.append_rollout(rollout_line(name.removesuffix(".png"), saved_path=str(path)))

        self.run_codex(task_id, on_wait=on_wait)
        return data

    def test_generated_image_is_attached_served_and_survives_restart(self):
        """Capture, serve, download, authorize and persist a generated image."""
        task_id = self.create()
        png = self.generate_first_image(task_id)
        task = server.state.tasks[task_id]
        self.assertEqual(task["status"], "completed")
        attachments = task["attachments"]
        self.assertEqual(len(attachments), 1)
        attachment = attachments[0]
        self.assertEqual(attachment["kind"], "image")
        self.assertEqual(attachment["mime_type"], "image/png")
        self.assertEqual(attachment["size"], len(png))
        self.assertEqual(attachment["revised_prompt"], "A cartoon sheep")
        self.assertEqual(attachment["generation_id"], "exec-1")
        self.assertEqual(attachment["url"], f"/tasks/{task_id}/attachments/{attachment['attachment_id']}")
        self.assertTrue(attachment["path"].startswith(f"turns/{task['current_turn_id']}/attachments/"))
        stored = server.get_task_dir(task_id) / attachment["path"]
        self.assertEqual(stored.read_bytes(), png)
        self.assertEqual(task["turns"][0]["attachments"], attachments)
        self.assertEqual(self.events[-1]["attachments"], attachments)
        self.assertNotIn("attachments", self.events[-1]["response"])
        # The original stays where Codex saved it so follow-up edits keep working.
        self.assertTrue((server.generated_images_dir(SESSION_ID) / "exec-1.png").exists())

        response = self.client.get(attachment["url"], headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, png)
        self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("attachment", response.headers.get("Content-Disposition", ""))
        download = self.client.get(attachment["url"] + "?download=1", headers=self.headers)
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertIn(attachment["name"], download.headers["Content-Disposition"])
        self.assertEqual(self.client.get(attachment["url"]).status_code, 401)
        self.assertEqual(self.client.get(f"/tasks/{task_id}/attachments/{'0' * 32}", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/tasks/{task_id}/attachments/not-an-id", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/tasks/missing/attachments/{attachment['attachment_id']}", headers=self.headers).status_code, 404)

        server.state.tasks.clear()
        server.load_task_index()
        loaded = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
        self.assertEqual(loaded["turns"][0]["attachments"], attachments)
        self.assertEqual(loaded["attachments"], attachments)
        self.assertEqual(self.client.get(attachment["url"], headers=self.headers).status_code, 200)
        summary = self.client.get("/tasks?summary=true", headers=self.headers).json["tasks"][0]
        self.assertNotIn("attachments", summary)

        stored.unlink()
        missing = self.client.get(attachment["url"], headers=self.headers)
        self.assertEqual(missing.status_code, 404)
        self.assertIn("missing", missing.json["error"])
        stored.write_bytes(b"not an image any more")
        self.assertEqual(self.client.get(attachment["url"], headers=self.headers).status_code, 404)
        # A valid image of the same type with different bytes is not the recorded attachment either.
        stored.write_bytes(png_bytes(shade=1))
        altered = self.client.get(attachment["url"], headers=self.headers)
        self.assertEqual(altered.status_code, 404)
        self.assertIn("not the recorded image", altered.json["error"])
        stored.write_bytes(png)
        self.assertEqual(self.client.get(attachment["url"], headers=self.headers).status_code, 200)

    def test_a_picture_made_before_the_answer_text_has_that_place(self):
        """Only a picture that Codex reported before its answer gets a place, and none does when the counts differ."""
        place = "before_answer"
        # What Codex reports in order, the status of each picture in the session file, and for each stored picture its
        # position in that file and its place.
        cases = (
            ("picture, answer", ["picture", "answer"], ["completed"], [(0, place)], False),
            ("answer, picture", ["answer", "picture"], ["completed"], [(0, None)], False),
            ("commentary between", ["picture", "commentary", "picture", "answer"], ["completed"] * 2,
             [(0, place), (1, place)], False),
            ("answer between", ["picture", "answer", "picture"], ["completed"] * 2, [(0, place), (1, None)], False),
            ("the last message wins", ["answer", "picture", "answer"], ["completed"], [(0, place)], False),
            ("one missing in the file", ["picture", "picture", "answer"], ["completed"], [(0, None)], True),
            ("a failed one first", ["picture", "picture", "answer"], ["failed", "completed"], [(1, place)], False),
            ("none reported", ["answer"], ["completed"], [(0, None)], True),
        )
        self.use_workdir()
        for number, (name, report, statuses, expected, logged) in enumerate(cases):
            with self.subTest(case=name):
                self.rollout.write_text("", encoding="utf-8")
                task_id = self.create()
                # The ids of the report are never those of the session file.
                items = [{"id": f"report-{index}", "type": "imageGeneration", "status": "completed"} if kind == "picture"
                         else {"id": f"message-{index}", "type": "agentMessage", "text": "Here is your sheep.",
                               "phase": "commentary" if kind == "commentary" else "final_answer"}
                         for index, kind in enumerate(report)]

                def on_wait():
                    """Simulate Codex saving the pictures and recording them in the rollout."""
                    for index, status in enumerate(statuses):
                        path = self.save_generated(f"exec-{number}-{index}.png", png_bytes(shade=index + 1))
                        self.append_rollout(rollout_line(path.stem, saved_path=str(path), status=status))

                self.run_codex(task_id, on_wait=on_wait, items=items)
                self.assertEqual(server.state.tasks[task_id]["status"], "completed")
                sent = self.events[-1]["attachments"]
                log = (server.get_task_dir(task_id) / "codex.log").read_text(encoding="utf-8")
                server.state.tasks.clear()
                server.load_task_index()
                loaded = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
                wanted = [(f"exec-{number}-{index}", {"place": value} if value else {}) for index, value in expected]
                for records in (sent, loaded["attachments"], loaded["turns"][0]["attachments"]):
                    self.assertEqual([(record["generation_id"], {key: record[key] for key in ("place",) if key in record})
                                      for record in records], wanted)
                self.assertEqual("No place known for 1 picture(s)" in log, logged)
                self.assertEqual(log.count("No place known"), int(logged))

    def use_workdir(self, name="codex"):
        """Let Codex work from a new, real temporary folder and return it."""
        workdir = self.root.resolve() / "media" / name
        workdir.mkdir(parents=True)
        self.stack.enter_context(patch.object(server.paths, "codex_workdir", workdir))
        return workdir

    def test_a_picture_is_stored_in_media_or_with_the_chat_when_that_fails(self):
        """A generated picture lands in the files folder; when it cannot, the chat keeps a complete copy and logs it."""
        copyfile = server.shutil.copyfile
        partial = []

        def prepare_nothing(_workdir):
            """Leave the working folder as it is."""

        def remove_workdir(workdir):
            """Take the working folder away, so Codex works from the configuration folder."""
            workdir.rmdir()

        def block_files_folder(workdir):
            """Put a file where the files folder must be made."""
            (workdir / "files").write_text("not a folder", encoding="utf-8")

        def fail_in_media(source, target, **options):
            """Write partial bytes and fail below the media folder; copy anywhere else."""
            path = Path(target)
            if path.is_relative_to(self.root.resolve() / "media"):
                path.write_bytes(b"partial")
                partial.append(path)
                raise OSError("No space left on device")
            return copyfile(source, target, **options)

        cases = (
            ("media", prepare_nothing, copyfile, True),
            ("missing", remove_workdir, copyfile, False),
            ("blocked", block_files_folder, copyfile, False),
            ("partial", prepare_nothing, fail_in_media, False),
        )
        for index, (name, prepare, copy, in_media) in enumerate(cases):
            with self.subTest(case=name):
                workdir = self.use_workdir(name)
                prepare(workdir)
                self.rollout.write_text("", encoding="utf-8")
                task_id = self.create()
                with patch.object(server.shutil, "copyfile", side_effect=copy), \
                     patch.object(server.media_files, "datetime") as clock:
                    clock.now.return_value = datetime(2026, 12, 23, 23, 30)
                    png = self.generate_first_image(task_id, name=f"exec-{name}.png", data=png_bytes(shade=index + 1))
                attachment, = server.state.tasks[task_id]["attachments"]
                file_name = f"{attachment['attachment_id']}.png"
                task_dir = server.get_task_dir(task_id)
                in_chat = list(task_dir.rglob("*.png"))
                if in_media:
                    self.assertEqual((attachment["store"], attachment["path"]), ("media", f"2026-12-23/{task_id}/{file_name}"))
                    self.assertEqual((workdir / "files" / "2026-12-23" / task_id / file_name).read_bytes(), png)
                    self.assertEqual(in_chat, [])
                else:
                    self.assertNotIn("store", attachment)
                    self.assertEqual(in_chat, [task_dir / attachment["path"]])
                    self.assertEqual(list(workdir.rglob("*.png")), [])
                log = (task_dir / "codex.log").read_text(encoding="utf-8")
                noted = [line for line in log.splitlines() if attachment["attachment_id"] in line]
                self.assertEqual(len(noted), 0 if in_media else 1)
                for reload_index in (False, True):
                    if reload_index:
                        server.state.tasks.clear()
                        server.load_task_index()
                    served = self.client.get(attachment["url"], headers=self.headers)
                    self.assertEqual((served.status_code, served.data), (200, png))
        self.assertEqual([target.exists() for target in partial], [False])

    def test_a_picture_in_media_outlives_its_chat_and_can_be_removed_by_hand(self):
        """Deleting the chat keeps the file in media; removing the file by hand gives 404, not the 410 of an upload."""
        workdir = self.use_workdir()
        for removed in ("chat", "file"):
            with self.subTest(removed=removed):
                self.rollout.write_text("", encoding="utf-8")
                task_id = self.create()
                png = self.generate_first_image(task_id, name=f"exec-{removed}.png")
                attachment, = server.state.tasks[task_id]["attachments"]
                stored = workdir / "files" / attachment["path"]
                self.assertEqual(stored.read_bytes(), png)
                if removed == "chat":
                    self.assertEqual(self.client.delete(f"/tasks/{task_id}", headers=self.headers).status_code, 200)
                    self.assertEqual(stored.read_bytes(), png)
                    self.assertFalse(server.generated_images_dir(SESSION_ID).exists())
                    self.assertFalse(server.get_task_dir(task_id).exists())
                else:
                    stored.unlink()
                self.assertEqual(self.client.get(attachment["url"], headers=self.headers).status_code, 404)

    def test_oversized_stored_file_is_not_served(self):
        """A stored file above the size limit is refused even when its hash matches."""
        task_id = self.create()
        server.state.active_task_runners.discard(task_id)
        png = png_bytes(width=64, height=64)
        run_dir = server.get_run_dir(task_id) / "attachments"
        run_dir.mkdir(parents=True)
        attachment_id = "a" * 32
        stored = run_dir / f"{attachment_id}.png"
        stored.write_bytes(png)
        server.update_task(task_id, status="completed", session_id=SESSION_ID, attachments=[{
            "attachment_id": attachment_id, "kind": "image", "mime_type": "image/png", "name": "big.png",
            "size": len(png), "sha256": server.file_hash(stored), "path": stored.relative_to(server.get_task_dir(task_id)).as_posix(),
        }])
        with patch.object(worker_constants, "ATTACHMENT_MAX_BYTES", len(png) - 1):
            self.assertEqual(self.client.get(f"/tasks/{task_id}/attachments/{attachment_id}", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/tasks/{task_id}/attachments/{attachment_id}", headers=self.headers).status_code, 200)

    def test_resumed_turn_attaches_only_new_images_and_keeps_history(self):
        """A continued conversation attaches only images from its own exchange."""
        task_id = self.create()
        self.generate_first_image(task_id)
        first = server.state.tasks[task_id]["turns"][0]["attachments"]
        response = self.client.post(f"/tasks/{task_id}/continue", json={"message": "Make it blue"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(server.state.tasks[task_id]["attachments"], [])
        self.assertEqual(server.state.tasks[task_id]["turns"][0]["attachments"], first)
        blue = png_bytes(shade=20)

        def on_wait():
            """Simulate Codex saving an image and recording it in the rollout."""
            path = self.save_generated("exec-2.png", blue)
            self.append_rollout(rollout_line("exec-2", saved_path=str(path), revised="A blue sheep"))

        self.run_codex(task_id, on_wait=on_wait, session_id=SESSION_ID, reply="Make it blue")
        task = server.state.tasks[task_id]
        self.assertEqual([item["generation_id"] for item in task["turns"][1]["attachments"]], ["exec-2"])
        self.assertEqual(task["turns"][0]["attachments"], first)
        self.assertEqual(task["attachments"], task["turns"][1]["attachments"])
        self.assertEqual(self.client.get(task["attachments"][0]["url"], headers=self.headers).data, blue)
        self.assertEqual(self.client.get(first[0]["url"], headers=self.headers).status_code, 200)
        first_dir = server.get_task_dir(task_id) / Path(first[0]["path"]).parent
        second_dir = server.get_task_dir(task_id) / Path(task["attachments"][0]["path"]).parent
        self.assertNotEqual(first_dir, second_dir)

    def test_inline_result_fallback_and_unusable_items_are_skipped(self):
        """Decode the inline result when the file is gone; skip unusable items."""
        task_id = self.create()
        png = png_bytes()
        outside = self.root / "config" / "secrets.yaml"
        outside.write_bytes(png)

        def on_wait():
            """Simulate Codex saving an image and recording it in the rollout."""
            text_file = self.save_generated("exec-text.png", b"not an image at all")
            self.append_rollout(
                "not json\n",
                json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "id": "m"}}}) + "\n",
                rollout_line("exec-inline", saved_path=str(self.root / "codex" / "generated_images" / SESSION_ID / "gone.png"), result=png),
                rollout_line("exec-outside", saved_path=str(outside)),
                rollout_line("exec-text", saved_path=str(text_file)),
                rollout_line("exec-failed", saved_path=str(text_file), status="failed", failure={"message": "blocked"}),
                rollout_line("exec-empty"),
            )

        self.run_codex(task_id, on_wait=on_wait)
        task = server.state.tasks[task_id]
        self.assertEqual([item["generation_id"] for item in task["attachments"]], ["exec-inline"])
        self.assertEqual(self.client.get(task["attachments"][0]["url"], headers=self.headers).data, png)
        self.assertEqual(task["status"], "completed")
        log = (server.get_task_dir(task_id) / "codex.log").read_text(encoding="utf-8")
        for item_id in ("exec-outside", "exec-text", "exec-failed", "exec-empty"):
            self.assertIn(f"Skipped image generation {item_id}", log)

    def test_the_reply_says_which_limit_left_a_picture_out(self):
        """Each limit alone and both together: the good pictures stay in order, and one note gives each reason."""
        small = png_bytes()
        large = png_bytes(width=64, height=64, noise=True)
        no_picture = b"plain text " * len(large)
        size, count = "larger than the size limit", "attachment limit reached"
        advice = {size: "smaller picture", count: "separate request"}
        # The pictures in their order (named a, b, c, d), whether Codex saved them as files, the two limits, the names
        # that stay, and the reason of each one left out.
        cases = (
            ("over the size", [small, large, small], True, len(large) - 1, 12, "ac", {"b": size}),
            ("over the size, inline", [small, large, small], False, len(large) - 1, 12, "ac", {"b": size}),
            ("far over the size, inline", [small, large, small], False, len(small), 12, "ac", {"b": size}),
            ("exactly the size", [small, large, small], True, len(large), 12, "abc", {}),
            ("exactly the size, inline", [small, large, small], False, len(large), 12, "abc", {}),
            ("over the count", [small, large, small], True, len(large), 2, "ab", {"c": count}),
            ("exactly the count", [small, large], True, len(large), 2, "ab", {}),
            ("over both", [small, large, small, small], True, len(large) - 1, 2, "ac", {"b": size, "d": count}),
            ("a large file that is no picture", [small, no_picture], True, len(large), 12, "a", {}),
        )
        self.use_workdir()
        for name, pictures, saved, max_bytes, max_count, kept, left_out in cases:
            with self.subTest(case=name):
                self.rollout.write_text("", encoding="utf-8")
                task_id = self.create()
                # A thread from 0.3.2 or earlier: only its JSON answer has details of its own.
                server.update_task(task_id, session_id=SESSION_ID)

                def on_wait():
                    """Simulate Codex making the pictures and recording them in the rollout."""
                    for item_id, data in zip("abcd", pictures):
                        if saved:
                            path = self.save_generated(f"{item_id}.png", data)
                            self.append_rollout(rollout_line(item_id, saved_path=str(path)))
                        else:
                            self.append_rollout(rollout_line(item_id, result=data))

                final = {"status": "completed", "summary": "Here is your sheep.", "details": "Notes", "question": ""}
                with patch.object(worker_constants, "ATTACHMENT_MAX_BYTES", max_bytes), \
                     patch.object(worker_constants, "ATTACHMENTS_PER_TURN_MAX", max_count):
                    self.run_codex(task_id, on_wait=on_wait, final=final)
                log = (server.get_task_dir(task_id) / "codex.log").read_text(encoding="utf-8")
                for item_id, reason in left_out.items():
                    self.assertIn(f"Skipped image generation {item_id}: {reason}", log)
                server.state.tasks.clear()
                server.load_task_index()
                loaded = self.client.get(f"/tasks/{task_id}", headers=self.headers).json["task"]
                self.assertEqual((loaded["status"], loaded["error"]), ("completed", ""))
                for reply in (loaded["turns"][0], self.events[-1]):
                    self.assertEqual([item["generation_id"] for item in reply["attachments"]], list(kept))
                    self.assertEqual(reply["summary"], "Here is your sheep.")
                    # The answer's own details stay, and at most one note follows them.
                    own, *notes = reply["details"].split("\n\n")
                    self.assertEqual((own, len(notes)), ("Notes", 1 if left_out else 0))
                    for reason, step in advice.items():
                        self.assertEqual(step in "".join(notes), reason in left_out.values())

    def test_attachment_paths_outside_the_task_directory_are_rejected(self):
        """Recorded paths that escape the task directory are never served."""
        task_id = self.create()
        server.state.active_task_runners.discard(task_id)
        png = png_bytes()
        (self.root / "outside.png").write_bytes(png)
        attempts = ["../../outside.png", str(self.root / "outside.png"), ""]
        for index, relative in enumerate(attempts):
            attachment_id = f"{index:032x}"
            server.update_task(task_id, status="completed", session_id=SESSION_ID, attachments=[{
                "attachment_id": attachment_id, "kind": "image", "mime_type": "image/png", "name": "x.png", "path": relative,
            }])
            response = self.client.get(f"/tasks/{task_id}/attachments/{attachment_id}", headers=self.headers)
            self.assertEqual(response.status_code, 404, relative)

    def test_rollout_parsing_and_prompt_guidance(self):
        """Rollout parsing keeps the last record per item and the prompt mentions attachments."""
        self.append_rollout(rollout_line("exec-1", saved_path="/x/1.png", status="generating"), rollout_line("exec-1", saved_path="/x/1.png"))
        items = server.image_generation_items(SESSION_ID)
        self.assertEqual([(item["id"], item["status"], item["saved_path"]) for item in items], [("exec-1", "completed", "/x/1.png")])
        self.assertEqual(server.image_generation_items("not-a-session"), [])
        self.assertEqual(server.image_generation_items(""), [])
        self.assertIsNone(server.sniff_image(b"plain text"))
        self.assertEqual(server.sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 "), ("image/webp", ".webp"))
        prompt = server.PAGE_INSTRUCTIONS
        self.assertIn("image generation tool", prompt)
        self.assertIn("attached to this conversation", prompt)

    def test_a_message_without_text_needs_a_valid_file(self):
        """Both routes take an empty text only with valid files, and a refusal starts nothing."""
        def item(name, data, **extra):
            """Build one attachment entry for a message request."""
            return {"name": name, "data": base64.b64encode(data).decode(), **extra}

        photo = png_bytes(1000, 1000, noise=True)
        too_large = png_bytes(1900, 1900, noise=True)
        self.assertGreater(len(photo), 2_900_000)
        self.assertGreater(len(too_large), worker_constants.UPLOAD_MAX_BYTES)
        cases = (
            ("no attachments", {}, 400),
            ("an empty list", {"attachments": []}, 400),
            ("not a list", {"attachments": "photo.png"}, 400),
            ("not base64", {"attachments": [{"name": "photo.png", "data": "not base64!"}]}, 400),
            ("an empty file", {"attachments": [item("photo.png", b"")]}, 400),
            ("a text as a picture", {"attachments": [item("notes.txt", b"plain")]}, 400),
            ("an unknown kind of file", {"attachments": [item("backup.zip", b"PK", kind="file")]}, 400),
            ("a valid and an invalid file", {"attachments": [item("a.png", png_bytes()), item("b.png", b"plain")]}, 400),
            ("a command", {"command": "compact", "attachments": [item("a.png", png_bytes())]}, 400),
            ("a photo above 10 MB", {"attachments": [item("photo.png", too_large)]}, 400),
            ("a photo of 3 MB", {"attachments": [item("photo.png", photo)]}, 200),
        )
        saved_chat = self.create()
        self.run_codex(saved_chat)
        for path, field, turns in (("/tasks", "prompt", 1), (f"/tasks/{saved_chat}/continue", "message", 2)):
            for name, extra, status in cases:
                with self.subTest(path=path, case=name):
                    before = {task_id: len(task["turns"]) for task_id, task in server.state.tasks.items()}
                    response = self.client.post(path, json={field: "", **extra}, headers=self.headers)
                    self.assertEqual(response.status_code, status, response.json)
                    if status != 200:
                        self.assertEqual({task_id: len(task["turns"]) for task_id, task in server.state.tasks.items()}, before)
                        continue
                    task_id = response.json["task_id"]
                    task = server.state.tasks[task_id]
                    self.assertEqual(len(task["turns"]), turns)
                    self.assertTrue(task["title"])
                    turn = task["turns"][-1]
                    stored, = server.prompt_attachment_paths(task_id, turn)
                    self.assertEqual((turn["message"], stored.read_bytes() == photo), ("", True))
                    self.run_codex(task_id)  # Ends the exchange, so the next route finds a free place.

    def test_files_text_or_both_reach_codex_and_come_back_from_stop(self):
        """Codex reads the typed text, or the file names when there is none; Stop returns the text and those names."""
        self.stack.enter_context(patch.object(server.state, "message_queue", []))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        typed = "Look at these invented files."
        files = [{"name": "notes.txt", "kind": "file", "data": base64.b64encode(b"An invented note.").decode()},
                 {"name": "photo.png", "data": base64.b64encode(png_bytes()).decode()}]
        for case, text, attachments in (("files only", "", files), ("text only", typed, []), ("both", typed, files)):
            with self.subTest(case=case):
                def send(path, field, status, **extra):
                    """Send the message of this case and return the worker's answer."""
                    body = {field: text, "attachments": attachments, **extra}
                    response = self.client.post(path, json=body, headers=self.headers)
                    self.assertEqual(response.status_code, status, response.json)
                    return response.json

                names = [item["name"] for item in attachments]
                chat = send("/tasks", "prompt", 200)["task_id"]
                runs = [self.run_codex(chat, prompt=text)]
                send(f"/tasks/{chat}/continue", "message", 200)
                runs.append(self.run_codex(chat, prompt=text, session_id=SESSION_ID, reply=text))
                for process in runs:
                    # The page may put lines of its own in front; the last part is the message.
                    said = process.params("turn/start")["input"][0]["text"].rpartition("\n\n")[2]
                    if text:
                        self.assertEqual(said, text)
                        continue
                    for name in names:
                        self.assertIn(name, said)
                    self.assertNotIn("/", said)  # The names only, never where the files are.

                # The chat works again, and the message of this case waits for it until Stop.
                send(f"/tasks/{chat}/continue", "message", 200)
                send(f"/tasks/{chat}/continue", "message", 202, queue=True)
                stopped = self.client.post(f"/tasks/{chat}/cancel", json={}, headers=self.headers)
                self.assertEqual(stopped.status_code, 200)
                self.assertEqual((stopped.json.get("returned_message", ""), stopped.json.get("removed_files", [])),
                                 (text, names))
                self.assertEqual(server.state.message_queue, [])
                server.state.active_task_runners.discard(chat)  # The next case finds a free place.

    def test_a_waiting_message_with_only_a_file_survives_a_restart(self):
        """A new and a saved chat keep a waiting message without text and its file; malformed entries are left out."""
        self.stack.enter_context(patch.object(server.state, "message_queue", []))
        self.stack.enter_context(patch.object(server.paths, "message_queue_file", self.root / "queue.json"))
        saved_chat = self.create()
        self.run_codex(saved_chat)
        self.create("Busy chat")
        sent = {}
        for shade, (path, field) in enumerate((("/tasks", "prompt"), (f"/tasks/{saved_chat}/continue", "message"))):
            data = png_bytes(shade=shade)
            attachments = [{"name": "photo.png", "data": base64.b64encode(data).decode()}]
            response = self.client.post(path, json={field: "", "queue": True, "attachments": attachments}, headers=self.headers)
            self.assertEqual(response.status_code, 202, response.json)
            sent[response.json["task_id"]] = data
        self.assertEqual(len(sent), 2)
        stored = json.loads(server.paths.message_queue_file.read_text(encoding="utf-8"))
        malformed = [{**entry, **change} for entry in stored for change in (
            {"prompt_attachments": []}, {"prompt_attachments": None}, {"message": None},
            {"queue_id": ""}, {"task_id": ""}, {"turn_id": ""},
        )]
        server.paths.message_queue_file.write_text(json.dumps(malformed + stored), encoding="utf-8")

        server.state.tasks.clear()
        server.state.active_task_runners.clear()
        server.state.message_queue.clear()
        server.load_task_index()
        server.load_message_queue()
        self.assertEqual(server.state.message_queue, stored)
        for entry in server.state.message_queue:
            with self.subTest(new_chat=entry["new_chat"]):
                attachment, = entry["prompt_attachments"]
                served = self.client.get(attachment["url"], headers=self.headers)
                self.assertEqual((served.status_code, served.data), (200, sent[entry["task_id"]]))

    def test_cancellation_and_launch_failure_clear_attachments(self):
        """Cancelling a continued exchange clears only that exchange's attachments."""
        task_id = self.create()
        self.generate_first_image(task_id)
        self.assertEqual(len(server.state.tasks[task_id]["attachments"]), 1)
        self.client.post(f"/tasks/{task_id}/continue", json={"message": "Again"}, headers=self.headers)
        accepted, _, _ = server.request_task_cancellation(task_id)
        self.assertTrue(accepted)
        self.assertEqual(server.state.tasks[task_id]["attachments"], [])
        self.assertEqual(len(server.state.tasks[task_id]["turns"][0]["attachments"]), 1)
        self.assertEqual(server.state.tasks[task_id]["turns"][1]["attachments"], [])


if __name__ == "__main__":
    unittest.main()
