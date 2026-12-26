"""Verification boundaries, result ownership, and credential protection."""
import json
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server
from chat_stores import fresh_verification
import tool_threads
import verification
import verification_mcp


THREAD = "11111111-2222-4333-8444-555555555555"


class VerificationTests(unittest.TestCase):
    """Checks and credential handling for one running chat turn."""

    def setUp(self):
        """Create a temporary worker with one running chat turn and begin verification for it."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "config"
        self.config.mkdir()
        self.options = {**server.DEFAULT_OPTIONS, "task_root": str(self.root / "tasks")}
        patcher = patch.dict(server.tasks, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key, value in {"CONFIG_ROOT": self.config, "DATA_ROOT": self.root,
                           "TASK_STATE_FILE": self.root / "index.json"}.items():
            patcher = patch.object(server, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(server, "read_options", return_value=self.options)
        patcher.start()
        self.addCleanup(patcher.stop)
        server.get_task_dir("chat").mkdir(parents=True)
        turn = server.new_turn("Check my dashboard")
        server.tasks["chat"] = {"task_id": "chat", "status": "running",
                                "current_turn_id": turn["turn_id"], "turns": [turn]}
        self.engine = fresh_verification(server, self.config)
        tool_threads.CHATS.bind("chat", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "chat")
        self.capability = self.engine.begin("chat")

    def test_diagnostic_read_limits(self):
        with patch.object(self.engine, "ha_token", return_value="test-token"), \
                patch("ha_client.read_limited", return_value=(200, b"{}")) as read:
            self.engine.core("GET", "config")
        read.assert_called_once_with("test-token", "GET", "config", max_bytes=256 * 1024, timeout=20)

    def test_an_ended_exchange_is_refused_and_unsupported_operations_are_not_run(self):
        """Reject an unbound thread and an ended exchange, and refuse operations outside the supported set."""
        with self.assertRaises(ValueError):
            self.engine.dispatch({"thread_id": "99999999-2222-4333-8444-555555555555", "operation": "entity"})
        with self.assertRaises(ValueError):
            self.engine.dispatch({"capability": self.capability, "operation": "entity"})
        result = self.engine.dispatch({"thread_id": THREAD, "operation": "call_service"})
        self.assertEqual(result["status"], "unavailable")
        self.engine.end("chat")
        with self.assertRaises(ValueError):
            self.engine.dispatch({"thread_id": THREAD, "operation": "entity"})
        tool_threads.CHATS.release("chat")
        self.engine.begin("chat")
        with self.assertRaises(ValueError):
            self.engine.dispatch({"thread_id": THREAD, "operation": "entity"})

    def test_fresh_state_assertion_persists_in_this_turn(self):
        """Read the entity state again for each check and record it in the turn, with only the requested attributes."""
        with patch.object(self.engine, "core", side_effect=[
            {"state": "off", "attributes": {"brightness": 0, "token": "private"}},
            {"state": "on", "attributes": {"brightness": 100}},
        ]) as core:
            for expected in ("failed", "passed"):
                result = self.engine.run("chat", {"operation": "entity", "entity_id": "light.kitchen",
                                                  "expected_state": "on", "attributes": ["brightness"]})
                self.assertEqual(result["status"], expected)
                self.assertNotIn("token", result["attributes"])
            self.assertEqual(core.call_count, 2)
        self.assertEqual(len(server.tasks["chat"]["turns"][0]["verification"]), 2)
        self.assertNotIn(self.capability, json.dumps(server.task_payload(server.tasks["chat"])))
        self.engine.begin("chat")
        self.assertEqual(server.tasks["chat"]["verification"], [])

    def test_find_runs_as_a_check_and_is_recorded_in_this_turn(self):
        """Look an entity up by name through the same capability, limits and record as every other check."""
        states = [{"entity_id": "light.kitchen_ceiling", "state": "on", "attributes": {"friendly_name": "Kitchen Ceiling"}}]
        with patch("verification.fetch_states", return_value=states), patch.object(self.engine, "ha_token", return_value="synthetic"):
            result = self.engine.dispatch({"thread_id": THREAD, "operation": "find", "name": "kitchen ceiling"})
        self.assertEqual(result["matches"], [{"entity_id": "light.kitchen_ceiling", "name": "Kitchen Ceiling", "state": "on"}])
        recorded = server.tasks["chat"]["turns"][0]["verification"]
        self.assertEqual([(check["operation"], check["status"]) for check in recorded], [("find", "observed")])

    def test_expired_check_cannot_record_results_in_a_finished_or_replaced_turn(self):
        """Discard the result of a check whose turn ended, completed, or was replaced while it ran."""
        for outcome in ("ended", "completed", "replaced"):
            with self.subTest(outcome=outcome):
                server.tasks["chat"]["status"] = "running"
                self.engine.begin("chat")
                def read(*_args, **_kwargs):
                    """End, complete, or replace the turn while the entity state is being read."""
                    if outcome == "ended":
                        self.engine.end("chat")
                    elif outcome == "completed":
                        server.tasks["chat"]["status"] = "completed"
                    else:
                        self.engine.begin("chat")
                    return {"state": "on", "attributes": {}}
                with patch.object(self.engine, "core", side_effect=read):
                    result = self.engine.run("chat", {"operation": "entity", "entity_id": "light.kitchen"})
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(server.tasks["chat"]["verification"], [])

    def test_malformed_thread_ids_and_other_app_logs_fail_closed(self):
        """Reject malformed thread ids and refuse another app's logs without calling Home Assistant."""
        for value in ("שלום", "", None, [], 1, THREAD.replace("1", "A"), "abcdefab-2222-4333-8444-555555555555".upper()):
            with self.subTest(thread=value), self.assertRaises(ValueError):
                self.engine.dispatch({"thread_id": value, "operation": "entity"})
        with self.assertRaises(ValueError):
            self.engine.dispatch({"operation": "entity"})
        with patch.object(self.engine, "core") as core:
            result = self.engine.run("chat", {"operation": "logs", "target": "core_mosquitto"})
        self.assertEqual(result["status"], "unavailable")
        core.assert_not_called()

    def test_dashboard_readback_compares_configuration_not_save_ack(self):
        """Fail the readback when the dashboard Home Assistant returns differs from the expected configuration."""
        with patch.object(self.engine, "ws_read", return_value={"views": []}):
            result = self.engine.run("chat", {"operation": "dashboard_readback", "path": "/lovelace/0",
                                              "expected_config": {"views": [{"title": "Missing"}]}})
        self.assertEqual(result["status"], "failed")

    def test_websocket_read_authenticates_and_closes_the_actual_client_interface(self):
        """Authenticate the WebSocket read with the Home Assistant token and close a client that only offers close()."""
        # websocket-client has close(), but no context manager methods.
        ws = Mock(spec=["recv", "send", "close"])
        ws.recv.side_effect = [
            '{"type":"auth_required"}', '{"type":"auth_ok"}',
            '{"id":1,"type":"result","success":true,"result":{"views":[]}}',
        ]
        with patch("ha_client.websocket.create_connection", return_value=ws), patch.object(self.engine, "ha_token", return_value="supervisor-secret"):
            self.assertEqual(self.engine.ws_read({"type": "lovelace/config"}), {"views": []})
        self.assertEqual(json.loads(ws.send.call_args_list[0].args[0]), {"type": "auth", "access_token": "supervisor-secret"})
        ws.close.assert_called_once()

    def readback_error(self, *replies):
        """Run ws_read against a stand-in connection that answers with replies; return the ValueError text."""
        ws = Mock(spec=["recv", "send", "close", "settimeout"])
        ws.recv.side_effect = [reply if isinstance(reply, str) else json.dumps(reply) for reply in replies]
        with patch("ha_client.websocket.create_connection", return_value=ws), \
                patch.object(self.engine, "ha_token", return_value="supervisor-secret"), \
                self.assertRaises(ValueError) as caught:
            self.engine.ws_read({"type": "lovelace/config"})
        return str(caught.exception)

    def test_websocket_read_keeps_home_assistant_error_text_out(self):
        """A failed reply gives the fixed message: Home Assistant's own error text never reaches the agent."""
        failure = {"id": 1, "type": "result", "success": False,
                   "error": {"code": "config_not_found", "message": "synthetic-ha-detail"}}
        message = self.readback_error({"type": "auth_required"}, {"type": "auth_ok"}, failure)
        self.assertEqual(message, "Home Assistant could not read this dashboard")
        self.assertNotIn("synthetic-ha-detail", message)

    def test_websocket_read_refuses_a_frame_over_one_mebibyte(self):
        """A dashboard reply larger than 1 MiB ends the read with the limit message; one just under it is read."""
        login = ({"type": "auth_required"}, {"type": "auth_ok"})
        reply = '{"id":1,"type":"result","success":true,"result":{"pad":"%s"}}'
        envelope = len(reply % "")
        over = reply % ("x" * (1024 * 1024 - envelope + 1))
        self.assertEqual(self.readback_error(*login, over), "Dashboard response exceeds the verification limit")
        ws = Mock(spec=["recv", "send", "close", "settimeout"])
        ws.recv.side_effect = [*map(json.dumps, login), reply % ("x" * (1024 * 1024 - envelope))]
        with patch("ha_client.websocket.create_connection", return_value=ws), \
                patch.object(self.engine, "ha_token", return_value="supervisor-secret"):
            self.assertEqual(len(self.engine.ws_read({"type": "lovelace/config"})["pad"]), 1024 * 1024 - envelope)

    def test_websocket_read_refuses_a_login_without_auth_required(self):
        """A direct auth_ok is an authentication failure, and no dashboard command is sent."""
        self.assertEqual(self.readback_error({"type": "auth_ok"}), "Home Assistant WebSocket authentication failed")

    def test_no_operation_renders_or_screenshots_a_dashboard(self):
        """The dashboard capture is gone: the tool does not offer it and the worker refuses it without a Core call."""
        self.assertNotIn("dashboard", verification_mcp.TOOL["inputSchema"]["properties"]["operation"]["enum"])
        self.assertNotIn("screenshot", verification_mcp.TOOL["description"])
        with patch.object(self.engine, "core") as core, patch("ha_client.requests.request") as request:
            result = self.engine.run("chat", {"operation": "dashboard", "path": "/lovelace/0"})
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("dashboard,", result["message"])
        core.assert_not_called()
        request.assert_not_called()
        self.assertFalse(hasattr(self.engine, "browser"))
        self.assertFalse(hasattr(self.engine, "request_retry"))
        # The AppArmor profile lets the app run no browser either.
        profile = (Path(__file__).resolve().parents[1] / "apparmor.txt").read_text(encoding="utf-8").lower()
        for name in ("chromium", "chrome", "playwright"):
            self.assertNotIn(name, profile)

    def test_readback_with_save_pending_saves_the_turn_edit_first(self):
        """save_pending on a readback saves the pending edit, then reads the dashboard back; without it, nothing is saved."""
        calls = []
        with patch.object(self.engine, "save_pending_dashboard", side_effect=lambda *a: calls.append(("save", a))), \
             patch.object(self.engine, "ws_read", side_effect=lambda m: calls.append(("read", m)) or {"views": [{}]}):
            result = self.engine.run("chat", {"operation": "dashboard_readback", "path": "/lovelace/0",
                                              "save_pending": True})
            self.assertEqual(result["status"], "observed")
            self.assertEqual([name for name, _ in calls], ["save", "read"])
            self.assertEqual(calls[0][1], ("chat", "/lovelace/0"))
            calls.clear()
            self.engine.run("chat", {"operation": "dashboard_readback", "path": "/lovelace/0"})
            self.assertEqual([name for name, _ in calls], ["read"])

    def test_readback_with_a_bad_path_saves_nothing(self):
        """A path that is not a local dashboard path is refused before the pending edit is saved."""
        for path in ("/lovelace/0?edit=1", "https://example.test/lovelace", 7, None, ["/lovelace/0"]):
            with self.subTest(path=path), patch.object(self.engine, "save_pending_dashboard") as save, \
                 patch.object(self.engine, "ws_read") as read:
                result = self.engine.run("chat", {"operation": "dashboard_readback", "path": path,
                                                  "save_pending": True})
                self.assertEqual(result["status"], "unavailable")
                self.assertIn("Use a local dashboard path", result["message"])
                save.assert_not_called()
                read.assert_not_called()

    def test_snapshot_excludes_credentials(self):
        """Secret files (secrets.yaml and all of .storage) stay out of the archive."""
        for name in ("secrets.yaml", ".storage/auth", ".storage/auth_provider.homeassistant", ".storage/core.config_entries", ".storage/lovelace",
                     "automations.yaml"):
            path = self.config / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('{"private": "value"}')
        server.get_run_dir("chat").mkdir(parents=True)
        snapshot = server.create_snapshot("chat")
        with tarfile.open(snapshot["path"]) as archive:
            self.assertEqual(archive.getnames(), ["automations.yaml"])
        self.assertEqual(snapshot["file_count"], 1)

    def test_supervisor_token_is_not_in_subprocess_environment(self):
        """Keep the Supervisor tokens out of the environment Codex runs in."""
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN": "private", "HASSIO_TOKEN": "private"}):
            environment = server.codex_env()
        self.assertNotIn("SUPERVISOR_TOKEN", environment)
        self.assertNotIn("HASSIO_TOKEN", environment)

    def test_token_option_comes_with_the_address_it_works_at(self):
        """With the HA_TOKEN option Codex also gets HA_URL: Core's own address, or the ha_url option when it names another."""
        with patch.object(server, "core_address", server.CoreAddress()), patch.dict(os.environ, {"HA_URL": "http://stale.example.test", "HA_TOKEN": "inherited"}):
            # Before discovery, neither stale inherited variable reaches Codex.
            environment = server.codex_env()
            self.assertNotIn("HA_TOKEN", environment)
            self.assertNotIn("HA_URL", environment)
            server.core_address.refresh({}, 'synthetic', fetch=lambda _: {'result': 'ok', 'data': {'port': 8123, 'ssl': False}})
            # Without the HA_TOKEN option there is no HA_URL either: an unauthenticated call gets the app banned.
            self.assertNotIn('HA_URL', server.codex_env())
            with patch.dict(self.options, {"HA_TOKEN": "token"}):
                self.assertIn('HA_URL', server.codex_env())
            addresses = {
                None: "http://homeassistant:8123",
                "  ": "http://homeassistant:8123",
                # The option's earlier default, which rejects a Home Assistant token.
                "http://supervisor/core": "http://homeassistant:8123",
                "http://supervisor/core/api/": "http://homeassistant:8123",
                "http://homeassistant:8123/": "http://homeassistant:8123",
                "https://ha.example.test:8443/": "https://ha.example.test:8443",
            }
            for value, expected in addresses.items():
                with self.subTest(ha_url=value), patch.dict(self.options, {"HA_TOKEN": " token ", "ha_url": value}):
                    environment = server.codex_env()
                    self.assertEqual((environment["HA_TOKEN"], environment["HA_URL"]), ("token", expected))

    def test_save_pending_saves_only_the_named_dashboard_and_only_when_it_differs(self):
        """A save needs no file list from before the turn: it compares the dashboard's own file with Home Assistant."""
        old, new = {"views": []}, {"views": [{"title": "Edited"}]}
        default, kitchen, moved = ".storage/lovelace", ".storage/lovelace.kitchen", ".storage/lovelace.lovelace"
        both = {default: new, kitchen: new}
        no_views = {"title": "No views"}
        # name, path, files, URL paths in the registry, what Home Assistant has, mode, files saved
        # A case that saves is "passed", "equal" is "observed", and every other case is "unavailable" with the reason.
        cases = [
            ("differs", "/lovelace/0", {default: new}, [], {None: old}, "write", [default]),
            ("equal", "/lovelace/0", {default: new}, [], {None: new}, "write", []),
            ("left behind", "/lovelace/0", {".storage/lovelace.old": new}, [], {None: old}, "write", []),
            ("named", "/kitchen/0", both, ["kitchen"], {None: old, "kitchen": old}, "write", [kitchen]),
            ("no configuration yet", "/lovelace/0", {default: new}, [], {}, "write", [default]),
            ("default has its own entry", "/lovelace/0", {default: old, moved: new}, ["lovelace"], {None: old}, "write", [moved]),
            ("does not parse", "/lovelace/0", {default: None}, [], {None: old}, "write", []),
            ("no views list", "/lovelace/0", {default: no_views}, [], {None: old}, "write", []),
            ("kept in YAML", "/lovelace/0", {}, [], {None: old}, "write", []),
            ("link", "/lovelace/0", {default: "link"}, [], {None: old}, "write", []),
            ("read-only", "/lovelace/0", {default: new}, [], {None: old}, "read-only", []),
            ("read-only after the check", "/lovelace/0", {default: new}, [], {None: old}, "turns read-only", []),
        ]
        storage = self.config / ".storage"
        for name, path, files, registry, loaded, mode, expected in cases:
            with self.subTest(name):
                shutil.rmtree(storage, ignore_errors=True)
                storage.mkdir()
                for file, config in files.items():
                    if config == "link":
                        target = self.root / "elsewhere.json"
                        target.write_text(json.dumps({"data": {"config": new}}))
                        (self.config / file).symlink_to(target)
                    else:
                        (self.config / file).write_text(json.dumps({"data": {"config": config}}) if config else "{")
                (storage / "lovelace_dashboards").write_text(json.dumps(
                    {"data": {"items": [{"id": item, "url_path": item} for item in registry]}}))
                self.options["codex_sandbox"] = "read-only" if mode == "read-only" else "workspace-write"
                saved = []

                def ws_read(message):
                    """Answer with what Home Assistant has loaded, as the real read does."""
                    if mode == "turns read-only":
                        self.options["codex_sandbox"] = "read-only"
                    if message.get("url_path") not in loaded:
                        raise ValueError("Home Assistant could not read this dashboard")
                    return loaded[message.get("url_path")]

                def save(ref):
                    """Load the saved file into Home Assistant; it answers for "lovelace" as the default dashboard."""
                    saved.append(ref["storage_file"])
                    url_path = ref["url_path"] if ref["url_path"] not in ("", "lovelace") else None
                    loaded[url_path] = json.loads((self.config / ref["storage_file"]).read_text())["data"]["config"]
                    return True, "saved"

                with patch.object(self.engine, "ws_read", side_effect=ws_read), \
                        patch.object(self.engine.dashboards, "save", side_effect=save):
                    result = self.engine.run("chat", {"operation": "dashboard_readback", "path": path,
                                                      "save_pending": True})
                self.assertEqual(saved, expected)
                status = "passed" if expected else "observed" if name == "equal" else "unavailable"
                self.assertEqual(result["status"], status, result)
                if status == "passed":
                    self.assertIn("saved", result["message"])
                elif status == "unavailable":
                    self.assertIn("nothing was saved" if mode == "write" else "read-only", result["message"])

    def test_configuration_check_says_why(self):
        """The recorded check has the errors as its message, or else the warnings; a clean check needs none."""
        cases = [
            ("invalid", "Bad trigger", "Old option", "failed", "Bad trigger"),
            ("invalid", "", "Old option", "failed", "Old option"),
            ("unavailable", "No answer", "", "unavailable", "No answer"),
            ("valid", "", "Old option", "passed", "Old option"),
            ("valid", "", "", "passed", None),
        ]
        for outcome, errors, warnings, status, message in cases:
            with self.subTest(outcome=outcome, errors=errors, warnings=warnings), \
                    patch.object(self.engine, "check_config",
                                 return_value={"result": outcome, "errors": errors, "warnings": warnings}):
                self.engine.run("chat", {"operation": "config_check"})
                recorded = server.tasks["chat"]["turns"][0]["verification"][-1]
                self.assertEqual((recorded["status"], recorded.get("message")), (status, message))

    def test_expired_screenshot_is_deleted_but_other_images_remain(self):
        """The clean-up deletes an expired screenshot and keeps the user's image; a new exchange deletes neither."""
        root = server.get_task_dir("chat")
        (root / "expired.png").write_bytes(b"expired")
        (root / "user.png").write_bytes(b"user")
        for step, screenshot_stays in ((lambda: self.engine.begin("chat"), True), (self.engine.cleanup, False)):
            with self.subTest(screenshot_stays=screenshot_stays):
                # A new exchange empties this list, so each step gets its own.
                server.tasks["chat"]["turns"][0]["verification_attachments"] = [
                    {"origin": "verification", "expires_at": 0, "path": "expired.png"},
                    {"origin": "user", "expires_at": 0, "path": "user.png"},
                ]
                step()
                self.assertEqual((root / "expired.png").exists(), screenshot_stays)
                self.assertTrue((root / "user.png").exists())


class WiringTests(unittest.TestCase):
    """The worker builds its check tool from its own store and functions, each passed by name."""

    def test_the_tool_holds_the_worker_store_and_functions(self):
        tool = server.verification
        self.assertIs(tool.store, server.store)
        for name, function in {"ha_token": server.ha_token, "api_token": server.api_token, "redact": server.redact,
                               "check_config": server.check_home_assistant_config,
                               "task_options": server.task_options}.items():
            self.assertIs(getattr(tool, name), function, name)
        self.assertEqual(tool.dashboards, verification.DashboardFiles(
            config_root=server.CONFIG_ROOT, find_refs=server.find_lovelace_dashboard_refs,
            validate=server.validate_changed_files, save=server.save_lovelace_dashboard))

