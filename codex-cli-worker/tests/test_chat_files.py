"""The chat's files folder: what Codex saves there for the person to download, and nothing else."""
from __future__ import annotations

import io
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server
from chat_scripts import chat_script

TASK_ID = "20261121T120000Z-0a1b2c3d"


class ChatFilesTests(unittest.TestCase):
    """Listing, serving and the sandbox root of the files folder, with invented files only."""

    def setUp(self):
        """Keep every chat folder in a temporary task root, with one saved chat."""
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(server.state.tasks, {TASK_ID: {"task_id": TASK_ID, "status": "completed"}}, clear=True))
        self.stack.enter_context(patch.object(server, "task_root", return_value=self.root / "tasks"))
        self.stack.enter_context(patch.object(server, "api_token", return_value="test-token"))
        self.stack.enter_context(patch.object(server, "write_task_log"))
        self.task_dir = self.root / "tasks" / TASK_ID
        self.task_dir.mkdir(parents=True)
        (self.task_dir / "task.json").write_text("{}")
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer test-token"}

    def make_folder(self):
        """Create the folder as the worker does before a message, with a workbook in a subfolder."""
        self.assertTrue(server.prepare_chat_files_dir(TASK_ID))
        folder = server.chat_files_dir(TASK_ID)
        (folder / "2025").mkdir()
        (folder / "2025" / "visits.xlsx").write_bytes(b"PK invented")
        return folder

    def get(self, relative):
        """Ask the worker for one file of the chat's files folder."""
        return self.client.get(f"/tasks/{TASK_ID}/files/{relative}", headers=self.headers)

    def test_listing_names_regular_files_only(self):
        """Hidden names and links are left out, so the page never offers them."""
        folder = self.make_folder()
        (folder / ".notes.txt").write_text("hidden")
        (folder / ".cache").mkdir()
        (folder / ".cache" / "inside.txt").write_text("hidden folder")
        (folder / "task-link.json").symlink_to(self.task_dir / "task.json")
        (folder / "outside").symlink_to(self.task_dir, target_is_directory=True)
        self.assertEqual(server.chat_files(TASK_ID), {
            "folder": str(folder), "files": [{"path": "2025/visits.xlsx", "size": 11}], "complete": True})

    def test_listing_is_capped(self):
        """A folder with very many files lists only the first CHAT_FILES_LIST_MAX of them."""
        folder = self.make_folder()
        for index in range(server.CHAT_FILES_LIST_MAX + 5):
            (folder / f"part-{index:03}.csv").write_text("a")
        self.assertEqual(len(server.chat_files(TASK_ID)["files"]), server.CHAT_FILES_LIST_MAX)

    def test_the_listing_says_when_it_left_an_eligible_file_out(self):
        """The list stops at the cap in its order: a visible regular file past the cap makes it incomplete,
        a hidden name or a link never does, and a list that holds every eligible file never does."""
        folder = self.make_folder()  # One visible file already: 2025/visits.xlsx.
        cap = server.CHAT_FILES_LIST_MAX
        cases = [
            # label, part files beside the workbook (the workbook is one more visible file), links, hidden files,
            # complete?
            ("at the cap", cap - 1, 0, 0, True),
            ("one past the cap", cap, 0, 0, False),
            ("at the cap with a hidden file", cap - 1, 0, 1, True),
            ("one past the cap with a hidden file", cap, 0, 1, False),
            ("at the cap with links after it", cap - 1, 2, 0, True),
            ("one past the cap with links after it", cap, 2, 0, False),
        ]
        for label, visible, links, hidden, complete in cases:
            with self.subTest(label):
                for old in (*folder.glob("part-*.csv"), *folder.glob("zz-link-*.csv"), *folder.glob(".hidden-*.txt")):
                    old.unlink()
                for index in range(visible):
                    (folder / f"part-{index:03}.csv").write_text("a")
                for index in range(links):
                    (folder / f"zz-link-{index}.csv").symlink_to(self.task_dir / "task.json")
                for index in range(hidden):
                    (folder / f".hidden-{index}.txt").write_text("hidden")
                listing = server.chat_files(TASK_ID)
                self.assertIn("complete", listing, label)  # The old listing has no such key at all.
                # The whole listing: the folder, the first cap files in the walk order with their sizes (the part
                # files sort before every other name here, each 1 byte; the workbook is 11), and the flag. A link
                # or a hidden file neither takes the part files' place nor joins the list.
                if complete:
                    expected = [{"path": f"part-{index:03}.csv", "size": 1} for index in range(visible)]
                    expected.append({"path": "2025/visits.xlsx", "size": 11})
                else:
                    expected = [{"path": f"part-{index:03}.csv", "size": 1} for index in range(cap)]
                self.assertEqual(listing, {"folder": str(folder), "files": expected, "complete": complete}, label)

    def test_links_sorted_after_the_cap_never_make_the_list_incomplete(self):
        """Exactly the cap of visible regular files, links sorted after them and no eligible file past: the list
        holds every eligible file, so it is complete and the page shows no line for it. The links are still read
        past the cap and refused as links; they never count as the file the list left out."""
        self.assertTrue(server.prepare_chat_files_dir(TASK_ID))
        folder = server.chat_files_dir(TASK_ID)  # No workbook here: the part files are the whole list.
        cap = server.CHAT_FILES_LIST_MAX
        for index in range(cap):
            (folder / f"part-{index:03}.csv").write_text("a")
        for index in range(2):
            (folder / f"zz-link-{index}.csv").symlink_to(self.task_dir / "task.json")
        self.assertEqual(server.chat_files(TASK_ID), {
            "folder": str(folder),
            "files": [{"path": f"part-{index:03}.csv", "size": 1} for index in range(cap)],
            "complete": True})

    def test_no_folder_lists_nothing(self):
        """A chat that never ran a message since this version has no folder and no listing."""
        self.assertIsNone(server.chat_files(TASK_ID))
        self.assertIsNone(server.chat_files("unknown-chat"))

    def test_a_folder_that_is_a_link_is_refused(self):
        """If the folder itself is a link, it is never listed, served or made writable."""
        (self.task_dir / server.CHAT_FILES_DIR).symlink_to(self.root, target_is_directory=True)
        (self.root / "secret.txt").write_text("outside")
        self.assertFalse(server.prepare_chat_files_dir(TASK_ID))
        self.assertIsNone(server.chat_files(TASK_ID))
        self.assertEqual(self.get("secret.txt").status_code, 404)
        self.assertEqual(server.chat_files_note(TASK_ID), "")

    def test_download_serves_the_file_as_an_attachment(self):
        """The file comes back as a download with a neutral type, never as a page."""
        self.make_folder()
        response = self.get("2025/visits.xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"PK invented")
        self.assertEqual(response.mimetype, "application/octet-stream")
        self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
        self.assertIn("visits.xlsx", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        response.close()

    def test_paths_outside_the_folder_are_refused(self):
        """Climbing out, hidden names, links, folders, missing files and unknown chats all answer 404."""
        folder = self.make_folder()
        (folder / ".notes.txt").write_text("hidden")
        (folder / "task-link.json").symlink_to(self.task_dir / "task.json")
        (folder / "linked").symlink_to(self.task_dir, target_is_directory=True)
        for relative in ["../task.json", "2025/../../task.json", "%2E%2E/task.json", ".notes.txt", "task-link.json",
                         "linked/task.json", "2025", "missing.xlsx", ""]:
            with self.subTest(relative=relative):
                self.assertEqual(self.get(relative).status_code, 404)
        self.assertIsNone(server.open_chat_file(TASK_ID, "/etc/hostname"))
        self.assertEqual(self.client.get("/tasks/other-chat/files/2025/visits.xlsx", headers=self.headers).status_code,
                         404)
        self.assertEqual(self.client.get(f"/tasks/{TASK_ID}/files/2025/visits.xlsx").status_code, 401)

    def test_open_checks_the_opened_file_again(self):
        """A file swapped for a link after the path was checked is still refused: the open does not follow it."""
        folder = self.make_folder()
        target = folder / "2025" / "visits.xlsx"
        target.unlink()
        target.symlink_to(self.task_dir / "task.json")
        self.assertIsNone(server.open_chat_file(TASK_ID, "2025/visits.xlsx"))
        # A parent folder swapped for a link resolves outside the folder, so the opened file is refused too.
        (folder / "2025").rename(folder / "old")
        (folder / "2025").symlink_to(self.task_dir, target_is_directory=True)
        self.assertIsNone(server.open_chat_file(TASK_ID, "2025/task.json"))

    def test_a_named_pipe_is_refused_without_waiting(self):
        """A named pipe in the folder is refused at once instead of blocking the request until a writer appears."""
        folder = self.make_folder()
        os.mkfifo(folder / "pipe")
        done = threading.Event()
        result = []
        thread = threading.Thread(target=lambda: (result.append(server.open_chat_file(TASK_ID, "pipe")), done.set()),
                                  daemon=True)
        thread.start()
        self.assertTrue(done.wait(3), "open_chat_file blocked on a named pipe")
        self.assertEqual(result, [None])
        self.assertEqual(self.get("pipe").status_code, 404)

    def test_workspace_write_can_write_in_the_folder_only(self):
        """workspace-write gets the chat's files folder as one more writable root; read-only gets none."""
        folder = self.make_folder()
        proc = type("Process", (), {"stdin": io.StringIO(), "poll": lambda _: None})()
        final = self.task_dir / "turns" / "t1" / "final.json"
        final.parent.mkdir(parents=True)
        options = {**server.state.default_options, "codex_sandbox": "workspace-write"}
        with patch.object(server, "task_mode_settings", return_value={
                "sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"}):
            session = server.create_approval_session(TASK_ID, proc, "Make a table", final, None, {}, options)
        self.assertEqual(session.turn_params["sandboxPolicy"]["writableRoots"],
                         ["/homeassistant", "/share", "/media", "/media/.agents", "/addon_config", str(folder)])
        # Codex's memory folder comes last: the order opens a folder that .codex keeps closed.
        with (patch.object(server.memory_home, "root", return_value=["/homeassistant/.codex/memory"]),
              patch.object(server, "task_mode_settings", return_value={
                  "sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"})):
            session = server.create_approval_session(TASK_ID, proc, "Remember this", final, None, {}, options)
        self.assertEqual(session.turn_params["sandboxPolicy"]["writableRoots"][-2:],
                         [str(folder), "/homeassistant/.codex/memory"])
        with patch.object(server, "task_mode_settings", return_value={
                "sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"}):
            reader = server.create_approval_session(TASK_ID, proc, "Read", final, None, {}, options)
        self.assertNotIn("writableRoots", reader.turn_params["sandboxPolicy"])

    def test_codex_is_told_where_to_save_files(self):
        """exchange_info names the folder once it exists, and the page rules say how to link a file."""
        self.assertNotIn("files", server.exchange_info(TASK_ID, None))
        folder = self.make_folder()
        note = server.exchange_info(TASK_ID, None)["files"]
        self.assertIn(f"{folder}/", note)
        self.assertIn("Only a link into that folder becomes a download.", note)
        self.assertIn("exchange_info's files text", server.build_page_instructions())

    def test_task_payload_carries_the_listing(self):
        """The page reads the listing from GET /tasks/<id> to turn links into download cards."""
        folder = self.make_folder()
        with patch.object(server, "retention_context", return_value=None), \
                patch.object(server, "task_payload", return_value={"task_id": TASK_ID}):
            data = self.client.get(f"/tasks/{TASK_ID}", headers=self.headers).get_json()
        self.assertEqual(data["task"]["chat_files"]["folder"], str(folder))
        self.assertEqual(os.path.basename(data["task"]["chat_files"]["files"][0]["path"]), "visits.xlsx")


class PageLinesTests(unittest.TestCase):
    """The page's line about a file list that is not complete, pinned as text.

    Nothing in a Python run executes the page, so the script is read as text, as the other page tests do
    (chat_scripts). Taking a statement out, or turning its condition around, turns this test red; the browser
    check tests/browser_file_link.cjs shows the line in a real page at both sizes.
    """

    def setUp(self):
        self.thread = chat_script("chat-thread.js")

    def test_the_page_says_when_the_file_list_is_not_complete(self):
        cases = (
            # The helper itself: taken out, the draw below calls a name that is gone.
            ("the helper", "function fileListNote(task) {"),
            # The helper's guard reads the worker's flag: a listing without the field, or with it true, shows no
            # line. Turned around, a complete list would show one and an incomplete one none.
            ("the helper's guard", "if (!listing?.folder || listing.complete !== false) return null;"),
            # The line's words carry the suggestion: a copy that sorts first in the files folder, linked instead.
            ("the helper's words", "Ask Codex to copy the report to a name that sorts first in the files"),
            # The line's class, which the page styles as the other notes in the messages.
            ("the line's class", "history-note files-incomplete"),
            # The draw stands the line under the exchanges of the chat.
            ("the draw's call", "const filesNote = fileListNote(task);"),
            ("the draw's append", "if (filesNote) area.append(filesNote);"),
            # The redraw signature follows the flag, so a read that flips it redraws the line.
            ("the redraw signature", "task.chat_files?.complete,"),
        )
        for what, line in cases:
            with self.subTest(what):
                self.assertIn(line, self.thread)


if __name__ == "__main__":
    unittest.main()
