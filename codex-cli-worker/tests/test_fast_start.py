"""A start of the live Codex process that fails: it counts once, a pause follows, and the fast start stays on.

The fake processes and the base classes come from test_codex_host.py (the host alone) and test_live_exchange.py (a
message through the real run_task). No Codex program and no network.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import codex_host  # noqa: E402
from test_codex_host import FakeCodex, HostTest, wait_until  # noqa: E402
from test_live_exchange import LiveCodex, LiveExchangeCase  # noqa: E402

# How a process can fail before it is ready.
FAILED_STARTS = {
    "it exits at once": lambda process: process.crash(),
    "its input is closed": lambda process: process.broken.add("initialize"),
    "its input closes after the first reply": lambda process: process.broken.add("initialized"),
    "it answers nothing": lambda process: process.silent.add("initialize"),
}


class FailedStartTests(HostTest):
    def fail_start(self, spawned: int) -> None:
        """Ask for the process once: one try is made, it fails, and no other try follows by itself."""
        self.assertFalse(self.host.ready_for_message())
        self.assertTrue(wait_until(lambda: not self.host.running() and self.processes[-1].reaped))
        time.sleep(0.1)
        self.assertEqual(len(self.processes), spawned)

    def test_a_failed_start_is_tried_again_after_a_pause(self) -> None:
        for name, fail in FAILED_STARTS.items():
            with self.subTest(start=name):
                self.processes.clear()
                self.host = self.make_host()
                self.on_spawn = fail
                self.fail_start(spawned=1)
                self.on_spawn = lambda process: None
                self.assertFalse(self.host.ready_for_message(), "the pause runs")
                self.assertEqual(len(self.processes), 1)
                self.clock.now += codex_host.START_PAUSE
                self.assertTrue(self.host.ready_for_message())
                self.assertEqual(len(self.processes), 2)

    def test_three_failed_starts_in_ten_minutes_pause_for_an_hour(self) -> None:
        self.on_spawn = FakeCodex.crash
        for number in (1, 2, 3):
            self.fail_start(spawned=number)
            self.clock.now += codex_host.START_PAUSE
        self.on_spawn = lambda process: None
        self.assertFalse(self.host.ready_for_message())
        self.assertEqual(len(self.processes), 3)
        self.clock.now += codex_host.CRASH_PAUSE
        self.assertTrue(self.host.ready_for_message())

    def test_a_crash_and_the_failed_start_after_it_count_as_two(self) -> None:
        self.start()
        self.on_spawn = FakeCodex.crash
        self.codex.crash()
        self.assertTrue(wait_until(lambda: len(self.processes) == 2 and self.processes[1].reaped))
        self.clock.now += codex_host.START_PAUSE
        self.on_spawn = lambda process: None
        self.assertTrue(self.host.ready_for_message(), "the third try is still allowed")


class FailedStartMessageTests(LiveExchangeCase, unittest.TestCase):
    def test_messages_are_answered_and_the_live_process_comes_back(self) -> None:
        now = [self.host.clock()]
        self.host.clock = lambda: now[0]

        def next_live() -> LiveCodex:
            live = LiveCodex()
            if not self.spawned:
                live.lines.put("")  # The first process ends at once.
            return live

        self.next_live = next_live
        first = self.message()
        second = self.message(first["session_id"])
        self.assertEqual([first["status"], second["status"]], ["completed", "completed"])
        self.assertEqual((len(self.spawned), len(self.started_alone)), (1, 2))
        now[0] += codex_host.START_PAUSE
        self.assertEqual(self.message(first["session_id"])["status"], "completed")
        self.assertEqual((len(self.spawned), len(self.started_alone)), (2, 2), "the live process took the message")


if __name__ == "__main__":
    unittest.main()
