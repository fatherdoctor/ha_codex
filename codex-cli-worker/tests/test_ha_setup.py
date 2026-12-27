"""Editor requests and the persisted, per-chat automation history."""
import io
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
from test_server import server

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


DEVICE_LIST = {"type": "config/device_registry/list"}
AREA_LIST = {"type": "config/area_registry/list"}
FLOW_LIST = {"type": "config_entries/flow/progress"}
READ_BOTH = [DEVICE_LIST, AREA_LIST]
REPLY_TEXT = "y" * 40


class DeviceTests(unittest.TestCase):
    """The device tools against a stand-in for ha_client.ws that keeps each session's messages."""

    def setUp(self):
        store = chat_store({"chat": {"status": "running"}}, Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.calls = ha_call.HomeAssistantCall(store, lambda: ACCESS)
        self.calls.begin("chat")
        tool_threads.CHATS.bind("chat", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "chat")
        self.sessions = []
        self.errors = {}  # session number -> the error it ends with
        self.keep_old = False
        self.on_update = lambda: None
        self.flows = []
        self.areas = [{"area_id": "hall", "name": "Hall"}, {"area_id": "den_1", "name": "Den"},
                      {"area_id": "den_2", "name": "den"}]
        self.devices = [{"id": "one", "name": "Plug", "name_by_user": None, "manufacturer": "Example",
                         "model": "P1", "area_id": None, "created_at": 5.0}]
        self.enterContext(patch.object(ha_client, "ws", side_effect=self.ws))

    def ws(self, access, messages, limits):
        self.assertEqual((access, limits.timeout, limits.max_frame_bytes), (ACCESS, 15, 2 * 1024 * 1024))
        self.sessions.append(messages)
        if error := self.errors.get(len(self.sessions)):
            raise error
        return [self.result(message) for message in messages]

    def result(self, message):
        if message["type"] == "config/device_registry/update":
            device = next(device for device in self.devices if device["id"] == message["device_id"])
            if not self.keep_old:
                device.update({key: value for key, value in message.items() if key not in ("type", "device_id")})
            self.on_update()
            return {"device_entry": device}
        return {DEVICE_LIST["type"]: self.devices, AREA_LIST["type"]: self.areas,
                FLOW_LIST["type"]: self.flows}[message["type"]]

    def ask(self, tool="device", **args):
        self.sessions.clear()
        args = {"operation": "name_room", "device_id": "one", **args} if tool == "device" else args
        result = self.calls.dispatch({"tool": tool, "thread_id": THREAD, "arguments": args})
        self.assertNotIn(REPLY_TEXT, json.dumps(result))
        return result

    def test_found_keeps_only_found_setups(self):
        def flow(number, source, **context):
            return {"flow_id": f"flow{number}", "handler": "example", "context": {"source": source, **context}}

        self.flows = [flow(0, "reauth"), flow(1, "zeroconf", title_placeholders={"name": "n" * 300}),
                      flow(2, "import"), *(flow(number, "dhcp") for number in range(3, 40))]
        result = self.ask("device_read", operation="found")
        self.assertEqual(self.sessions, [[FLOW_LIST]])
        self.assertEqual(result["found"][:2], [{"flow_id": "flow1", "handler": "example", "name": "n" * 200},
                                               {"flow_id": "flow3", "handler": "example"}])
        self.assertEqual((len(result["found"]), result["total"]), (30, 38))
        self.assertTrue(result["message"].endswith("/config/integrations/dashboard"))

    def test_recent_order_and_areas(self):
        def device(number, moment):
            times = {} if moment is None else {"created_at": moment}
            return {"id": f"d{number}", "name": "Given", "name_by_user": "Shown", "manufacturer": "m" * 300,
                    "model": None, "area_id": "hall", **times}

        for label, moments, first, noted in (
            ("with times", [None, *map(float, range(1, 25))], ["d24", "d23", "d22"], False),
            ("one without a time", [None, 1.0, 2.0], ["d2", "d1", "d0"], False),
            ("without times", [None] * 25, ["d0", "d1", "d2"], True),
        ):
            with self.subTest(label=label):
                self.devices = [device(number, moment) for number, moment in enumerate(moments)]
                result = self.ask("device_read", operation="recent")
                self.assertEqual(self.sessions, [READ_BOTH])
                self.assertEqual([row["id"] for row in result["devices"]][:3], first)
                self.assertEqual(len(result["devices"]), min(20, len(moments)))
                self.assertEqual("message" in result, noted)
                self.assertEqual(result["devices"][0], {"id": first[0], "name": "Shown", "manufacturer": "m" * 200,
                                                        "model": None, "area_id": "hall", "area": "Hall"})
        result = self.ask("device_read", operation="areas")
        self.assertEqual(self.sessions, [[AREA_LIST]])
        self.assertEqual(result["areas"][0], {"id": "hall", "name": "Hall"})

    def test_a_long_answer_fits_the_bridge(self):
        self.areas = [{"area_id": f"room{number}", "name": "\u05d0" * 200} for number in range(100)]
        result = self.ask("device_read", operation="areas")
        self.assertTrue(result["areas"] and result["truncated"])
        self.assertLess(len(json.dumps(result)), ha_setup_mcp.RESPONSE_LIMIT)

    def test_name_room_sends_only_the_given_fields(self):
        for args, sent, shown in (
            ({"name": "Desk plug"}, {"name_by_user": "Desk plug"}, ("Desk plug", None)),
            ({"area": "HALL"}, {"area_id": "hall"}, ("Plug", "Hall")),
            ({"name": "Desk plug", "area": "hall"}, {"name_by_user": "Desk plug", "area_id": "hall"},
             ("Desk plug", "Hall")),
        ):
            with self.subTest(args=args):
                self.devices[0].update(name_by_user=None, area_id=None)
                result = self.ask(**args)
                update = {"type": "config/device_registry/update", "device_id": "one", **sent}
                self.assertEqual(self.sessions, [READ_BOTH, [update], READ_BOTH])
                self.assertEqual((result["status"], result["device"]["name"], result["device"]["area"]),
                                 ("saved", *shown))

    def test_name_room_sends_nothing_without_one_match(self):
        for args, status, candidates, sessions in (
            ({"area": "DEN"}, "not_sent", ["den_1", "den_2"], [READ_BOTH]),
            ({"name": "Desk plug", "area": "Attic"}, "not_sent", ["hall", "den_1", "den_2"], [READ_BOTH]),
            ({"device_id": "two", "name": "Desk plug"}, "refused", [], [READ_BOTH]),
            ({}, "refused", [], []),
            ({"name": " "}, "refused", [], []),
            ({"name": "x" * 201}, "refused", [], []),
            ({"name": "Desk plug", "disabled_by": "user"}, "refused", [], []),
        ):
            with self.subTest(args=args):
                result = self.ask(**args)
                self.assertEqual((result["status"], [row["id"] for row in result.get("candidates", [])]),
                                 (status, candidates))
                self.assertEqual(self.sessions, sessions)

    def test_a_different_readback_is_reported(self):
        self.keep_old = True
        result = self.ask(name="Desk plug", area="Hall")
        self.assertEqual((result["status"], result["device"]["name"], result["device"]["area"]),
                         ("unconfirmed", "Plug", None))
        self.assertIn("differs", result["message"])

    def test_a_failed_session_gives_its_kind_only(self):
        reply = {"error": {"message": REPLY_TEXT}}
        errors = [(kind, ha_client.WsError(kind, reply))
                  for kind in ("auth", "timeout", "too_large", "invalid", "failed", "no_result")]
        errors.append(("connection", ha_client.websocket.WebSocketException(REPLY_TEXT)))
        for kind, error in errors:
            for number in (1, 2, 3):
                with self.subTest(kind=kind, session=number):
                    self.errors = {number: error}
                    result = self.ask(name="Desk plug")
                    self.assertEqual((result["status"], result["kind"], len(self.sessions)), ("failed", kind, number))
                    # Only a change that cannot have arrived is reported as no change.
                    unchanged = number == 1 or (number == 2 and kind in ("auth", "failed"))
                    self.assertEqual("Nothing was changed" in result["message"], unchanged)
                    with patch.object(ha_setup_mcp, "forward", return_value=result):
                        answer = ha_setup_mcp.respond({"method": "tools/call", "params": {"name": "device"}})
                    self.assertEqual((json.loads(answer["content"][0]["text"])["status"], answer["isError"]),
                                     ("failed", True) if unchanged else ("unconfirmed", False))

    def test_an_ended_chat_sends_no_update(self):
        real_result = self.result

        def end_on_read(message):
            self.calls.end("chat")
            return real_result(message)

        with patch.object(self, "result", side_effect=end_on_read):
            self.assertEqual(self.ask(name="Desk plug")["status"], "unavailable")
        self.assertEqual(self.sessions, [READ_BOTH])

    def test_the_launch_and_the_cards_follow_the_tool_lists(self):
        args = server.build_app_server_args()
        for tool, mode in (("device", "prompt"), ("device_read", "approve")):
            with self.subTest(tool=tool):
                self.assertIn(f'mcp_servers.home_assistant_setup.tools.{tool}.approval_mode="{mode}"', args)
                self.assertEqual(("home_assistant_setup", tool) in approvals.TOOL_CARDS, mode == "prompt")


class PresentNameTests(unittest.TestCase):
    """A save request that Codex sends, up to the record that the page draws."""

    def setUp(self):
        self.enterContext(patch.object(ha_client, "ha_token", return_value=ACCESS))
        self.devices = [{"id": "other", "name": "Fan"}, {"id": "one", "name": "Plug", "name_by_user": None}]
        self.reply = (200, {"alias": "Hall light"})
        self.error = None
        self.lookups = []
        self.records = []
        self.enterContext(patch.object(ha_client, "ws", side_effect=self.ws))
        self.enterContext(patch.object(ha_client, "read_limited", side_effect=self.read_limited))
        self.during = lambda: None  # What happens while a name is read.
        # The worker's own session class, which holds the lock while it handles a message.
        self.session = server.AppServerSession(
            io.StringIO(), lock=threading.RLock(), thread_params={"threadId": "thread"}, turn_params={},
            on_event=lambda event: None, on_approvals=lambda records: setattr(self, "records", records),
            on_final=lambda text: None, is_active=lambda: True,
            redact=lambda text: text.replace(REPLY_TEXT, "[redacted]"), owns_connection=False)
        self.session.thread_id, self.session.turn_id = "thread", "turn"

    def look(self, target):
        """Note a lookup: nothing is published yet, and another thread can take the session's lock."""
        self.lookups.append(target)
        self.assertEqual(self.records, [])
        taken = []

        def take():
            taken.append(self.session.lock.acquire(timeout=5))
            if taken[0]:
                self.session.lock.release()

        other = threading.Thread(target=take)
        other.start()
        other.join(10)
        self.assertEqual(taken, [True])
        self.during()
        if self.error:
            raise self.error

    def ws(self, access, messages, limits):
        self.assertEqual((access, messages), (ACCESS, [DEVICE_LIST]))
        self.look("devices")
        return [self.devices]

    def read_limited(self, access, method, path, **limits):
        self.assertEqual((access, method), (ACCESS, "GET"))
        self.look(path.rsplit("/", 1)[1])
        status, config = self.reply
        return status, json.dumps(config).encode()

    def ask(self, tool, args):
        """Send Codex's request, and wait until the worker is done with it."""
        self.lookups, self.records = [], []
        self.session._records.clear()
        self.session._pending.clear()
        before = threading.enumerate()
        self.session.receive({"id": 7, "method": approvals.TOOL_APPROVAL, "params": {
            "threadId": "thread", "turnId": "turn", "serverName": "home_assistant_setup", "mode": "form",
            "message": f'Allow the home_assistant_setup MCP server to run tool "{tool}"?',
            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": args}}})
        for thread in threading.enumerate():
            if thread not in before:
                thread.join(20)

    def test_the_card_names_what_it_changes(self):
        device = {"operation": "name_room", "device_id": "one", "name": "Desk plug"}
        change = {**SAVE, "id": AUTOMATION_ID}
        restore = {"operation": "restore", "id": AUTOMATION_ID, "title": "Porch"}
        given = [{"id": "one", "name": "Plug", "name_by_user": "Lamp\nplug"}]
        hidden = [{"id": "one", "name": "Plug " + REPLY_TEXT}]
        for label, tool, args, state, name, lookups in (
            ("device", "device", device, {}, "Plug", ["devices"]),
            ("device with a given name", "device", device, {"devices": given}, "Lamp plug", ["devices"]),
            ("hidden text in the name", "device", device, {"devices": hidden}, "Plug [redacted]", ["devices"]),
            ("changed automation", "automation", change, {}, "Hall light", [AUTOMATION_ID]),
            ("restored automation", "automation", restore, {}, "Hall light", [AUTOMATION_ID]),
            ("new automation", "automation", SAVE, {}, None, []),
            ("unknown device", "device", device, {"devices": []}, None, ["devices"]),
            ("no device list", "device", device, {"devices": None}, None, ["devices"]),
            ("failed session", "device", device, {"error": ha_client.WsError("timeout")}, None, ["devices"]),
            ("unknown automation", "automation", change, {"reply": (404, {})}, None, [AUTOMATION_ID]),
            ("no configuration", "automation", change, {"reply": (200, [])}, None, [AUTOMATION_ID]),
            ("no title", "automation", change, {"reply": (200, {})}, None, [AUTOMATION_ID]),
            ("no answer", "automation", change, {"error": ha_client.requests.Timeout()}, None, [AUTOMATION_ID]),
            ("long answer", "automation", change, {"error": ha_client.ResponseTooLarge()}, None, [AUTOMATION_ID]),
        ):
            with self.subTest(label=label), patch.dict(vars(self), state):
                self.ask(tool, args)
                [record] = self.records
                self.assertEqual((record["status"], record["can_allow"]), ("pending", True))
                self.assertEqual((record.get("present_name"), self.lookups), (name, lookups))
                what = record["confirmation"]["what"]
                self.assertEqual(what.partition(" Now: ")[2], name or "")

    def test_a_request_that_ends_during_the_lookup_gets_no_card(self):
        resolved = {"method": "serverRequest/resolved", "params": {"threadId": "thread", "requestId": 7}}
        for label, during in (("resolved", lambda: self.session.receive(resolved)), ("closed", self.session.close)):
            with self.subTest(label=label):
                self.during = during
                self.ask("automation", {**SAVE, "id": AUTOMATION_ID})
                self.assertEqual((self.lookups, self.records, self.session.error), ([AUTOMATION_ID], [], ""))
                self.assertFalse(self.session.waiting_for_user())


class BridgeAndCardTests(unittest.TestCase):
    def test_device_card_names_what_changes(self):
        for args, what in (
            ({"name": "Desk plug"}, 'Name the device "Desk plug". Now: Plug'),
            ({"area": "Hall"}, 'Put the device in the room "Hall". Now: Plug'),
            ({"name": "Desk plug", "area": "Hall"},
             'Name the device "Desk plug" and put it in the room "Hall". Now: Plug'),
        ):
            with self.subTest(args=args):
                arguments = json.dumps({"operation": "name_room", "device_id": "one", **args})
                words = approvals._tool_confirmation({"kind": "tool", "tool": "home_assistant_setup.device",
                                                      "arguments": arguments, "can_allow": True, "present_name": "Plug"})
                self.assertEqual(words, {"what": what, "where": "Settings > Devices & services, this one device.",
                                         "effect": "Its entities keep their ids. Nothing else changes."})

    def test_the_save_card_line_names_what_the_configuration_does(self):
        for label, config, line in (
            ("one action on one entity",
             {"actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front"}}]},
             "Does: lock.unlock on lock.front"),
            ("a trigger entity and a list of targets",
             {"triggers": [{"trigger": "state", "entity_id": "sensor.motion"}],
              "actions": [{"service": "light.turn_on", "target": {"entity_id": "light.a, light.b"}}]},
             "Does: light.turn_on on light.a, light.b"),
            ("each action names its own target",
             {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.a"}},
                          {"action": "light.turn_off", "target": {"entity_id": "light.b"}}]},
             "Does: light.turn_on on light.a, then light.turn_off on light.b"),
            ("an action without an entity",
             {"actions": [{"action": "homeassistant.restart"}]},
             "Does: homeassistant.restart"),
            ("one action twice",
             {"actions": [{"action": "light.turn_on"}, {"action": "light.turn_on"}]},
             "Does: light.turn_on, then light.turn_on"),
            ("the same entity twice",
             {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}},
                          {"action": "light.turn_on", "target": {"entity_id": "light.porch"}}]},
             "Does: light.turn_on on light.porch, then light.turn_on on light.porch"),
            ("a valid and an invalid action",
             {"actions": [{"action": "light.turn_on"}, {"action": "Turn on"}]},
             "Does: see the details"),
            ("a sequence action beside a plain one",
             {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}},
                          {"choose": [{"conditions": [], "sequence": [
                              {"action": "lock.unlock", "target": {"entity_id": "lock.front"}}]}]}]},
             "Does: see the details"),
            ("only a sequence action",
             {"actions": [{"if": [{"condition": "state", "entity_id": "sensor.motion", "state": "on"}],
                           "then": [{"action": "lock.lock", "target": {"entity_id": "lock.front"}}]}]},
             "Does: see the details"),
            ("an entry that is no action object",
             {"actions": [{"action": "light.turn_on"}, "delay"]},
             "Does: see the details"),
            ("a template", {"actions": [{"action": "light.turn_on",
                                         "target": {"entity_id": "{{ states('light.x') }}"}}]},
             "Does: see the details"),
            ("a device", {"triggers": [{"trigger": "device", "device_id": "abc"}], "actions": []},
             "Does: see the details"),
            ("an area", {"conditions": [{"area_id": "hall"}], "actions": []},
             "Does: see the details"),
            ("no action", {"triggers": [], "conditions": [], "actions": [], "mode": "single"},
             "Does: see the details"),
            ("an action name of another form", {"actions": [{"action": "Turn on"}]},
             "Does: see the details"),
        ):
            with self.subTest(label=label):
                # does_line is the builder the save card's line comes from; the old card had no such line.
                self.assertEqual(ha_setup.does_line(config), line)
                words = ha_setup.card_words("automation", json.dumps({**SAVE, "config": config}), "")
                self.assertIn("does", words)
                self.assertEqual(words["does"], line)
        restore = {"operation": "restore", "id": AUTOMATION_ID, "title": SAVE["title"]}
        device = {"operation": "name_room", "device_id": "one", "name": "Desk plug"}
        for tool, args in (("automation", restore), ("device", device)):
            with self.subTest(tool=tool):
                self.assertNotIn("does", ha_setup.card_words(tool, json.dumps(args), ""))

    def test_bridge_discovery_and_forwarding(self):
        listing = ha_setup_mcp.respond({"method": "tools/list"})
        self.assertEqual([tool["name"] for tool in listing["tools"]],
                         ["automation", "device", "automation_read", "device_read"])
        for tool, status, is_error in (("automation", "saved", False), ("automation", "unconfirmed", False),
                                       ("automation", "not_saved", True),
                                       ("automation_read", "ok", False), ("device", "saved", False),
                                       ("device", "not_sent", True), ("device_read", "ok", False)):
            with self.subTest(tool=tool, status=status):
                request = {"method": "tools/call", "params": {
                    "name": tool, "arguments": SAVE, "_meta": {"threadId": THREAD}}}
                with patch.object(ha_setup_mcp, "forward", return_value={"status": status}) as forward:
                    response = ha_setup_mcp.respond(request)
                forward.assert_called_once_with(tool, SAVE, THREAD)
                self.assertEqual(response["isError"], is_error)
                self.assertEqual(json.loads(response["content"][0]["text"])["status"], status)

    def test_bridge_distinguishes_a_read_timeout_from_an_unconfirmed_save(self):
        for tool, is_error in (("automation", False), ("device", False),
                               ("automation_read", True), ("device_read", True)):
            with self.subTest(tool=tool):
                with patch.object(ha_setup_mcp, "forward", side_effect=TimeoutError):
                    response = ha_setup_mcp.respond({"method": "tools/call", "params": {"name": tool}})
                self.assertEqual(response["isError"], is_error)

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
