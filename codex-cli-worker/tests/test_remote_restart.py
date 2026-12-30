"""A message of the page while the Remote Control host's socket does not answer: the host is looked at at once and
started again, the message waits for that start only, and it runs on a process of its own when the host stays down.
No Codex runs.
"""
from __future__ import annotations

import threading
import unittest
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import remote_host
import worker_constants

START_SECONDS = 0.3


class Service:
    """The Remote Control host as a message sees it: the saved choice, the socket, the state, and the look at once."""

    def __init__(self, listens: bool, after: str) -> None:
        self.listens, self.after = listens, after
        self.state = "ready"  # What the page shows before anybody looked.
        self.back = False  # Whether a new host took the page's connection.
        self.looks: list[bool] = []
        self.timer: threading.Timer | None = None

    def enabled(self) -> bool:
        return True

    def gone(self) -> bool:
        return not self.listens

    def revive(self, start: bool = True) -> str:
        self.looks.append(start)
        if self.state == "ready" and start:
            self.state = "starting"
            self.timer = threading.Timer(START_SECONDS, self.end_start)
            self.timer.start()
        elif self.state == "ready":
            self.state = "error"
        return self.state

    def end_start(self) -> None:
        self.back = self.listens = self.after == "ready"
        self.state = self.after


class MessageWhileTheHostIsGoneTests(unittest.TestCase):
    """The join limit is zero in every case: a message that gets the host's connection waited for the start alone."""

    def test_a_message_waits_for_the_new_host_or_runs_without_it(self) -> None:
        cases = (  # label, a host listens, the state after the start, the handoff, an own process runs, outcome, looks
            ("the host starts again", False, "ready", "", False, "the shared host", [True]),
            ("the host does not start", False, "error", "", False, "a process of its own", [True, True]),
            ("an exchange runs on a process of its own", False, "", "", True, "a process of its own", [False]),
            ("a restart is under way", False, "", "restarting", False, "refused", []),
            ("a host listens and the connection stays down", True, "", "", False, "refused", []),
        )
        for label, listens, after, handoff, own_process, outcome, looks in cases:
            with self.subTest(label=label):
                service = Service(listens, after)
                host = Mock(spec=remote_host.SharedHost)
                host.join.side_effect = lambda service=service: service.back
                with patch.object(server.state, "live_codex", host), \
                        patch.object(server.state, "shared_handoff", handoff), \
                        patch.object(server.state, "taken_back", set()), \
                        patch.object(server.state, "running_processes", {"other": object()} if own_process else {}), \
                        patch.object(server, "remote_control_supervisor", service), \
                        patch.object(server, "remote_control_refusal", return_value=""), \
                        patch.object(worker_constants, "SHARED_JOIN_SECONDS", 0), \
                        patch.object(server, "checkpoint"):
                    try:
                        if outcome == "refused":
                            with self.assertRaises(server.LaunchRefused) as caught:
                                server.live_host_for("task")
                            self.assertEqual(caught.exception.summary, server.SHARED_NOT_READY)
                        else:
                            taken = server.live_host_for("task")
                            self.assertIs(taken, host if outcome == "the shared host" else None)
                    finally:
                        if service.timer is not None:
                            service.timer.join()
                self.assertEqual(service.looks, looks)
                if outcome == "a process of its own":
                    self.assertEqual(service.state, "error", "a host that is down is not shown as ready")


if __name__ == "__main__":
    unittest.main()
