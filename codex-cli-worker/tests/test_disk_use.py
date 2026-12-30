"""The disk-space reader: what a walk of the data folder counts, when a new walk starts, and how the worker's
status route makes it, asks it, and answers with the number only.

Every folder here is made in the test under a temporary folder; the walks the tests start by hand run in the
test's own thread, so no test waits on a background thread.
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
import stat
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import disk_use  # noqa: E402

# routes_worker imports update_status, which imports websocket; a test environment without it gets a stand-in,
# as test_server.py and test_split_routes_worker.py do.
if importlib.util.find_spec("websocket") is None:
    sys.modules.setdefault("websocket", types.ModuleType("websocket"))

from flask import Flask  # noqa: E402

from routes_worker import WorkerRoutes  # noqa: E402


class FolderWalkTests(unittest.TestCase):
    """What one walk counts: files on the data folder's disk, once each; not links, not other disks, not gone files."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.data = self.base / "data"
        self.data.mkdir()

    def _walk(self, root: Path | None = None) -> int | None:
        """Start one walk on the data folder and run it here; return the number the reader then holds."""
        meter = disk_use.DiskUse(root or self.data, time_fn=lambda: 0.0, start_fn=lambda target: target())
        meter.maybe_measure()
        return meter.bytes_now()

    def test_every_file_counts_once_and_links_to_elsewhere_do_not(self) -> None:
        """A file with two names counts once; a link to a big file outside the folder counts nothing."""
        inside = self.data / "chat.json"
        inside.write_bytes(b"x" * 5000)
        os.link(inside, self.data / "chat-copy.json")
        outside = self.base / "big-outside.bin"
        outside.write_bytes(b"y" * (2 * 1024 * 1024))
        os.symlink(outside, self.data / "link-to-big")

        self.assertEqual(self._walk(), os.lstat(inside).st_blocks * 512)

    def test_a_symlink_as_the_data_root_stays_unknown(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "file.bin").write_bytes(b"x" * 4096)
        self.data.rmdir()
        self.data.symlink_to(outside, target_is_directory=True)

        self.assertIsNone(self._walk())

    def test_a_file_that_goes_away_during_the_walk_is_skipped(self) -> None:
        """The walk lists two files; one is removed before its size is read, and the other still counts."""
        keeper = self.data / "keeper.bin"
        keeper.write_bytes(b"k" * 4096)
        (self.data / "gone.bin").write_bytes(b"g" * 4096)
        real_walk = os.walk

        def walk_losing_a_file(root, *args, **kwargs):
            for dirpath, dirnames, filenames in real_walk(root, *args, **kwargs):
                victim = Path(dirpath) / "gone.bin"
                if victim.exists():
                    os.remove(victim)
                yield dirpath, dirnames, filenames

        with patch.object(disk_use.os, "walk", side_effect=walk_losing_a_file):
            self.assertEqual(self._walk(), os.lstat(keeper).st_blocks * 512)

    def test_only_files_on_the_data_folders_own_disk_count(self) -> None:
        """A file whose disk differs from the data folder's is skipped; one on the same disk counts its blocks."""
        name = "elsewhere.bin"
        root_info = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_dev=42, st_ino=1, st_blocks=8)

        def fake_lstat(path):
            if str(path) == str(self.data):
                return root_info
            return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_dev=FAKE_DEV[0], st_ino=2, st_blocks=100)

        for case, dev, expected in (("its own disk", 42, 100 * 512), ("another disk", 7, 0)):
            FAKE_DEV = [dev]
            with self.subTest(case):
                with (
                    patch.object(disk_use.os, "walk", return_value=iter([(str(self.data), [], [name])])),
                    patch.object(disk_use.os, "lstat", side_effect=fake_lstat),
                ):
                    self.assertEqual(self._walk(), expected)

    def test_other_disks_are_not_descended(self) -> None:
        """A mounted directory is pruned before the walk can enter it."""
        root_info = SimpleNamespace(st_dev=42, st_mode=stat.S_IFDIR)
        other_info = SimpleNamespace(st_dev=7, st_mode=stat.S_IFDIR)
        directories = ["mount"]
        with (
            patch.object(disk_use.os, "walk", return_value=iter([(str(self.data), directories, [])])),
            patch.object(disk_use.os, "lstat", side_effect=[root_info, other_info]),
        ):
            self.assertEqual(disk_use._folder_bytes(self.data), 0)
        self.assertEqual(directories, [])

    def test_root_scan_failure_keeps_last_value(self) -> None:
        """An error opening the root is a failed walk, not an empty folder."""
        meter = disk_use.DiskUse(self.data, time_fn=lambda: 0, start_fn=lambda target: target())
        meter.maybe_measure()
        last = meter.bytes_now()

        def failed_walk(root, **kwargs):
            kwargs["onerror"](PermissionError(13, "unreadable", str(root)))
            return iter(())

        with patch.object(disk_use.os, "walk", side_effect=failed_walk):
            meter._measure()
        self.assertEqual(meter.bytes_now(), last)


class MeasureTimingTests(unittest.TestCase):
    """When a walk starts: never inside the request, one at a time, and not more than once an hour."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name) / "data"
        self.data.mkdir()
        (self.data / "file.bin").write_bytes(b"x" * 2048)
        self.clock = [0.0]
        self.started: list = []
        self.meter = disk_use.DiskUse(
            self.data, time_fn=lambda: self.clock[0], start_fn=self.started.append
        )

    def test_the_first_answer_is_none_and_does_not_wait(self) -> None:
        """Before any walk finishes the reader answers None at once, and the request does not run the walk."""
        self.assertIsNone(self.meter.bytes_now())
        self.meter.maybe_measure()
        self.assertEqual(len(self.started), 1)
        self.assertIsNone(self.meter.bytes_now())
        self.started[0]()
        self.assertIsNotNone(self.meter.bytes_now())

    def test_the_walk_starts_with_the_lock_free(self) -> None:
        """maybe_measure does not hold the lock while it starts the walk; a start function that runs it on the spot finishes."""
        finished = threading.Event()

        def inline(target: Callable[[], None]) -> None:
            target()
            finished.set()

        meter = disk_use.DiskUse(self.data, time_fn=lambda: self.clock[0], start_fn=inline)
        asker = threading.Thread(target=meter.maybe_measure, daemon=True)
        asker.start()
        self.assertTrue(finished.wait(10), "maybe_measure held the lock while it started the walk")
        asker.join(10)
        self.assertIsNotNone(meter.bytes_now())

    def test_a_start_that_fails_leaves_the_reader_free_for_the_next_question(self) -> None:
        """When starting the walk fails, the reader is not left marked as running, so the next question starts one."""
        attempts: list = []

        def flaky_start(target: Callable[[], None]) -> None:
            attempts.append(target)
            if len(attempts) == 1:
                raise RuntimeError("the worker has no threads left")

        meter = disk_use.DiskUse(self.data, time_fn=lambda: self.clock[0], start_fn=flaky_start)
        meter.maybe_measure()
        meter.maybe_measure()

        self.assertEqual(len(attempts), 2)
        self.assertIsNone(meter.bytes_now())

    def test_only_one_walk_runs_at_a_time_and_an_hour_passes_between_walks(self) -> None:
        """A second question while a walk runs starts none; within the hour none starts; past the hour one does."""
        self.meter.maybe_measure()
        self.meter.maybe_measure()
        self.assertEqual(len(self.started), 1)
        self.started[0]()
        self.meter.maybe_measure()
        self.assertEqual(len(self.started), 1)
        self.clock[0] = disk_use.MEASURE_EVERY_SECONDS
        self.meter.maybe_measure()
        self.assertEqual(len(self.started), 2)
        self.started[1]()

    def test_a_failed_walk_keeps_the_last_number(self) -> None:
        """When the walk cannot run at all, the reader still holds the number from the last good walk."""
        self.meter.maybe_measure()
        self.started[0]()
        last = self.meter.bytes_now()
        self.assertIsNotNone(last)
        with patch.object(disk_use, "_folder_bytes", side_effect=OSError("the folder is gone")):
            self.clock[0] = disk_use.MEASURE_EVERY_SECONDS
            self.meter.maybe_measure()
            self.assertEqual(len(self.started), 2)
            self.started[1]()
        self.assertEqual(self.meter.bytes_now(), last)

    def test_a_data_folder_that_is_not_there_stays_unknown(self) -> None:
        """A walk of a folder that cannot be read fails, and the reader never shows 0 for it."""
        meter = disk_use.DiskUse(
            self.data / "missing", time_fn=lambda: self.clock[0], start_fn=self.started.append
        )
        meter.maybe_measure()
        self.started[0]()
        self.assertIsNone(meter.bytes_now())


class StatusRouteTests(unittest.TestCase):
    """The status route's side of the reader: it makes one from its own data folder, asks it on every status,
    and answers with the last number only."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "data"
        self.folder.mkdir()
        (self.folder / "chat.json").write_bytes(b"x" * 2048)

    def _routes(self) -> WorkerRoutes:
        """WorkerRoutes with one stand-in reader per parameter; the disk reader is the real one it makes."""
        stand_ins = {
            name: (lambda *args, **keywords: {})
            for name in inspect.signature(WorkerRoutes.__init__).parameters
            if name != "self"
        }
        stand_ins["paths"] = SimpleNamespace(data_root=self.folder)
        stand_ins["state"] = SimpleNamespace(lock=threading.Lock(), tasks={}, message_queue=[])
        stand_ins["account_access"] = lambda: SimpleNamespace(snapshot=lambda login: {})
        stand_ins["github_service"] = lambda: SimpleNamespace(status=lambda: {})
        stand_ins["working_chats_locked"] = lambda: {"active_task_ids": []}
        return WorkerRoutes(**stand_ins)

    def test_status_returns_the_cached_value_even_when_the_first_walk_finishes_quickly(self) -> None:
        expected = (self.folder / "chat.json").stat().st_blocks * 512

        def fast_meter(root: Path) -> disk_use.DiskUse:
            return real_meter(root, start_fn=lambda target: target())

        real_meter = disk_use.DiskUse
        with patch.object(disk_use, "DiskUse", side_effect=fast_meter):
            routes = self._routes()

        with Flask("disk-status-test").test_request_context():
            first = routes.status().get_json()
            second = routes.status().get_json()

        self.assertIsNone(first["disk_used_bytes"])
        self.assertEqual(second["disk_used_bytes"], expected)
        self.assertNotIn(str(self.folder), json.dumps(second))


if __name__ == "__main__":
    unittest.main()
