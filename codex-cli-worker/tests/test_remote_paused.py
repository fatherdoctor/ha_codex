"""Remote Control is back after its pause: the page shows it, the owner's saved choice starts Codex's own host again, a
sign-out stops the host, and config.toml gives the host what the page passes as options.

No Codex runs here: FakeCodex answers the host's commands. test_remote_host.py checks the host itself.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import secrets
import stat
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app_folders import isolated_app_folders
from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import hass_mcp
import remote_host

ADMIN = ({"user_id": "rivet-id"}, "")
OTHER_PERSON = (None, "Only a Home Assistant administrator can do this.")
HOUSE_ACCESS = ("HA_TOKEN", "HA_URL")


class FakeCodex:
    """Answer the host's commands as Codex does, and keep each command in `commands`."""

    def __init__(self, stop_code: int = 0) -> None:
        self.stop_code = stop_code
        self.commands: list[str] = []

    def __call__(self, arguments, **_options):
        command = " ".join(arguments)
        self.commands.append(command)
        if "stop" in arguments:
            return self.stop_code, json.dumps({"status": "stopped"}) if self.stop_code == 0 else ""
        if "start" in arguments:
            return 0, json.dumps({"status": "connected", "serverName": "Home Assistant"})
        return 0, json.dumps({"status": "running"})


class RemoteCase(unittest.TestCase):
    """A worker on temporary folders, with a new host on FakeCodex in the place of the real one."""

    def setUp(self) -> None:
        self.enterContext(patch.dict(server.os.environ, {"ADDON_VERSION": "0.6.0-beta.1"}))
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_app_folders(server, self.base))
        (self.base / "media").mkdir()
        self.enterContext(patch.dict(server.working_folder_choice, {"folder": None}))
        self.enterContext(patch.multiple(
            server, MEDIA_ROOT=self.base / "media", CODEX_WORKDIR=self.base / "media" / ".agents" / "codex"))
        self.enterContext(patch.object(remote_host, "socket_folder", return_value=self.base / "socket"))
        self.enterContext(patch.object(server, "api_token", return_value="fixture"))
        self.codex = FakeCodex()
        self.new_host()

    def new_host(self, choice: bool | None = None, stop_code: int = 0):
        """Put a new host in the worker, with this saved choice; None saves nothing."""
        self.codex = FakeCodex(stop_code)
        host = server.make_remote_host()
        host.run = self.codex
        host.signed_in = lambda: True
        host.state_path.unlink(missing_ok=True)
        if choice is not None:
            # The file as versions since 0.5.0 wrote it, the paused ones included.
            host.state_path.write_text(json.dumps({"enabled": choice}), encoding="utf-8")
        self.enterContext(patch.object(server, "remote_control_supervisor", host))
        return host

    def wait_until_ready(self, host) -> None:
        deadline = time.monotonic() + 10
        while host.snapshot()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(host.snapshot()["state"], "ready")


class PageTests(unittest.TestCase):
    def test_the_page_has_every_remote_part_and_no_mark_that_hides_them(self) -> None:
        with patch.dict(server.os.environ, {"ADDON_VERSION": "0.6.0-beta.1"}):
            page = server.render_index()
        self.assertNotIn("data-remote-paused", page)
        for part in ("remote-status-row", "app-pairing-section", "connection-dialog", "remote-control-section"):
            with self.subTest(part=part):
                self.assertIn(f'id="{part}"', page)


class StartTests(RemoteCase):
    def test_the_start_follows_the_saved_choice_and_the_sign_in_and_always_watches(self) -> None:
        cases = (  # name, saved choice, signed in, whether the host starts
            ("on since before the pause", True, True, True),
            ("on, signed out", True, False, False),
            ("off", False, True, False),
            ("never chosen", None, True, False),
        )
        for name, choice, signed_in, starts in cases:
            with self.subTest(name):
                host = self.new_host(choice)
                host.signed_in = lambda answer=signed_in: answer
                watching = threading.Event()
                with patch.object(host, "watch", side_effect=watching.set):
                    server.resume_remote_control()
                    self.assertTrue(watching.wait(10))
                if starts:
                    self.wait_until_ready(host)
                    self.assertIn(" ".join(remote_host.START), self.codex.commands)
                else:
                    self.assertEqual((host.snapshot()["state"], self.codex.commands), ("off", []))
                self.assertEqual(host.enabled(), bool(choice))

    def test_the_worker_starts_it_in_one_place(self) -> None:
        main = inspect.getsource(server.main)
        self.assertEqual(main.count("resume_remote_control()"), 1)
        self.assertNotIn("remote_control_supervisor", main)


class SignOutTests(RemoteCase):
    def sign_out(self, host):
        """Sign out with a `codex logout` that works; return the reply and whether the host was stopped before it."""
        stop = " ".join(remote_host.STOP)
        stopped_first = []

        def codex_logout(*_args, **_options):
            stopped_first.append(stop in self.codex.commands)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.multiple(server, active_task_id=lambda: None, auth_status_payload=lambda: {}, auth_state={},
                            auth_process=None, codex_login_status=lambda: {"status_ok": False},
                            dismiss_persistent_notification=MagicMock(), forget_default_model=MagicMock(),
                            notify=MagicMock(), refresh_usage_status_async=MagicMock()), \
                patch.object(server.subprocess, "run", side_effect=codex_logout), \
                contextlib.redirect_stdout(io.StringIO()):
            reply = server.logout_codex()
        self.assertEqual(len(stopped_first), 1)
        return reply, stopped_first[0]

    def test_a_sign_out_stops_the_host_and_keeps_the_choice(self) -> None:
        cases = (  # name, saved choice, exit code of the stop, whether the stop runs
            ("on", True, 0, True),
            ("on, the stop fails", True, 1, True),
            ("off", False, 0, False),
        )
        for name, choice, stop_code, stops in cases:
            with self.subTest(name):
                host = self.new_host(choice, stop_code)
                reply, stopped_first = self.sign_out(host)
                self.assertTrue(reply["ok"])
                self.assertEqual(stopped_first, stops)
                self.assertEqual(host.enabled(), choice)

    def test_a_sign_out_goes_on_when_the_stop_breaks(self) -> None:
        host = self.new_host(True)
        with patch.object(host, "stop_for_sign_out", side_effect=OSError("fixture")):
            reply, _ = self.sign_out(host)
        self.assertTrue(reply["ok"])
        self.assertTrue(host.enabled())

    def test_a_running_task_refuses_the_sign_out_before_the_stop(self) -> None:
        self.new_host(True)
        with patch.multiple(server, active_task_id=lambda: "task", auth_status_payload=lambda: {}):
            self.assertFalse(server.logout_codex()["ok"])
        self.assertEqual(self.codex.commands, [])


class ConfigTests(RemoteCase):
    """config.toml and the socket's folders, as the start leaves them."""

    def written(self, **options) -> tuple[str, dict]:
        """Run the start's file step with these options; return config.toml as text and as TOML."""
        with patch.object(server, "read_options", return_value={**server.DEFAULT_OPTIONS, **options}):
            server.ensure_runtime_files()
        text = server.CODEX_CONFIG_PATH.read_text(encoding="utf-8")
        return text, tomllib.loads(text)

    def test_the_folders_of_the_socket_exist_and_are_private(self) -> None:
        self.written()
        for folder in (server.CODEX_HOME / "app-server-control", self.base / "socket"):
            with self.subTest(folder=folder.name):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_the_writable_folders_are_the_pages_and_the_memory(self) -> None:
        _, config = self.written()
        roots = config["sandbox_workspace_write"]["writable_roots"]
        self.assertEqual(roots, [*server.TASK_WRITABLE_ROOTS, str(server.memory_home.home(server.CONFIG_ROOT))])
        self.assertLessEqual({"/homeassistant", "/share"}, set(roots))

    def test_a_folder_with_any_letters_leaves_the_file_readable(self) -> None:
        folder = '/share/a "quoted" h\u00f4use \U0001f3e0'
        with patch.object(server, "task_writable_roots", return_value=[folder]):
            _, config = self.written()
        self.assertEqual(config["sandbox_workspace_write"]["writable_roots"][0], folder)

    def test_remote_chats_get_the_built_in_instructions(self) -> None:
        _, config = self.written()
        self.assertEqual(config["developer_instructions"], server.builtin_instructions())

    def test_the_home_assistant_tools_follow_the_option(self) -> None:
        _, config = self.written(home_assistant_mcp=True)
        block = config["mcp_servers"].pop(hass_mcp.SERVER_NAME)
        tools = block.pop("tools")
        found = {**block, **{f"tools.{tool}.{key}": value for tool, values in tools.items() for key, value in values.items()}}
        self.assertEqual(found, hass_mcp.settings(sys.executable))
        self.assertEqual(config["mcp_servers"], {})
        _, config = self.written(home_assistant_mcp=False)
        self.assertNotIn("mcp_servers", config)

    def test_the_file_holds_no_credential(self) -> None:
        option, supervisor, worker = (secrets.token_hex(16) for _ in range(3))
        with patch.object(server, "ha_token", return_value=supervisor), \
                patch.object(server, "api_token", return_value=worker), \
                patch.dict(server.os.environ, {"SUPERVISOR_TOKEN": supervisor}):
            text, _ = self.written(**{HOUSE_ACCESS[0]: option, "home_assistant_mcp": True})
        for value in (option, supervisor, worker):
            self.assertNotIn(value, text)


class EnvironmentTests(RemoteCase):
    """The host gets what a chat gets, and no other app-server of the worker offers the house."""

    def test_the_host_gets_the_environment_of_a_chat(self) -> None:
        value = "x" * 40
        with patch.dict(server.os.environ, {"SUPERVISOR_TOKEN": value}):
            environment = server.remote_host_env()
            self.assertEqual(environment, server.codex_env())
        self.assertEqual([environment[name] for name in HOUSE_ACCESS], [value, "http://supervisor/core"])
        self.assertNotIn(server.NO_REMOTE_CONTROL_ENV, server.codex_env())

    def test_each_app_server_of_the_worker_keeps_remote_control_out(self) -> None:
        self.assertEqual(server.NO_REMOTE_CONTROL_ENV, "CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED")
        starts = {
            "the live process": lambda: server.spawn_live_process(["codex"], {"HOME": "/data"}),
            "one message": lambda: server.start_codex_process("task", ["codex"]),
        }
        for name, start in starts.items():
            with self.subTest(name), patch.object(server.subprocess, "Popen") as popen, \
                    patch.object(server, "codex_env", return_value={"HOME": "/data"}), \
                    patch.object(server, "write_task_log"), patch.dict(server.running_processes):
                start()
                self.assertEqual(popen.call_args.kwargs["env"], {"HOME": "/data", server.NO_REMOTE_CONTROL_ENV: "1"})


class RouteTests(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        self.admin = self.enterContext(patch.object(server, "ingress_admin", return_value=ADMIN))
        self.enterContext(patch.object(server.core_address, "snapshot", return_value={}))
        self.client = server.app.test_client()
        self.page = {"headers": {"X-Ingress-Path": "/api/hassio_ingress/test"},
                     "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}
        self.by_token = {"headers": {"Authorization": "Bearer fixture"}}

    def test_version_gate_with_a_saved_choice(self) -> None:
        for version, available in (("0.6.0", False), ("", False), ("unknown", False), ("0.6.0-beta.1", True)):
            with self.subTest(version=version), patch.dict(server.os.environ, {"ADDON_VERSION": version}):
                host = self.new_host(True)
                saved = host.state_path.read_bytes()
                before = host.state_path.stat()
                with patch.object(host, "watch"):
                    server.resume_remote_control()
                if available:
                    self.wait_until_ready(host)
                self.assertEqual(" ".join(remote_host.START) in self.codex.commands, available)
                self.codex.commands.clear()
                with patch.object(server.full_access, "set_enabled"), \
                        patch.object(server.full_access, "write_requirements"):
                    changed = self.client.post("/full-access", **self.page, json={
                        "enabled": True, "confirm": server.full_access.WARNING_ID,
                    })
                self.assertEqual(changed.status_code, 200)
                if available:
                    self.wait_until_ready(host)
                self.assertEqual(" ".join(remote_host.STOP) in self.codex.commands, available)
                self.assertEqual(" ".join(remote_host.START) in self.codex.commands, available)
                state = self.client.get("/remote-control", **self.page).get_json()["remote_control"]
                self.assertIs(state["available"], available)
                self.assertIs(server.remote_control_summary()["enabled"], available)

                start = self.client.post("/remote-control/start", json={}, **self.page)
                self.assertEqual(start.status_code, 200 if available else 409)
                if available:
                    self.wait_until_ready(host)
                value = secrets.token_hex(4)
                answer = json.dumps({"manualPairingCode": value, "expiresAt": time.time() + 600})
                run = host.run
                host.run = lambda args, **options: (0, answer) if tuple(args) == remote_host.PAIR else run(args, **options)
                pair = self.client.post("/remote-control/pair", json={}, **self.page)
                self.assertEqual(pair.status_code, 200 if available else 409)
                if available:
                    self.assertEqual(pair.get_json()["remote_control"]["pairing_code"], value)
                else:
                    self.assertFalse(host.check())
                    self.assertIn("error", host.start())
                    self.assertFalse(host.pair()[0])
                    with patch.object(server, "save_remote_control_name") as save:
                        rename = self.client.post("/remote-control/name", json={"name": "Kite house"}, **self.page)
                    self.assertEqual(rename.status_code, 409)
                    save.assert_not_called()
                    self.assertEqual(self.codex.commands, [])
                    self.assertEqual(host.state_path.stat().st_ino, before.st_ino)
                    self.assertEqual(host.state_path.stat().st_mtime_ns, before.st_mtime_ns)
                self.assertEqual(json.loads(host.state_path.read_bytes()), json.loads(saved))
                stop = self.client.post("/remote-control/stop", json={}, **self.page)
                self.assertEqual(stop.status_code, 200)
                self.assertFalse(json.loads(host.state_path.read_bytes())["enabled"])

    def test_only_an_administrator_on_the_page_can_change_it(self) -> None:
        cases = (  # name, the request, what the check of the person answers, can_change
            ("administrator", self.page, ADMIN, True),
            ("another person", self.page, OTHER_PERSON, False),
            ("token", self.by_token, ADMIN, False),
        )
        for name, request, answer, expected in cases:
            with self.subTest(name):
                self.new_host(False)
                self.admin.return_value = answer
                reply = self.client.get("/remote-control", **request)
                self.assertEqual(reply.status_code, 200)
                self.assertNotIn("paused", reply.get_json())
                state = reply.get_json()["remote_control"]
                self.assertIs(state["can_change"], expected)
                self.assertEqual("pairing_code" in state, expected)
                refused = self.client.post("/remote-control/stop", json={}, **request).status_code
                self.assertEqual(refused, 200 if expected else 403)

    def test_a_step_that_fails_answers_409_with_its_line(self) -> None:
        host = self.new_host(True, stop_code=1)
        reply = self.client.post("/remote-control/stop", json={}, **self.page)
        self.assertEqual((reply.status_code, reply.get_json()["error"]), (409, remote_host.STOP_FAILED))
        for action in ("start", "stop"):
            with self.subTest(action=action), patch.object(host, action, return_value={"error": "It did not work."}):
                reply = self.client.post(f"/remote-control/{action}", json={}, **self.page)
                self.assertEqual((reply.status_code, reply.get_json()["ok"]), (409, False))
                self.assertEqual(reply.get_json()["error"], "It did not work.")

    def test_the_read_only_option_keeps_the_host_away_and_stop_still_works(self) -> None:
        """The host's own settings let a chat write, and a command allowed on the phone leaves the sandbox."""
        def post(action):
            return lambda: self.client.post(f"/remote-control/{action}", json={}, **self.page)

        cases = (  # name, saved choice, the step, its status code or None, the choice after it
            ("start", False, post("start"), 409, False),
            ("pair", True, post("pair"), 409, True),
            ("the app starts", True, server.resume_remote_control, None, True),
            ("Full access changed", True, server.restart_remote_control, None, True),
        )
        options = {**server.DEFAULT_OPTIONS, "codex_sandbox": "read-only"}
        with patch.object(server, "read_options", return_value=options):
            for name, choice, step, status, choice_after in cases:
                with self.subTest(name):
                    host = self.new_host(choice)
                    with patch.object(host, "watch"):
                        reply = step()
                    if status is not None:
                        self.assertEqual((reply.status_code, reply.get_json()["ok"]), (status, False))
                        self.assertIn("read-only", reply.get_json()["error"])
                    self.assertEqual((host.snapshot()["state"], self.codex.commands), ("off", []))
                    self.assertEqual(host.enabled(), choice_after)
            with self.subTest("stop"):
                host = self.new_host(True)
                host.zone = lambda: None
                host.run = lambda arguments, **_options: (1, "")  # As after the app's restart: no host.
                host.check()
                host.run = self.codex
                state = self.client.get("/remote-control", **self.page).get_json()["remote_control"]
                self.assertIn("read-only", state["policy_warning"])
                self.assertNotIn("off and on", state["message"])
                self.assertEqual(post("stop")().status_code, 200)
                self.assertEqual(self.codex.commands, [" ".join(remote_host.STOP)])
                self.assertFalse(host.enabled())

    def test_each_good_save_of_the_name_gives_a_notice(self) -> None:
        self.new_host(False)
        for applied, words in ((True, "another name"), (False, "after the app restarts")):
            with self.subTest(applied=applied), patch.object(server, "save_remote_control_name", return_value=applied):
                reply = self.client.post("/remote-control/name", json={"name": "Lake house"}, **self.page)
                self.assertEqual(reply.status_code, 200)
                self.assertIn("The name is saved.", reply.get_json()["notice"])
                self.assertIn(words, reply.get_json()["notice"])

    def test_the_summary_says_why_the_app_cannot_reach_the_house(self) -> None:
        host = self.new_host(True)
        host.signed_in = lambda: False
        self.assertTrue(host.check())
        self.assertEqual(server.remote_control_summary(),
                         {"enabled": True, "state": "error", "down_reason": "signed_out"})


if __name__ == "__main__":
    unittest.main()
