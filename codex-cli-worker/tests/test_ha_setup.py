"""Editor requests and the persisted, per-chat automation history."""
import json
import secrets
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from chat_stores import chat_store

import approvals
import ha_call
import ha_client
import ha_setup
import ha_setup_mcp
import tool_threads

ACCESS = "x" * 40
THREAD = str(uuid.uuid4())
AUTOMATION_ID = "123"
CONFIG = {"triggers": [{"trigger": "event", "event_type": "example"}], "conditions": [],
          "actions": [], "mode": "single"}
SAVE = {"operation": "save", "title": "Porch", "sentence": "Watch for an event.",
        "request": "Watch the porch", "config": CONFIG}
BODY = {**CONFIG, "alias": "Porch", "description": "Watch for an event.\nMade with Codex. Request: Watch the porch"}
OLDER = {**BODY, "triggers": [{"trigger": "event", "event_type": "earlier"}]}
ENTITY = {"entity_id": "automation.porch", "attributes": {"id": AUTOMATION_ID}, "state": "off"}


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.calls = self.worker()
        self.calls.store.task_dir("chat").mkdir(parents=True)
        tool_threads.CHATS.bind("chat", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "chat")
        self.on_post = 200
        self.remote = {}
        self.events = []
        self.visible = [[ENTITY]]
        self.keep_old = False
        self.enterContext(patch.object(ha_client.requests, "request", side_effect=self.rest))
        self.enterContext(patch.object(ha_setup, "fetch_states", side_effect=self.states))
        self.enterContext(patch.object(ha_setup.time, "time_ns", return_value=123_000_000))
        self.enterContext(patch.object(ha_setup.time, "sleep"))
        self.enterContext(patch.object(ha_setup, "LAST_ID", 0))

    def worker(self):
        store = chat_store({"chat": {"status": "running"}}, self.root)
        worker = ha_call.HomeAssistantCall(store, lambda: ACCESS)
        worker.begin("chat")
        return worker

    def rest(self, method, url, **options):
        endpoint = ha_client.API_URL + "config/automation/config/"
        self.assertTrue(url.startswith(endpoint))
        self.assertEqual(options["headers"], {"Authorization": "Bearer " + ACCESS})
        self.assertFalse(options["allow_redirects"])
        automation_id = url.removeprefix(endpoint)
        body = options["json"]
        self.events.append((method, automation_id, body))
        if method == "GET":
            content = self.remote.get(automation_id)
            status = 404 if content is None else 200
        else:
            status = self.on_post
            if isinstance(status, Exception):
                raise status
            content = {"message": "Invalid editor configuration " + ACCESS}
            if status == 200 and not self.keep_old:
                self.remote[automation_id] = {"id": automation_id, **body}
        return SimpleNamespace(status_code=status, json=lambda: content)

    def states(self, path, access, **options):
        self.assertEqual((path, access), ("/states", ACCESS))
        self.events.append(("states",))
        return self.visible.pop(0) if len(self.visible) > 1 else self.visible[0]

    def ask(self, args=SAVE, tool="automation", worker=None):
        request = {"tool": tool, "thread_id": THREAD, "arguments": args}
        result = (worker or self.calls).dispatch(request)
        self.assertNotIn(ACCESS, json.dumps(result))
        return result

    def made(self):
        return self.ask({"operation": "made"}, "automation_read", self.worker())["automations"]

    def test_editor_round_trip(self):
        change = {**SAVE, "id": AUTOMATION_ID, "config": {**CONFIG, "mode": "restart"}}
        changed = {**BODY, "mode": "restart"}
        restore = {"operation": "restore", "id": AUTOMATION_ID, "title": SAVE["title"]}
        for args, posted, earlier in ((SAVE, BODY, False), (change, changed, True), (restore, BODY, False)):
            with self.subTest(args=args):
                self.events.clear()
                result = self.ask(args)
                self.assertEqual((result["status"], result["id"], result["entity_id"], result["state"],
                                  result["edit_path"]), ("saved", AUTOMATION_ID, ENTITY["entity_id"], "off",
                                                         f"/config/automation/edit/{AUTOMATION_ID}"))
                self.assertEqual(self.events, [("GET", AUTOMATION_ID, None), ("POST", AUTOMATION_ID, posted),
                                               ("GET", AUTOMATION_ID, None), ("states",)])
                self.assertEqual(self.made()[0]["has_earlier_version"], earlier)

    def test_readback_and_reload(self):
        def with_value(config, value):
            return {**config, "triggers": [{**CONFIG["triggers"][0], "event_data": {"active": value}}]}

        for label, old, config, visibility, status, state in (
            ("same title", OLDER, CONFIG, [[ENTITY]], "unconfirmed", None),
            ("true stored as 1", with_value(BODY, 1), with_value(CONFIG, True), [[ENTITY]], "unconfirmed", None),
            ("0 stored as false", with_value(BODY, False), with_value(CONFIG, 0), [[ENTITY]], "unconfirmed", None),
            ("delayed entity", None, CONFIG, [[], [ENTITY]], "saved", "off"),
            ("missing entity", None, CONFIG, [[]], "saved", "unknown"),
        ):
            with self.subTest(label=label):
                self.events.clear()
                self.visible = visibility
                self.keep_old = old is not None
                self.remote = {AUTOMATION_ID: old} if old else {}
                args = {**SAVE, "id": AUTOMATION_ID, "config": config} if old else SAVE
                result = self.ask(args)
                self.assertEqual((result["status"], result.get("state")), (status, state))
                row = next(row for row in self.made() if row["id"] == result["id"])
                self.assertEqual(row["confirmed"], old is None)
                if label == "delayed entity":
                    self.assertEqual(self.events.count(("states",)), 2)
                if state == "unknown":
                    self.assertIsNone(result["entity_id"])
                    self.assertEqual(result["message"],
                                     "Home Assistant does not list it yet. Read its state before you trigger it.")

    def test_record_survives_fresh_worker(self):
        cases = (
            ("new", False, 200, "saved", (True, True, False)),
            ("change", True, 200, "saved", (False, True, True)),
            ("rejected", False, 400, "not_saved", None),
            ("no answer", False, ha_client.requests.Timeout(ACCESS), "unconfirmed", (True, False, False)),
        )
        for label, edit, post, status, expected in cases:
            with self.subTest(label=label):
                (self.calls.store.task_dir("chat") / "automation-record.json").unlink(missing_ok=True)
                self.remote = {AUTOMATION_ID: OLDER} if edit else {}
                self.on_post = post
                result = self.ask({**SAVE, "id": AUTOMATION_ID} if edit else SAVE)
                self.assertEqual(result["status"], status)
                rows = [tuple(row[key] for key in ("made_here", "confirmed", "has_earlier_version"))
                        for row in self.made()]
                self.assertEqual(rows, [] if expected is None else [expected])
                if label == "new":
                    result = self.ask({"operation": "restore", "id": AUTOMATION_ID, "title": SAVE["title"]})
                    self.assertEqual(result["status"], "refused")
                    self.assertIn("automation.turn_off", result["message"])

    def test_an_unanswered_save_keeps_its_id(self):
        self.on_post = ha_client.requests.Timeout(ACCESS)
        first = self.ask()
        self.on_post = 200
        second = self.ask()  # the clock stands still, and Home Assistant holds nothing under the first id yet
        self.assertEqual((first["status"], second["status"]), ("unconfirmed", "saved"))
        self.assertNotEqual(first["id"], second["id"])

    def test_refusals_never_post(self):
        unknown = {**CONFIG, "actions": [{"target": {"entity_id": "light.missing"}}]}
        restore = {"operation": "restore", "id": AUTOMATION_ID, "title": "Wrong"}
        capital = {**CONFIG, "actions": [{"target": {"entity_id": "light.Missing"}}]}
        for args, status in (
            ({**SAVE, "config": capital}, "refused"),
            ({**SAVE, "extra": True}, "refused"),
            ({**SAVE, "id": "../example"}, "refused"),
            ({**SAVE, "config": {**CONFIG, "mode": "x" * 20_000}}, "too_large"),
            ({**SAVE, "config": unknown}, "refused"),
            ({**SAVE, "id": AUTOMATION_ID}, "refused"),
            (restore, "refused"),
        ):
            with self.subTest(args=args.keys(), status=status):
                self.events.clear()
                self.assertEqual(self.ask(args)["status"], status)
                self.assertFalse(any(event[0] == "POST" for event in self.events))
                self.assertEqual(self.made(), [])
        with patch.object(ha_setup, "atomic_json_write", side_effect=OSError):
            self.assertEqual(self.ask()["status"], "failed")
        self.calls.end("chat")
        self.assertEqual(self.ask()["status"], "unavailable")
        relay = ha_call.RelayCall(self.calls.store, lambda: ACCESS, lambda: True)
        self.assertEqual(self.ask(worker=relay)["status"], "refused")
        self.assertFalse(any(event[0] == "POST" for event in self.events))

    def test_ended_chat_stops_before_post_and_record(self):
        real_rest = self.rest
        def end_on_get(method, url, **options):
            response = real_rest(method, url, **options)
            self.calls.end("chat")
            return response

        with patch.object(ha_client.requests, "request", side_effect=end_on_get):
            self.assertEqual(self.ask()["status"], "unavailable")
        self.assertEqual(self.events, [("GET", AUTOMATION_ID, None)])
        self.assertEqual(self.made(), [])

        self.calls.begin("chat")
        self.events.clear()
        entered = threading.Event()
        real_validate = ha_setup.validate
        def mark_entered(*args):
            real_validate(*args)
            entered.set()

        outcome = []
        with patch.object(ha_setup, "validate", side_effect=mark_entered):
            with ha_setup.RECORD_LOCK:
                worker_thread = threading.Thread(target=lambda: outcome.append(self.ask()))
                worker_thread.start()
                self.assertTrue(entered.wait(5))
                self.calls.end("chat")
            worker_thread.join(5)
        self.assertEqual(outcome[0]["status"], "unavailable")
        self.assertEqual(self.events, [])
        self.assertEqual(self.made(), [])

        self.calls.begin("chat")
        self.events.clear()
        real_write = ha_setup.atomic_json_write
        def end_on_write(path, data):
            real_write(path, data)
            self.calls.end("chat")

        with patch.object(ha_setup, "atomic_json_write", side_effect=end_on_write):
            self.assertEqual(self.ask()["status"], "unavailable")
        self.assertEqual(self.events, [("GET", AUTOMATION_ID, None)])
        self.assertEqual(self.made(), [])

    def test_device_id_and_all_are_accepted_and_rejection_rolls_back(self):
        self.remote[AUTOMATION_ID] = OLDER
        config = {**CONFIG, "triggers": [{"trigger": "device", "entity_id": secrets.token_hex(16)}],
                  "actions": [{"action": "light.turn_off", "target": {"entity_id": "all"}}]}
        self.assertEqual(self.ask({**SAVE, "id": AUTOMATION_ID, "config": config})["status"], "saved")
        before = self.made()
        self.events.clear()
        result = self.ask({"operation": "restore", "id": AUTOMATION_ID, "title": "Wrong"})
        self.assertEqual(result["status"], "refused")
        self.assertFalse(self.events)
        self.on_post = 400
        result = self.ask({**SAVE, "id": AUTOMATION_ID, "title": "Renamed"})
        self.assertEqual(result["status"], "not_saved")
        self.assertIn("Invalid editor configuration", result["message"])
        self.assertEqual(self.made(), before)

    def test_get_and_prior_config_size(self):
        get = {"operation": "get", "id": AUTOMATION_ID}
        self.remote[AUTOMATION_ID] = OLDER
        self.assertEqual(self.ask(get, "automation_read")["config"], OLDER)
        self.remote[AUTOMATION_ID] = {**OLDER, "description": "x" * 20_000}
        self.assertEqual(self.ask(get, "automation_read")["status"], "too_large")
        self.assertEqual(self.ask({**SAVE, "id": AUTOMATION_ID})["status"], "too_large")
        self.assertTrue(all(event[0] == "GET" for event in self.events))

    def test_history_keeps_twenty_versions_across_entries(self):
        self.remote = {"one": {"id": "one", **OLDER}, "two": {"id": "two", **OLDER}}
        with patch.object(ha_setup, "entity_state", return_value=(None, "unknown")):
            for moment, automation_id in enumerate(["one", *(["two"] * 20), "one"], start=1):
                with patch.object(ha_setup.time, "time_ns", return_value=moment):
                    self.assertEqual(self.ask({**SAVE, "id": automation_id})["status"], "saved")
            self.assertEqual([row["id"] for row in self.made()], ["one", "two"])
            count = 0
            for row in self.made():
                args = {"operation": "restore", "id": row["id"], "title": row["title"]}
                while self.ask(args)["status"] == "saved":
                    count += 1
            self.assertEqual(count, 20)
            self.assertEqual(len(self.made()), 2)


class BridgeAndCardTests(unittest.TestCase):
    def test_bridge_discovery_and_forwarding(self):
        listing = ha_setup_mcp.respond({"method": "tools/list"})
        self.assertEqual([tool["name"] for tool in listing["tools"]], ["automation", "automation_read"])
        for tool, status, is_error in (("automation", "saved", False), ("automation", "unconfirmed", True),
                                       ("automation_read", "ok", False)):
            with self.subTest(tool=tool, status=status):
                request = {"method": "tools/call", "params": {
                    "name": tool, "arguments": SAVE, "_meta": {"threadId": THREAD}}}
                with patch.object(ha_setup_mcp, "forward", return_value={"status": status}) as forward:
                    response = ha_setup_mcp.respond(request)
                forward.assert_called_once_with(tool, SAVE, THREAD)
                self.assertEqual(response["isError"], is_error)
                self.assertEqual(json.loads(response["content"][0]["text"])["status"], status)

    def test_approval_card_describes_the_editor_action(self):
        for args, verb, detail in (
            (SAVE, "Save", SAVE["sentence"]),
            ({**SAVE, "id": AUTOMATION_ID}, "Change", SAVE["sentence"]),
            ({"operation": "restore", "id": AUTOMATION_ID, "title": SAVE["title"]},
             "Put back", "earlier configuration"),
        ):
            with self.subTest(verb=verb):
                words = approvals._tool_confirmation({"kind": "tool", "tool": "home_assistant_setup.automation",
                                                      "arguments": json.dumps(args), "can_allow": True})
                self.assertIn(verb, words["what"])
                self.assertIn(args["title"], words["what"])
                self.assertIn("Automations & scenes", words["where"])
                self.assertIn(detail, words["effect"])
