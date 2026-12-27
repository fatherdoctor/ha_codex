"""Save and read editor automations, and read and name devices, using the worker's Home Assistant access."""
import copy
import json
import re
import threading
import time

import requests
import websocket

import ha_client
from approval_words import _one_line
from ha_setup_mcp import RESPONSE_LIMIT
from relay_reads import fetch_states
from task_store import atomic_json_write

CONFIG_LIMIT = 20_000
RECORD_LOCK = threading.Lock()
LAST_ID = 0  # the newest id that `prepare` gave out; its caller holds RECORD_LOCK
TURN_OFF = "To turn it off, use automation.turn_off through home_assistant_call.call."
ID = re.compile(r"[A-Za-z0-9_]+")
ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")

DEVICE_TOOLS = ("device", "device_read")
# A change uses three sessions; together they end before the bridge stops waiting (ha_setup_mcp.WAIT_SECONDS).
DEVICE_LIMITS = ha_client.WsLimits(timeout=15, deadline=25, max_frame_bytes=2 * 1024 * 1024)
# The present name on a save card. The card waits for it, so the time is short.
NAME_LIMITS = ha_client.WsLimits(timeout=3, deadline=5, max_frame_bytes=2 * 1024 * 1024)
DEVICES = {"type": "config/device_registry/list"}
AREAS = {"type": "config/area_registry/list"}
# The sources that Home Assistant's own page counts as found. A new sign-in (reauth) is no new device.
FOUND_SOURCES = (
    "bluetooth", "dhcp", "discovery", "esphome", "hardware", "hassio", "homekit", "integration_discovery", "mqtt",
    "ssdp", "unignore", "usb", "zeroconf",
)
MAX_FOUND = 30
MAX_RECENT = 20
TEXT_LIMIT = 200
SETUP_SCREEN = "/config/integrations/dashboard"
FINISH_SETUP = f"A setup is finished in Home Assistant's own screen: {SETUP_SCREEN}"


class Refused(ValueError):
    """A request that cannot be sent to the editor."""

    status = "refused"


class TooLarge(Refused):
    status = "too_large"


class Unavailable(Refused):
    status = "unavailable"


class SessionFailed(Refused):
    """A WebSocket session without every result; only its kind is kept, never the text of a reply."""

    status = "failed"

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def ensure_active(is_active):
    if not is_active():
        raise Unavailable("No running exchange: nothing was sent")


def check_size(config):
    if len(json.dumps(config, allow_nan=False).encode()) > CONFIG_LIMIT:
        raise TooLarge("The automation configuration exceeds 20,000 bytes. Open the Home Assistant editor.")


def validate(tool, args):
    """Check the tool's operation and fields before accessing Home Assistant."""
    if not isinstance(args, dict):
        raise Refused("Give an argument object.")
    if tool in DEVICE_TOOLS:
        validate_device(tool, args)
        return
    operation = args.get("operation")
    if tool == "automation" and operation == "save":
        required = {"operation", "title", "sentence", "request", "config"}
        optional = {"id"}
        if not isinstance(args.get("config"), dict):
            raise Refused("Give the automation configuration as an object.")
        if set(args["config"]) - {"triggers", "conditions", "actions", "mode"}:
            raise Refused("The configuration has an unknown field.")
        check_size(args["config"])
    elif tool == "automation" and operation == "restore":
        required, optional = {"operation", "id", "title"}, set()
    elif tool == "automation_read" and operation in ("get", "made"):
        required = {"operation", "id"} if operation == "get" else {"operation"}
        optional = set()
    else:
        raise Refused("Unknown automation operation.")
    if not required <= args.keys() or args.keys() - required - optional:
        raise Refused("The operation has missing or unknown fields.")
    for field in args.keys() & {"title", "sentence", "request"}:
        if not isinstance(args[field], str) or not args[field].strip():
            raise Refused(f"Give {field} as nonempty text.")
    if operation == "save" and len(args["sentence"].splitlines()) != 1:
        raise Refused("Describe the automation in one plain sentence.")
    if "id" in args and (not isinstance(args["id"], str) or not ID.fullmatch(args["id"])):
        raise Refused("Use only letters, digits and underscores in the automation id.")


def validate_device(tool, args):
    """Check the operation and the fields of the tool device or device_read."""
    if args.get("operation") not in (("name_room",) if tool == "device" else ("found", "recent", "areas")):
        raise Refused("Unknown device operation.")
    fields = args.keys() - {"operation"}
    if tool == "device_read":
        if fields:
            raise Refused("The operation has unknown fields.")
        return
    if "device_id" not in fields or fields - {"device_id", "name", "area"} or not fields & {"name", "area"}:
        raise Refused("Give device_id, and name, area or both.")
    for field in fields:
        value = args[field]
        if (not isinstance(value, str) or not value.strip() or len(value) > TEXT_LIMIT
                or len(value.splitlines()) != 1):
            raise Refused(f"Give {field} as one line of 1 to {TEXT_LIMIT} characters.")


def entity_ids(value, field=None):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from entity_ids(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from entity_ids(item, field)
    elif field == "entity_id" and isinstance(value, str):
        if any(marker in value for marker in ("{{", "{%", "{#")):
            return
        for candidate in value.split(","):
            candidate = candidate.strip().lower()  # Home Assistant lower-cases an entity id before it uses it.
            if ENTITY.fullmatch(candidate):
                yield candidate


def states(access, timeout=None):
    rows = fetch_states("/states", access, **({"timeout": timeout} if timeout else {}))
    if not isinstance(rows, list):
        raise ValueError("Invalid state list")
    return [row for row in rows if isinstance(row, dict)]


def verify_entities(access, config):
    needed = set(entity_ids(config))
    if needed:
        present = {row.get("entity_id") for row in states(access)}
        missing = needed - present
        if missing:
            raise Refused("Unknown entities: " + ", ".join(sorted(missing)))


def editor_path(automation_id):
    return f"config/automation/config/{automation_id}"


def editor(access, method, automation_id, config=None):
    return ha_client.rest(access, method, editor_path(automation_id), config, timeout=10, allow_redirects=False)


def get_config(access, automation_id):
    response = editor(access, "GET", automation_id)
    if response.status_code == 404:
        return None
    if response.status_code != 200 or not isinstance(config := response.json(), dict):
        raise ValueError("Invalid editor response")
    return config


def normalization(config):
    """Account for the editor's id and the automation schema's renamed top-level keys.

    The result is JSON text, because Python finds true equal to 1 and false equal to 0.
    """
    result = {key: value for key, value in config.items() if key != "id"}
    for old, new in (("trigger", "triggers"), ("condition", "conditions"), ("action", "actions")):
        if old in result and new not in result:
            result[new] = result.pop(old)
    return json.dumps(result, sort_keys=True)


def fit(result, key):
    """Drop rows from the end of result[key] until the answer fits the bridge's line."""
    while len(json.dumps(result).encode()) + 1 > RESPONSE_LIMIT:
        result[key].pop()
        result["truncated"] = True
    return result


def made(record):
    entries = sorted(record.values(), key=lambda entry: entry["saved_at"], reverse=True)
    return fit({"status": "ok", "automations": [
        {**{key: entry[key] for key in ("id", "title", "saved_at", "made_here", "confirmed")},
         "has_earlier_version": bool(entry["versions"])} for entry in entries[:50]
    ]}, "automations")


def trim_versions(record):
    versions = [(entry, version) for entry in record.values() for version in entry["versions"]]
    versions.sort(key=lambda pair: pair[1]["saved_at"], reverse=True)
    for entry, version in versions[20:]:
        entry["versions"].remove(version)


def prepare(access, args, record, is_active=lambda: True):
    """Choose the id and editor body, and stage an unconfirmed record entry."""
    global LAST_ID
    operation = args["operation"]
    automation_id = args.get("id")
    entry = record.get(automation_id)
    now = time.time_ns()
    if operation == "restore":
        if entry is None or entry["title"] != args["title"]:
            raise Refused("This chat has no saved automation with that id and title.")
        if not entry["versions"]:
            message = "No earlier version is kept."
            if entry["made_here"]:
                message += " " + TURN_OFF
            raise Refused(message)
        config = entry["versions"][-1]["config"]
        check_size(config)
        verify_entities(access, config)
        ensure_active(is_active)
        if get_config(access, automation_id) is None:
            raise Refused("Home Assistant has no automation with that id.")
        ensure_active(is_active)
        entry["confirmed"] = False
        return automation_id, config, entry

    config = {**args["config"], "alias": args["title"],
              "description": args["sentence"] + "\nMade with Codex. Request: " + args["request"][:300]}
    verify_entities(access, config)
    ensure_active(is_active)
    new = automation_id is None
    if new:
        candidate = max(now // 1_000_000, LAST_ID + 1)
        while get_config(access, str(candidate)) is not None:
            ensure_active(is_active)
            candidate += 1
        ensure_active(is_active)
        LAST_ID = candidate
        automation_id = str(candidate)
    else:
        previous = get_config(access, automation_id)
        ensure_active(is_active)
        if previous is None:
            raise Refused("Home Assistant has no automation with that id.")
        check_size(previous)
    check_size(config)
    entry = record.setdefault(automation_id, {"id": automation_id, "made_here": new, "versions": []})
    if not new:
        entry["versions"].append({"config": previous, "saved_at": now})
    entry.update(title=args["title"], saved_at=now, confirmed=False)
    trim_versions(record)
    return automation_id, config, entry


def entity_state(access, automation_id, is_active=lambda: True):
    """Bound the wait for the asynchronous reload that publishes a new automation entity."""
    deadline = time.monotonic() + 5
    for _ in range(11):
        if not is_active():
            break
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            for row in states(access, (min(left, 1), left)):
                entity = row.get("entity_id")
                attributes = row.get("attributes")
                if (isinstance(entity, str) and entity.startswith("automation.")
                        and isinstance(attributes, dict) and attributes.get("id") == automation_id):
                    return entity, row.get("state") or "unknown"
        except (requests.RequestException, ValueError):
            pass
        if not is_active():
            break
        left = deadline - time.monotonic()
        if left > 0:
            time.sleep(min(0.5, left))
    return None, "unknown"


def save(access, args, path, record, redact, is_active=lambda: True):
    original = copy.deepcopy(record)
    automation_id, config, entry = prepare(access, args, record, is_active)
    ensure_active(is_active)
    body = {key: value for key, value in config.items() if key != "id"}
    atomic_json_write(path, record)
    if not is_active():
        atomic_json_write(path, original)
        raise Unavailable("No running exchange: nothing was sent")
    uncertain = {"status": "unconfirmed", "id": automation_id,
                 "message": "Could not confirm the save. Read the automation before retrying."}
    try:
        response = editor(access, "POST", automation_id, body)
        if response.status_code == 400:
            atomic_json_write(path, original)
            try:
                message = response.json().get("message", "")
            except (AttributeError, ValueError):
                message = response.text
            message = redact(str(message).replace(access, "[redacted]"))[:500]
            return {"status": "not_saved", "message": f"{message} Nothing changed."}
        if response.status_code != 200:
            return uncertain
        actual = get_config(access, automation_id)
        if actual is None or normalization(actual) != normalization(body):
            return uncertain
        if args["operation"] == "restore":
            entry["versions"].pop()
            entry.update(title=actual.get("alias") or automation_id, saved_at=time.time_ns())
        entry["confirmed"] = True
        atomic_json_write(path, record)
    except (OSError, ValueError, requests.RequestException):
        return uncertain
    entity, state = entity_state(access, automation_id, is_active)
    result = {"status": "saved", "id": automation_id, "entity_id": entity, "state": state,
              "edit_path": f"/config/automation/edit/{automation_id}"}
    if args["operation"] == "restore" and entry["made_here"]:
        result["message"] = TURN_OFF
    if entity is None:
        note = "Home Assistant does not list it yet. Read its state before you trigger it."
        result["message"] = " ".join(filter(None, (result.get("message"), note)))
    return result


def read_record(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def registry(access, *messages, failure="Nothing was changed.", limits=DEVICE_LIMITS):
    """Send the messages in one WebSocket session and return their results; failure says what a failed one leaves."""
    try:
        return ha_client.ws(access, list(messages), limits)
    except ha_client.WsError as exc:
        kind = exc.kind
    except (OSError, websocket.WebSocketException):
        kind = "connection"
    raise SessionFailed(kind, failure)


def read_lists(access, *messages, failure="Nothing was changed.", limits=DEVICE_LIMITS):
    """Return the rows of each list that the messages ask for."""
    results = registry(access, *messages, failure=failure, limits=limits)
    if not all(isinstance(result, list) for result in results):
        raise SessionFailed("invalid", failure)
    return [[row for row in result if isinstance(row, dict)] for result in results]


def can_read_name(tool, args):
    """Say whether a request is valid and names an existing target by its id, and Home Assistant can be asked."""
    try:
        validate(tool, args)
    except (ValueError, RecursionError):
        return False
    return (tool == "device" or "id" in args) and bool(ha_client.ha_token())


def read_name(tool, args, publish, fail):
    """Read the present name on a thread of its own, then give it to publish; fail gets the text of an error there."""
    def run():
        try:
            publish(present_name(tool, args))
        except Exception as exc:  # noqa: BLE001 - an error ends the exchange, as one in the reader of its output does.
            fail(f"Codex permission connection failed: {exc}")

    threading.Thread(target=run, daemon=True, name="save-card-name").start()


def present_name(tool, args):
    """Return the name that the device or automation of a valid save request has now, or "" when it cannot be read."""
    access = ha_client.ha_token()
    try:
        if tool == "device":
            [devices] = read_lists(access, DEVICES, limits=NAME_LIMITS)
            device = next((device for device in devices if device.get("id") == args["device_id"]), {})
            name = device.get("name_by_user") or device.get("name")
        else:
            status, body = ha_client.read_limited(
                access, "GET", editor_path(args["id"]), max_bytes=NAME_LIMITS.max_frame_bytes,
                timeout=NAME_LIMITS.timeout, deadline=NAME_LIMITS.deadline)
            config = json.loads(body) if status == 200 else None
            name = config.get("alias") if isinstance(config, dict) else None
    except (OSError, ValueError, RecursionError, ha_client.ResponseTooLarge):
        return ""
    return name if isinstance(name, str) else ""


TEMPLATES = ("{{", "{%", "{#")
# The id fields that name a device or an area; the card's line cannot name them, so it says to see the details.
TARGET_FIELDS = ("device_id", "area_id")


def does_line(config):
    """Return the save card's line that the worker makes from the configuration: its action names and entity ids.

    A template, a device or an area is no id the line can name. An action the line cannot name — a sequence action
    such as choose, if, repeat or parallel, an entry that is no action object, or a name of another form — cannot be
    shown either, so the line then says to see the details, where the configuration is shown in full, rather than
    name some of the actions and not the rest.
    """
    whole = True

    def walk(value):
        nonlocal whole
        if isinstance(value, dict):
            for key, item in value.items():
                if key in TARGET_FIELDS:
                    whole = False
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str) and any(marker in value for marker in TEMPLATES):
            whole = False

    walk(config)
    descriptions = []
    actions = config.get("actions") if isinstance(config, dict) else None
    for entry in actions if isinstance(actions, list) else []:
        value = entry.get("action", entry.get("service")) if isinstance(entry, dict) else None
        # Only a plain action with a name of its own can be listed. A sequence action (if/then/else, choose,
        # repeat, parallel), an entry that is no action object, or a name of another form cannot, so the line
        # falls back to the details rather than name some of the actions and not the rest.
        if isinstance(value, str) and ENTITY.fullmatch(value):
            ids = list(dict.fromkeys(entity_ids(entry)))
            descriptions.append(value + (" on " + ", ".join(ids) if ids else ""))
        else:
            whole = False
    if not whole or not descriptions:
        return "Does: see the details"
    return "Does: " + ", then ".join(descriptions)


def card_words(tool, arguments, present):
    """Return the plain words of a save card, or None for invalid arguments; present is the target's name now, or "".

    A save or a change of an automation also carries "does": the line the card shows outside its fold, which the
    worker makes from the configuration.
    """
    try:
        args = json.loads(arguments)
        validate(tool, args)
    except (ValueError, RecursionError):
        return None
    now = f" Now: {present}" if present else ""
    if tool == "device":
        name, room = (_one_line(args.get(field, "")) for field in ("name", "area"))
        if "name" not in args:
            what = f'Put the device in the room "{room}".'
        else:
            what = f'Name the device "{name}"' + (f' and put it in the room "{room}".' if "area" in args else ".")
        return {"what": what + now, "where": "Settings > Devices & services, this one device.",
                "effect": "Its entities keep their ids. Nothing else changes."}
    title = _one_line(args["title"])
    if args["operation"] == "restore":
        verb = "Put back the earlier version of"
        effect = "Home Assistant puts back the earlier configuration."
    else:
        verb = "Change" if "id" in args else "Save"
        effect = "Home Assistant updates this automation. Codex describes it: " + _one_line(args["sentence"])
    words = {"what": f'{verb} the automation "{title}".{now}',
             "where": "Settings > Automations & scenes, where Home Assistant's editor reads it.",
             "effect": effect}
    if args["operation"] != "restore":
        words["does"] = does_line(args["config"])
    return words


def short(value):
    """Return a text of Home Assistant cut at TEXT_LIMIT, or None when it is no text."""
    return value[:TEXT_LIMIT] if isinstance(value, str) else None


def device_row(device, areas):
    area = next((area for area in areas if area.get("area_id") == device.get("area_id")), {})
    return {"id": short(device.get("id")), "name": short(device.get("name_by_user") or device.get("name")),
            "manufacturer": short(device.get("manufacturer")), "model": short(device.get("model")),
            "area_id": short(device.get("area_id")), "area": short(area.get("name"))}


def area_rows(areas):
    return [{"id": short(area.get("area_id")), "name": short(area.get("name"))} for area in areas]


def created(device):
    """Return when the device was made; 0, which Home Assistant gives an old device, also stands for not known."""
    moment = device.get("created_at")
    return moment if type(moment) in (int, float) else 0


def found_row(flow):
    names = flow["context"].get("title_placeholders")
    name = short(names.get("name")) if isinstance(names, dict) else None
    return {"flow_id": short(flow.get("flow_id")), "handler": short(flow.get("handler")),
            **({"name": name} if name else {})}


def device_read(access, operation):
    if operation == "found":
        [flows] = read_lists(access, {"type": "config_entries/flow/progress"})
        found = [flow for flow in flows if isinstance(flow.get("context"), dict)
                 and flow["context"].get("source") in FOUND_SOURCES]
        return fit({"status": "ok", "total": len(found), "found": [found_row(flow) for flow in found[:MAX_FOUND]],
                    "message": FINISH_SETUP}, "found")
    if operation == "areas":
        [areas] = read_lists(access, AREAS)
        return fit({"status": "ok", "areas": area_rows(areas)}, "areas")
    devices, areas = read_lists(access, DEVICES, AREAS)
    newest = sorted(devices, key=created, reverse=True)[:MAX_RECENT]  # The sort keeps the order of equal devices.
    result = {"status": "ok", "devices": [device_row(device, areas) for device in newest]}
    if not any(map(created, devices)):
        result["message"] = "Home Assistant gives no creation time, so this is the order of its list, not the newest."
    return fit(result, "devices")


def name_room(access, args, is_active):
    """Set one device's name, room or both, and answer with what Home Assistant then shows."""
    devices, areas = read_lists(access, DEVICES, AREAS)
    if not any(device.get("id") == args["device_id"] for device in devices):
        raise Refused("Home Assistant has no device with that id. Nothing was sent.")
    wanted = {}
    if "name" in args:
        wanted["name_by_user"] = args["name"].strip()
    if "area" in args:
        room = args["area"].strip().casefold()
        areas = [area for area in areas if isinstance(area.get("area_id"), str) and isinstance(area.get("name"), str)]
        fitting = [area for area in areas if area["name"].strip().casefold() == room]
        if len(fitting) != 1:
            message = (f"{len(fitting)} rooms fit this name." if fitting else "No room fits this name.")
            return fit({"status": "not_sent", "message": message + " Nothing was sent: ask the person which room.",
                        "candidates": area_rows(fitting or areas), "total_matches": len(fitting)}, "candidates")
        wanted["area_id"] = fitting[0]["area_id"]
    ensure_active(is_active)
    try:
        registry(access, {"type": "config/device_registry/update", "device_id": args["device_id"], **wanted})
    except SessionFailed as exc:
        if exc.kind not in ("auth", "failed"):  # The change may have arrived before the session ended.
            raise SessionFailed(exc.kind, "Could not confirm the change. Read the device before retrying.") from None
        raise
    devices, areas = read_lists(
        access, DEVICES, AREAS, failure="The change was accepted, but it could not be read back. Read the device.")
    device = next((device for device in devices if device.get("id") == args["device_id"]), None)
    if device is None:
        return {"status": "unconfirmed", "message": "The change was accepted, but the device is no longer listed."}
    result = {"status": "saved", "device": device_row(device, areas)}
    if any(device.get(field) != value for field, value in wanted.items()):
        result.update(status="unconfirmed",
                      message="The name or room read back differs from the request. Tell the person what was read back.")
    return result


def device_answer(tool, args, get_access, is_active):
    try:
        validate(tool, args)
        ensure_active(is_active)
        access = get_access()
        if not access:
            raise Refused("Home Assistant access is unavailable.")
        if tool == "device":
            return name_room(access, args, is_active)
        return device_read(access, args["operation"])
    except SessionFailed as exc:
        return {"status": exc.status, "kind": exc.kind, "message": str(exc)}
    except Refused as exc:
        return {"status": exc.status, "message": str(exc)}


def answer(tool, args, store, task_id, get_access, redact, is_active=lambda: True):
    if tool in DEVICE_TOOLS:
        return device_answer(tool, args, get_access, is_active)
    try:
        validate(tool, args)
        path = store.task_dir(task_id) / "automation-record.json"
        with RECORD_LOCK:
            ensure_active(is_active)
            if args["operation"] == "made":
                return made(read_record(path))
            access = get_access()
            if not access:
                raise Refused("Home Assistant access is unavailable.")
            if args["operation"] == "get":
                config = get_config(access, args["id"])
                if config is None:
                    raise Refused("Home Assistant has no automation with that id.")
                check_size(config)
                return {"status": "ok", "config": config}
            result = save(access, args, path, read_record(path), redact, is_active)
    except Refused as exc:
        result = {"status": exc.status, "message": str(exc)}
    except (OSError, ValueError, RecursionError, requests.RequestException):
        result = {"status": "failed", "message": "Could not prepare the automation request. Nothing was changed."}
    if len(json.dumps(result).encode()) + 1 > RESPONSE_LIMIT:
        return {"status": "too_large", "message": "The response is too large. Open the Home Assistant editor."}
    return result
