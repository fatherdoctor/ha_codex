"""How much disk space the add-on keeps in its own data folder, in bytes.

The size is measured in a background thread when the worker's status route asks for it, never inside the
request: the route answers at once with the last number. A walk counts the space on the disk of every file
under the data folder (st_blocks * 512), skips links and files on another disk, and counts a file with
several names once. A file that goes away or cannot be read during the walk is skipped; a failed walk keeps
the last number. No path or file name leaves this module: the route reports only the number.
"""
from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path
from typing import Callable

# A new walk starts when the status route is asked and the last finished walk is at least this many seconds old.
MEASURE_EVERY_SECONDS = 3600


def _folder_bytes(root: Path) -> int:
    """Return the disk space in bytes of every file under root; a file that goes away or cannot be read is skipped."""
    root_info = os.lstat(root)
    if not stat.S_ISDIR(root_info.st_mode):
        raise NotADirectoryError
    root_dev = root_info.st_dev
    total = 0
    seen: set[tuple[int, int]] = set()
    def onerror(error: OSError) -> None:
        if error.filename == os.fspath(root):
            raise error

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=onerror):
        for name in dirnames[:]:
            try:
                info = os.lstat(os.path.join(dirpath, name))
            except OSError:
                dirnames.remove(name)
                continue
            if stat.S_ISLNK(info.st_mode) or info.st_dev != root_dev:
                dirnames.remove(name)
        for name in filenames:
            try:
                info = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or info.st_dev != root_dev:
                continue
            key = (info.st_dev, info.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += info.st_blocks * 512
    return total


def _start_thread(target: Callable[[], None]) -> None:
    """Run target in one background daemon thread."""
    threading.Thread(target=target, name="disk-use", daemon=True).start()


class DiskUse:
    """The data folder's size in bytes as last measured, or None while no walk has finished.

    maybe_measure() starts at most one background walk, when none runs and the last finished walk is at least
    MEASURE_EVERY_SECONDS old; bytes_now() answers at once and never waits. A failed walk keeps the last number.
    """

    def __init__(
        self,
        data_root: Path,
        time_fn: Callable[[], float] = time.monotonic,
        start_fn: Callable[[Callable[[], None]], None] = _start_thread,
    ) -> None:
        """Keep the data folder, the clock for the hour, and how a walk is started."""
        self._root = Path(data_root)
        self._time = time_fn
        self._start = start_fn
        self._lock = threading.Lock()
        self._size: int | None = None
        self._measured_at: float | None = None
        self._running = False

    def bytes_now(self) -> int | None:
        """Return the last measured size in bytes, or None while no walk has finished."""
        with self._lock:
            return self._size

    def maybe_measure(self) -> None:
        """Start a background walk when none runs and the last finished one is at least an hour old; never waits."""
        with self._lock:
            if self._running:
                return
            if self._measured_at is not None and self._time() - self._measured_at < MEASURE_EVERY_SECONDS:
                return
            self._running = True
        # The walk starts with the lock free: _measure takes the lock when it finishes, and a start function that
        # runs the walk on the spot (the tests do) would wait forever on a lock this call still held. A start that
        # fails leaves the reader not running, so the next question can start a walk again.
        try:
            self._start(self._measure)
        except RuntimeError:
            with self._lock:
                self._running = False

    def _measure(self) -> None:
        """Walk the data folder in the background thread; a failed walk keeps the last number."""
        try:
            size = _folder_bytes(self._root)
        except OSError:
            size = None
        with self._lock:
            if size is not None:
                self._size = size
            self._measured_at = self._time()
            self._running = False
