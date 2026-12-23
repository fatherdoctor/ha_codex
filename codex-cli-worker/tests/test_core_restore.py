"""The administrator's repair of a blocked app address: who may start it, its course and what is kept."""
from __future__ import annotations

import contextlib
import io
import secrets
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server
import ban_file
import core_access

CORE_URL = "http://homeassistant:8123"
APP_IP = "192.0.2.10"
OTHER_IP = "198.51.100.20"
START = datetime(2026, 12, 23, tzinfo=timezone.utc)
ROUTE = "/core-access/restore"
COUNTED = [[{
    "created_at": START.isoformat(), "title": None, "notification_id": core_access.LOGIN_NOTIFICATION_ID,
    "message": f"Login attempt from synthetic-host ({APP_IP}). See the log for details.",
}]]


class World:
    """Fakes for Home Assistant, Supervisor, the block list and the clock."""

    def __init__(self, *, listed=True, supervisor=APP_IP, answer=ban_file.REMOVED, reply=200, after=((200, APP_IP),)):
        self.listed = listed
        self.supervisor = supervisor
        self.answer = answer
        self.reply = reply
        self.after = list(after)  # what the probe gives after the restart request; the last one stays
        self.seconds = 0.0
        self.edits = 0
        self.restarts = 0
        self.hold = None

    def probe(self, _url):
        if not self.restarts:
            return 403, APP_IP
        answer = self.after.pop(0) if len(self.after) > 1 else self.after[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def edit(self, _path, _address, _backups):
        self.edits += 1
        if self.answer == ban_file.REMOVED:
            self.listed = False
        return ban_file.Result(self.answer)

    def restart(self, _credential):
        self.restarts += 1
        if self.hold:
            self.hold.wait(5)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def sleep(self, seconds):
        self.seconds += seconds

    def tracker(self, path, **changes):
        fakes = {
            "probe": self.probe, "read_supervisor": lambda _: self.supervisor, "read_bans": lambda _: self.listed,
            "create_notification": Mock(), "dismiss_notification": Mock(),
            "now": lambda: (START + timedelta(seconds=self.seconds)).isoformat(),
            "edit": self.edit, "restart": self.restart, "clock": lambda: self.seconds, "sleep": self.sleep,
        }
        return core_access.CoreAccess(path, **{**fakes, **changes})


class CoreRestoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state_file = self.root / "data" / core_access.STATE_FILE
        self.value = secrets.token_hex(16)
        self.client = server.app.test_client()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        users = [
            {"id": "admin-fixture", "is_active": True, "system_generated": False, "group_ids": ["system-admin"]},
            {"id": "member-fixture", "is_active": True, "system_generated": False, "group_ids": []},
        ]
        for name, result in (("lookup_ha_users", users), ("api_token", self.value), ("ha_token", self.value),
                             ("codex_ha_url", CORE_URL), ("read_options", {})):
            self.stack.enter_context(patch.object(server, name, return_value=result))
        self.stack.enter_context(patch.dict(server.admin_cache, clear=True))
        self.session = self.stack.enter_context(patch.object(core_access.ha_client, "ws", return_value=[[]]))
        self.log = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def use(self, world, state="banned", **changes):
        """Put a fresh tracker in the given state behind the routes."""
        self.state_file.unlink(missing_ok=True)
        tracker = world.tracker(self.state_file, **changes)
        tracker.state, tracker.address = state, None if state == "clear" else APP_IP
        self.stack.enter_context(patch.object(server, "core_access", tracker))
        return tracker

    def ingress(self, user="admin-fixture"):
        headers = {"X-Ingress-Path": "/api/hassio_ingress/fixture"}
        if user:
            headers["X-Remote-User-Id"] = user
        return {"headers": headers, "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}

    def post(self, address=APP_IP, **request):
        return self.client.post(ROUTE, json={"address": address}, **(request or self.ingress()))

    def view(self, **request):
        return self.client.get("/core-access", **(request or self.ingress())).get_json()

    def finished(self):
        """Wait for the repair's thread and return the page's view."""
        limit = time.monotonic() + 5
        while (view := self.view())["restore"] == "running":
            self.assertLess(time.monotonic(), limit, "the repair did not end")
            time.sleep(0.005)
        return view

    def test_who_may(self):
        cases = (
            ("administrator", self.ingress(), 200, True),
            ("another person", self.ingress("member-fixture"), 403, False),
            ("no user id", self.ingress(""), 403, False),
            ("API token", {"headers": {"Authorization": f"Bearer {self.value}"}}, 403, False),
        )
        for label, request, code, allowed in cases:
            with self.subTest(label):
                world = World()
                self.use(world)
                self.assertIs(self.view(**request)["can_restore"], allowed)
                self.assertEqual(self.post(**request).status_code, code)
                self.finished()
                self.assertEqual((world.edits, world.restarts), (1, 1) if allowed else (0, 0))

    def test_course(self):
        gone = (None, None)
        blocked, answers = (403, APP_IP), (200, APP_IP)
        # label, world, first state, changes, POST status, result, edits, restarts, last state
        cases = (
            ("banned", World(), "banned", {}, 200, "done", 1, 1, "clear"),
            ("restart needed", World(listed=False), "restart_needed", {}, 200, "done", 0, 1, "clear"),
            ("entry already absent", World(answer=ban_file.ABSENT), "banned", {}, 200, "done", 1, 1, "clear"),
            ("wrong address", World(), "banned", {"address": OTHER_IP}, 400, None, 0, 0, "banned"),
            ("clear", World(), "clear", {}, 409, None, 0, 0, "clear"),
            ("changed address", World(supervisor=OTHER_IP), "banned", {}, 200, "manual", 0, 0, "unknown"),
            ("unreadable file", World(listed=None), "banned", {}, 200, "manual", 0, 0, "unknown"),
            ("403 then 200", World(after=(blocked, gone, answers)), "banned", {}, 200, "done", 1, 1, "clear"),
            ("probe raises then 200", World(after=(OSError("synthetic"), answers)), "banned", {}, 200, "done", 1, 1, "clear"),
            ("sign-ins still counted", World(), "banned", {"session": COUNTED}, 200, "done", 1, 1, "counted"),
            ("restart raises", World(reply=OSError("synthetic")), "banned", {}, 200, "done", 1, 1, "clear"),
            ("restart 502", World(reply=502), "banned", {}, 200, "done", 1, 1, "clear"),
            ("restart 400", World(reply=400), "banned", {}, 200, "restart_refused", 1, 1, "restart_needed"),
            ("restart 500", World(reply=500), "banned", {}, 200, "restart_refused", 1, 1, "restart_needed"),
            ("refused edit", World(answer=ban_file.REFUSED), "banned", {}, 200, "manual", 1, 0, "banned"),
            ("no Supervisor access", World(), "banned", {"credential": ""}, 200, "manual", 0, 0, "banned"),
            ("no answer", World(after=(gone,)), "banned", {}, 200, "manual", 1, 1, "restart_needed"),
            ("lasting 403", World(after=(blocked,)), "banned", {}, 200, "manual", 1, 1, "restart_needed"),
        )
        for label, world, state, changes, code, result, edits, restarts, last_state in cases:
            with self.subTest(label), \
                 patch.object(server, "ha_token", return_value=changes.get("credential", self.value)):
                self.session.return_value = changes.get("session", [[]])
                self.use(world, state)
                response = self.post(changes.get("address", APP_IP))
                self.assertEqual(response.status_code, code)
                if code == 200:
                    self.assertEqual(response.get_json()["restore"], "running")
                view = self.finished()
                self.assertEqual((view["restore"] or {}).get("result"), result)
                self.assertEqual((world.edits, world.restarts, view["state"]), (edits, restarts, last_state))
                if label in ("no answer", "lasting 403"):
                    self.assertEqual(world.seconds, 300)

    def test_two_calls_start_one_repair(self):
        world = World()
        world.hold = threading.Event()
        self.addCleanup(world.hold.set)
        self.use(world)
        self.assertEqual([self.post().status_code, self.post().status_code], [200, 409])
        world.hold.set()
        self.assertEqual(self.finished()["restore"]["result"], "done")
        self.assertEqual((world.edits, world.restarts), (1, 1))

    def test_the_last_repair_is_kept_and_leaves_the_day_view(self):
        world = World(reply=500)
        self.use(world)
        self.post()
        view = self.finished()
        self.assertEqual(view["restored_before"], START.isoformat())
        self.assertTrue(view["restore"]["message"])
        lines = [line for line in self.log.getvalue().splitlines() if "admin-fixture" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("restart_refused", lines[0])

        kept = world.tracker(self.state_file)  # as after a start of the app
        self.assertEqual(kept.last_restore, {"time": START.isoformat(), "result": "restart_refused"})
        world.seconds = 24 * 3600 - 1
        self.assertEqual(kept.page_view(True)["restored_before"], START.isoformat())
        world.seconds = 24 * 3600
        self.assertIsNone(kept.page_view(True)["restored_before"])
        self.assertEqual(kept.page_view(True)["restore"]["result"], "restart_refused")

    def test_a_real_entry_is_removed_below_the_configuration_folder(self):
        config = self.root / "config"
        config.mkdir()
        path = config / core_access.IP_BANS_FILE
        other = f"{OTHER_IP}:\n  banned_at: '2026-12-22T00:00:00+00:00'\n"
        before = f"{APP_IP}:\n  banned_at: '2026-12-23T00:00:00+00:00'\n" + other
        path.write_text(before, encoding="utf-8")
        self.use(World(), read_bans=core_access.read_ip_bans, edit=ban_file.remove_from_file)
        with patch.object(core_access, "CONFIG_ROOT", config):
            self.post()
            self.assertEqual(self.finished()["restore"]["result"], "done")
        self.assertEqual(path.read_text(encoding="utf-8"), other)
        copies = list((self.root / "data" / "ip-bans-backups").iterdir())
        self.assertEqual([copy.read_text(encoding="utf-8") for copy in copies], [before])


if __name__ == "__main__":
    unittest.main()
