"""The control socket is masked from commands and pairing belongs to administrators."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
from pathlib import Path
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))  # This folder holds test_server, the worker's copy.
from test_server import server

WORKER = Path(__file__).resolve().parents[1]
FIXTURE_CODE = "TEST-0000"
CONTROL_NAME = "remote_control_control"


class PrivateControlTests(unittest.TestCase):
    def test_wrapper_masks_control_parent_after_every_caller_bind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hidden = root / CONTROL_NAME
            hidden.mkdir()
            record = root / "argv.json"
            real = root / "real"
            real.write_text(f"#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\nPath({str(record)!r}).write_text(json.dumps(sys.argv[1:]))\n")
            real.chmod(0o755)
            wrapper = root / "wrapper"
            source = (WORKER / "codex-bwrap").read_text()
            source = source.replace("REAL_BWRAP=/opt/codex-sandbox/bwrap.real", f"REAL_BWRAP={real}")
            self.assertIn(" /data/codex-home/app-server-control ", source)
            source = source.replace("/data/codex-home/app-server-control", str(hidden))
            wrapper.write_text(source)
            wrapper.chmod(0o755)
            subprocess.run([str(wrapper), "--ro-bind", "/", "/", "--bind", str(hidden), str(hidden),
                            "--", "/bin/true"], check=True, timeout=5)
            argv = json.loads(record.read_text())
            stop = argv.index("--")
            self.assertEqual(argv[stop - 2:stop], ["--tmpfs", str(hidden)])
            self.assertGreater(stop - 2, argv.index("--bind"))

    def test_real_sandbox_cannot_connect_to_control_socket(self):
        real = shutil.which("bwrap")
        if real is None:
            self.skipTest("Bubblewrap is unavailable; runtime/lab connect proof remains required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hidden = root / CONTROL_NAME
            hidden.mkdir(mode=0o700)
            path = hidden / "control.sock"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(listener.close)
            try:
                listener.bind(str(path))
            except PermissionError:
                self.skipTest("local Unix socket binding is blocked by the outer sandbox; run this test outside it")
            listener.listen(4)
            program = ("import socket,sys; s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); "
                       "s.connect(sys.argv[1]); s.close(); sys.exit(9)")
            args = ["--unshare-user", "--ro-bind", "/", "/", "--", sys.executable, "-c", program, str(path)]
            control = subprocess.run([real, *args], capture_output=True, timeout=10)
            if control.returncode != 9:
                self.skipTest("unmasked Bubblewrap connect is unavailable on this runtime; lab proof remains required")
            wrapper = root / "wrapper"
            source = (WORKER / "codex-bwrap").read_text()
            source = source.replace("REAL_BWRAP=/opt/codex-sandbox/bwrap.real", f"REAL_BWRAP={real}")
            # The folder that holds the host's socket itself; the other one holds only a link to it.
            source = source.replace("/tmp/codex-daemon-0", str(hidden))
            wrapper.write_text(source)
            wrapper.chmod(0o755)
            result =subprocess.run([str(wrapper), *args], capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 9, "sandbox connected to the worker control socket")
            self.assertIn(b"No such file or directory", result.stderr)


class AdministratorPairingTests(unittest.TestCase):
    def setUp(self):
        self.server = server
        self.client = self.server.app.test_client()
        self.state = {"state": "ready", "pairing_code": FIXTURE_CODE, "pairing_qr": "data:image/svg+xml;base64,fixture"}
        self.patches = [
            patch.object(self.server, "api_token", return_value="fixture"),
            patch.object(self.server.remote_control_supervisor, "snapshot", return_value=self.state),
            patch.object(self.server, "lookup_ha_users", return_value=[
                {"id": "admin-fixture", "is_active": True, "system_generated": False, "group_ids": ["system-admin"]},
                {"id": "member-fixture", "is_active": True, "system_generated": False, "group_ids": []},
            ]),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        with self.server.admin_cache_lock:
            self.server.admin_cache.clear()

    def ingress(self, user=""):
        headers = {"X-Ingress-Path": "/api/hassio_ingress/fixture"}
        if user:
            headers["X-Remote-User-Id"] = user
        return {"headers": headers, "environ_overrides": {"REMOTE_ADDR": self.server.INGRESS_PROXY_IP}}

    def test_each_mutator_refuses_missing_nonadmin_or_unverified_identity(self):
        for user in ("", "member-fixture", "unknown-fixture"):
            for action in ("pair", "start", "stop"):
                with self.subTest(user=user, action=action), patch.object(self.server.remote_control_supervisor, action) as call:
                    call.return_value = (True, self.state) if action == "pair" else self.state
                    response = self.client.post("/remote-control/" + action, json={}, **self.ingress(user))
                    self.assertEqual(response.status_code, 403)
                    call.assert_not_called()

    def test_administrator_can_use_each_mutator(self):
        for action in ("pair", "start", "stop"):
            with self.subTest(action=action), patch.object(self.server.remote_control_supervisor, action) as call:
                call.return_value = (True, self.state) if action == "pair" else self.state
                response = self.client.post("/remote-control/" + action, json={}, **self.ingress("admin-fixture"))
                self.assertEqual(response.status_code, 200)
                call.assert_called_once()

    def test_only_confirmed_ingress_administrator_reads_code_and_qr(self):
        for user in ("", "member-fixture", "unknown-fixture"):
            with self.subTest(user=user):
                state = self.client.get("/remote-control", **self.ingress(user)).get_json()["remote_control"]
                self.assertNotIn("pairing_code", state)
                self.assertNotIn("pairing_qr", state)
        state = self.client.get("/remote-control", **self.ingress("admin-fixture")).get_json()["remote_control"]
        self.assertEqual(state["pairing_code"], FIXTURE_CODE)
        self.assertTrue(state["pairing_qr"])

    def test_lookup_failure_never_reveals_code_or_changes_state(self):
        with patch.object(self.server, "lookup_ha_users", side_effect=RuntimeError("fixture unavailable")), patch.object(self.server.remote_control_supervisor, "pair") as pair:
            state = self.client.get("/remote-control", **self.ingress("admin-fixture")).get_json()["remote_control"]
            self.assertNotIn("pairing_code", state)
            self.assertEqual(self.client.post("/remote-control/pair", json={}, **self.ingress("admin-fixture")).status_code, 403)
            pair.assert_not_called()

    def test_token_read_never_calls_admin_lookup_or_shows_code(self):
        with patch.object(self.server, "lookup_ha_users") as lookup:
            response = self.client.get("/remote-control", headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("pairing_code", response.get_json()["remote_control"])
        lookup.assert_not_called()


class RouteTests(unittest.TestCase):
    """Only the app page changes remote control; the integration's token can read it.

    These four route tests stood in tests/test_remote_control.py, the old engine's test file, which this version
    removed; the routes are the worker's own, so they moved here.
    """

    def setUp(self) -> None:
        self.client = server.app.test_client()
        self.ingress = {"headers": {"X-Ingress-Path": "/api/hassio_ingress/test"},
                        "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}
        patcher = patch.object(server, "api_token", return_value="tok")
        patcher.start()
        self.addCleanup(patcher.stop)
        admin = patch.object(server, "ingress_admin", return_value=({"user_id": "fixture-admin"}, ""))
        admin.start()
        self.addCleanup(admin.stop)

    def test_token_reads_state(self) -> None:
        with patch.object(server.remote_control_supervisor, "snapshot", return_value={"state": "off"}), patch.object(server, "core_address", server.CoreAddress()):
            response = self.client.get("/remote-control", headers={"Authorization": "Bearer tok"})
        self.assertEqual(response.status_code, 200)
        state = response.get_json()['remote_control']
        self.assertEqual(state['state'], 'off')
        self.assertIsNone(state['core_address']['url'])
        self.assertEqual(state['core_address']['source'], 'unavailable')
        # The sentence the page shows stays true; it does not need the old engine's words.
        self.assertIn('no Core API token is needed', state['read_tools'])
        self.assertNotIn('capability', json.dumps(state))

    def test_token_cannot_turn_it_on(self) -> None:
        with patch.object(server.remote_control_supervisor, "start") as start:
            response = self.client.post("/remote-control/start", headers={"Authorization": "Bearer tok"}, json={})
        self.assertEqual(response.status_code, 403)
        start.assert_not_called()

    def test_page_start_returns_the_state(self) -> None:
        with patch.object(server.remote_control_supervisor, "start", return_value={"state": "starting"}):
            response = self.client.post("/remote-control/start", json={}, **self.ingress)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["remote_control"]["state"], "starting")

    def test_page_stop_and_unknown_action(self) -> None:
        with patch.object(server.remote_control_supervisor, "stop", return_value={"state": "off"}):
            self.assertEqual(self.client.post("/remote-control/stop", json={}, **self.ingress).status_code, 200)
        self.assertEqual(self.client.post("/remote-control/reboot", json={}, **self.ingress).status_code, 404)
        # The config watch and its review action are gone (0.3.6).
        self.assertEqual(self.client.post("/remote-control/review", json={}, **self.ingress).status_code, 404)


class OldControlFolderTests(unittest.TestCase):
    """The first start of this version removes the empty control folder the old engine made under /data."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def retire(self):
        """Run the start's cleanup on the temporary DATA_ROOT; return (folder, the lines the start printed)."""
        folder = self.root / server.OLD_CONTROL_FOLDER_NAME
        printed = io.StringIO()
        with patch.object(server, "DATA_ROOT", self.root), redirect_stdout(printed):
            server.retire_old_control_folder()
        return folder, printed.getvalue()

    def test_an_empty_folder_goes(self):
        (self.root / server.OLD_CONTROL_FOLDER_NAME).mkdir()
        folder, printed = self.retire()
        self.assertFalse(folder.exists())
        self.assertEqual(printed, "")

    def test_a_folder_with_files_stays_and_one_line_says_so(self):
        (self.root / server.OLD_CONTROL_FOLDER_NAME).mkdir()
        (self.root / server.OLD_CONTROL_FOLDER_NAME / "invented").write_text("invented", encoding="utf-8")
        folder, printed = self.retire()
        self.assertTrue(folder.is_dir())
        self.assertEqual(len(printed.splitlines()), 1)

    def test_a_link_stays_and_one_line_says_so(self):
        self.root.joinpath("elsewhere").mkdir()
        (self.root / server.OLD_CONTROL_FOLDER_NAME).symlink_to(self.root / "elsewhere", target_is_directory=True)
        folder, printed = self.retire()
        self.assertTrue(folder.is_symlink())
        self.assertEqual(len(printed.splitlines()), 1)

    def test_a_missing_folder_is_not_mentioned(self):
        folder, printed = self.retire()
        self.assertFalse(folder.exists())
        self.assertEqual(printed, "")

    def test_the_start_runs_the_cleanup(self):
        """The call stands in main(), next to the removal of the old engine's two sockets."""
        source = (WORKER / "server.py").read_text(encoding="utf-8")
        main = source[source.index("\ndef main() -> None:"):]
        self.assertIn("retire_old_control_folder()", main)


class ImageCopyTests(unittest.TestCase):
    """The image copies no part of the old engine; its two module names stay off the Dockerfile."""

    def test_the_dockerfile_copies_no_old_engine_module(self):
        dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
        for name in ("remote_control.py", "relay_diagnostics.py"):
            with self.subTest(name=name):
                self.assertNotIn(name, dockerfile)


if __name__ == "__main__":
    unittest.main()
