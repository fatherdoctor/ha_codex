"""The door of the terminal (terminal_door.py, the option `terminal`): who may pass, and what can never pass.

A bare Flask app carries the blueprint and one test route. No terminal is started here. All data is invented.
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from flask import Flask

from app_folders import isolated_app_folders
from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import terminal_door  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]
ON = {"terminal": True}
ADMIN = ({"user_id": "rivet-id", "name": "Rivet"}, "")
NOT_ADMIN = (None, "Only a Home Assistant administrator can open the terminal.")
COULD_NOT_ASK = (None, "Home Assistant could not verify your account.")
SAME = {"Sec-Fetch-Site": "same-origin"}
UPGRADE = {"Connection": "Upgrade", "Upgrade": "websocket"}
HOST = "home.example:8123"
ROUTE = "/terminal/ping"
NO_ROUTE = "/terminal/no/such/path"
WORKER_HEADER = "X-Codex-Worker-Token"

# name, options, what admin answers, headers, path, answer to a plain request, answer to an upgrade
CASES = [
    ("option missing", {}, ADMIN, SAME, ROUTE, 404, 404),
    ("option false", {"terminal": False}, ADMIN, SAME, ROUTE, 404, 404),
    ("option is the text true", {"terminal": "true"}, ADMIN, SAME, ROUTE, 404, 404),
    ("option off, a path no route has", {}, ADMIN, SAME, NO_ROUTE, 404, 404),
    ("not an administrator", ON, NOT_ADMIN, SAME, ROUTE, 403, 403),
    ("Home Assistant did not answer", ON, COULD_NOT_ASK, SAME, ROUTE, 403, 403),
    ("administrator, same origin", ON, ADMIN, SAME, ROUTE, 200, 200),
    ("administrator, cross-site", ON, ADMIN, {"Sec-Fetch-Site": "cross-site"}, ROUTE, 403, 403),
    ("administrator, same-site", ON, ADMIN, {"Sec-Fetch-Site": "same-site"}, ROUTE, 403, 403),
    ("administrator, no Sec-Fetch-Site, another Origin", ON, ADMIN,
     {"Origin": "https://elsewhere.example", "X-Forwarded-Host": HOST}, ROUTE, 403, 403),
    ("administrator, no Sec-Fetch-Site, the page's own Origin", ON, ADMIN,
     {"Origin": "http://" + HOST, "X-Forwarded-Host": HOST}, ROUTE, 200, 200),
    ("no Sec-Fetch-Site, another Origin, only Host", ON, ADMIN,
     {"Origin": "https://elsewhere.example", "Host": HOST}, ROUTE, 403, 403),
    ("no Sec-Fetch-Site, the page's own Origin, only Host", ON, ADMIN, {"Origin": "http://" + HOST, "Host": HOST}, ROUTE, 200, 200),
    ("no Sec-Fetch-Site, an Origin with no host", ON, ADMIN, {"Origin": "null", "Host": HOST}, ROUTE, 403, 403),
    ("no Sec-Fetch-Site and no Origin: a page that loads over plain HTTP", ON, ADMIN, {"Host": HOST}, ROUTE, 200, 403),
    ("administrator, Sec-Fetch-Site none", ON, ADMIN, {"Sec-Fetch-Site": "none"}, ROUTE, 200, 403),
    ("administrator, a path no route has", ON, ADMIN, SAME, NO_ROUTE, 404, 404),
    ("administrator, the prefix itself", ON, ADMIN, SAME, "/terminal", 404, 404),
    ("not an administrator, a path no route has", ON, NOT_ADMIN, SAME, NO_ROUTE, 403, 403),
    ("not an administrator, the prefix itself", ON, NOT_ADMIN, SAME, "/terminal/", 403, 403),
]


def app_with_door(options, admin):
    """Return a test client of a bare app with the door and one route behind it, as a later change adds one."""
    blueprint = terminal_door.door(lambda: options, admin)

    def ping():
        return "pong"

    blueprint.add_url_rule("/ping", "ping", ping, methods=["GET", "POST", "PUT", "DELETE"])
    blueprint.add_url_rule("/ping", "ping_upgrade", ping, websocket=True)
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    return app.test_client()


def recording(answer):
    """Return an admin function that gives one answer, and the list of what it was asked."""
    asked = []

    def admin(action):
        asked.append(action)
        return answer

    return admin, asked


class DoorTests(unittest.TestCase):
    """Every request under /terminal meets the same check before any route."""

    def test_each_case_as_a_plain_request_and_as_an_upgrade(self):
        for name, options, answer, headers, path, plain, upgrade in CASES:
            for kind, extra, expected in (("plain", {}, plain), ("upgrade", UPGRADE, upgrade)):
                with self.subTest(case=name, kind=kind):
                    admin, asked = recording(answer)
                    response = app_with_door(options, admin).get(path, headers={**headers, **extra})
                    self.assertEqual(response.status_code, expected)
                    if expected == 200:
                        self.assertEqual(response.get_data(as_text=True), "pong")
                    if not terminal_door.enabled(options):
                        self.assertEqual(asked, [], "admin was asked while the option is off")
                    if answer[0] is None and expected == 403:
                        self.assertEqual(response.get_data(as_text=True), answer[1])

    def test_every_method_meets_the_check(self):
        for method in ("POST", "PUT", "DELETE", "OPTIONS", "PATCH"):
            for name, options, answer, expected in (("off", {}, ADMIN, 404), ("not an administrator", ON, NOT_ADMIN, 403),
                                                    ("another site", ON, ADMIN, 403)):
                with self.subTest(method=method, case=name):
                    headers = {"Sec-Fetch-Site": "cross-site"} if name == "another site" else SAME
                    client = app_with_door(options, recording(answer)[0])
                    self.assertEqual(client.open(ROUTE, method=method, headers=headers).status_code, expected)

    def test_an_origin_that_nothing_can_be_compared_with_is_refused(self):
        self.assertTrue(terminal_door.from_another_site("GET", {"Origin": "http://" + HOST}))
        self.assertTrue(terminal_door.from_another_site("POST", {"Host": HOST}), "a post with no Origin")

    def test_an_open_terminal_closes_when_the_answer_changes(self):
        def broken(action):
            raise RuntimeError("no answer")

        cases = [("on, administrator", ON, recording(ADMIN)[0], True),
                 ("option turned off", {"terminal": False}, recording(ADMIN)[0], False),
                 ("no longer an administrator", ON, recording(NOT_ADMIN)[0], False),
                 ("Home Assistant did not answer", ON, recording(COULD_NOT_ASK)[0], False),
                 ("the question failed", ON, broken, False)]
        for name, options, admin, expected in cases:
            with self.subTest(case=name):
                self.assertIs(terminal_door.still_open(lambda: options, admin), expected)


class RealAdminCheckTests(unittest.TestCase):
    """With the worker's own ingress_admin behind the door: the API token and a user who is no administrator stay out."""

    def test_only_an_ingress_administrator_passes(self):
        worker_key = "x" * 40
        users = [{"id": "rivet-id", "name": "Rivet", "is_active": True, "group_ids": ["system-admin"]},
                 {"id": "moss-id", "name": "Moss", "is_active": True, "group_ids": ["system-users"]}]
        proxy = {"REMOTE_ADDR": server.INGRESS_PROXY_IP}

        def through_ingress(user_id):
            return {**SAME, "X-Ingress-Path": "/api/hassio_ingress/door", "X-Remote-User-Id": user_id}

        cases = [
            ("the API token alone", {**SAME, "Authorization": "Bearer " + worker_key,
                                     WORKER_HEADER: worker_key}, {}, 403),
            ("the API token from the proxy's address", {**SAME, "Authorization": "Bearer " + worker_key,
                                                         WORKER_HEADER: worker_key}, proxy, 403),
            ("Ingress, a user outside system-admin", through_ingress("moss-id"), proxy, 403),
            ("Ingress, no user named", through_ingress(""), proxy, 403),
            ("an administrator's headers, not from Ingress", through_ingress("rivet-id"), {}, 403),
            ("Ingress, an administrator", through_ingress("rivet-id"), proxy, 200),
        ]
        with patch.object(server, "lookup_ha_users", return_value=users), \
                patch.object(server, "admin_cache", {}), \
                patch.object(server, "api_token", return_value=worker_key):
            client = app_with_door(ON, server.ingress_admin)
            for name, headers, environ, expected in cases:
                with self.subTest(case=name):
                    response = client.get(ROUTE, headers=headers, environ_base=environ)
                    self.assertEqual(response.status_code, expected)
        with patch.object(server, "lookup_ha_users", side_effect=RuntimeError("offline")), \
                patch.object(server, "admin_cache", {}):
            response = app_with_door(ON, server.ingress_admin).get(
                ROUTE, headers=through_ingress("rivet-id"), environ_base=proxy)
            self.assertEqual(response.status_code, 403, "Home Assistant does not answer")


class FolderTests(unittest.TestCase):
    """The folder of the sockets is private, and nothing else in its place is ever used."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_the_folder_is_private_and_a_second_call_works(self):
        folder = self.root / "door"
        terminal_door.prepare_folder(folder)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        folder.chmod(0o755)
        terminal_door.prepare_folder(folder)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_anything_else_in_its_place_is_refused(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        link, file, foreign = self.root / "link", self.root / "file", self.root / "foreign"
        link.symlink_to(elsewhere, target_is_directory=True)
        file.write_text("synthetic\n", encoding="utf-8")
        foreign.mkdir()
        for name, path, user in (("a link", link, os.geteuid()), ("a file", file, os.geteuid()),
                                 ("a folder of another owner", foreign, os.geteuid() + 1)):
            with self.subTest(case=name), patch.object(terminal_door.os, "geteuid", return_value=user):
                with self.assertRaises(terminal_door.FolderError):
                    terminal_door.prepare_folder(path)
        self.assertEqual(list(elsewhere.iterdir()), [])


class StartTests(unittest.TestCase):
    """codex-bwrap hides only a folder that exists, so the worker makes it before the first sandbox."""

    def start(self, prepare=None):
        """Run server.main() up to the first sandbox; return what was in the folder's place then."""
        seen = []

        class FirstSandbox(Exception):
            """Ends main() where the first sandbox would start."""

        def first_sandbox():
            seen.append(server.TERMINAL_FOLDER.stat().st_mode & 0o7777 if server.TERMINAL_FOLDER.is_dir() else None)
            raise FirstSandbox

        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_app_folders(server, base))
        server.TERMINAL_FOLDER.rmdir()
        if prepare:
            prepare(server.TERMINAL_FOLDER)
        with patch.multiple(server, read_options=lambda: {}, make_worker_undumpable=lambda: True,
                            write_full_access_requirements_at_start=lambda: None, refresh_core_address=lambda: None,
                            codex_version_status=lambda: {"version": "invented", "error": ""},
                            sandbox_readiness=first_sandbox), \
                patch.object(server.protected_policy, "policy_problem", return_value=""), \
                contextlib.redirect_stdout(io.StringIO()) as log, self.assertRaises(FirstSandbox):
            server.main()
        return seen, log.getvalue()

    def test_the_folder_is_there_before_the_first_sandbox(self):
        self.assertEqual(self.start()[0], [0o700])

    def test_a_folder_that_cannot_be_used_does_not_stop_the_start(self):
        seen, log = self.start(lambda folder: folder.write_text("synthetic", encoding="utf-8"))
        self.assertEqual(seen, [None])
        self.assertIn("The terminal's folder cannot be used", log)


class ConfigurationTests(unittest.TestCase):
    """The option is off by default, and the app opens no port and no panel for people who are not administrators."""

    def test_off_by_default_with_no_port(self):
        config = yaml.safe_load((WORKER / "config.yaml").read_text(encoding="utf-8"))
        self.assertIs(config["options"]["terminal"], False)
        self.assertEqual(config["schema"]["terminal"], "bool")
        self.assertNotIn("ports", config)
        self.assertIsNot(config.get("panel_admin"), False)
        self.assertEqual(terminal_door.TTYD_SOCKET.parent, terminal_door.FOLDER)
        self.assertEqual(terminal_door.TMUX_SOCKET.parent, terminal_door.FOLDER)
        self.assertEqual(terminal_door.TTYD_SOCKET.suffix, ".sock")


if __name__ == "__main__":
    unittest.main()
