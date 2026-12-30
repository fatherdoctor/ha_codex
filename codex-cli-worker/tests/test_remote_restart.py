"""A saved chat can send while the Remote Control socket is being restored."""
from __future__ import annotations

import socket
import threading
import unittest
from unittest.mock import patch

import test_app_turns
from test_remote_host import DOWN, RUNS, House

from test_shared_host import server
import remote_host


class RemoteRestartTests(unittest.TestCase):
    def test_a_saved_chat_sends_after_remote_control_recovers_or_stays_down(self):
        cases = (
            ("missing socket, starts again", False, True),
            ("refused connection, starts again", True, True),
            ("missing socket, cannot start", False, False),
            ("refused connection, cannot start", True, False),
        )
        for label, refused, restarts in cases:
            with self.subTest(label=label):
                page = test_app_turns.RemoteTurnTests()
                try:
                    page.setUp()
                    self.send_during_restart(page, refused, restarts)
                finally:
                    page.doCleanups()

    def send_during_restart(self, page, refused, restarts):
        house = House(page)
        self.assertEqual(house.started()["state"], "ready")
        path = house.root / "control.sock"
        if refused:
            with socket.socket(socket.AF_UNIX) as dead:
                dead.bind(str(path))
        house.host.gone = lambda: remote_host.socket_gone(path)
        house.answers["version"] = [DOWN, RUNS] if restarts else [DOWN]
        if not restarts:
            house.answers["start"] = [DOWN]
        house.hold = "start"
        page.addCleanup(house.release.set)

        def connect(_path):
            if house.host.gone():
                return remote_host.HostLine.connect(path)
            return page.peer.line

        page.host.connector = connect
        sent = threading.Event()
        destinations = []

        def send(task_id, *_args, **_kwargs):
            destinations.append(server.live_host_for(task_id))
            sent.set()

        page.launch.side_effect = send
        page.enterContext(patch.object(server, "remote_control_supervisor", house.host))
        response = page.client.post(
            f"/tasks/{test_app_turns.CHAT}/continue", json={"message": "Check the garage"}, **page.ingress
        )
        self.assertLess(response.status_code, 300)
        self.assertTrue(house.entered.wait(2), "Remote Control should start again as soon as the chat sends")
        self.assertNotEqual(house.host.snapshot()["state"], "ready")
        self.assertFalse(sent.is_set())
        with socket.socket(socket.AF_UNIX) as listener:
            if restarts:
                path.unlink(missing_ok=True)
                listener.bind(str(path))
                listener.listen()
            house.release.set()
            self.assertTrue(sent.wait(4), "The chat should send once Remote Control's start finishes")
            self.assertEqual(destinations, [page.host if restarts else None])
            self.assertEqual(house.host.snapshot()["state"], "ready" if restarts else "error")
            self.assertIsNone(page.get()["queued_message"])
