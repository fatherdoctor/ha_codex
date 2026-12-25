"""Save and read editor automations using the worker's Home Assistant access."""
import copy
import json
import re
import threading
import time

import requests

import ha_client
from ha_setup_mcp import PROMPT_TOOLS, RESPONSE_LIMIT
from relay_reads import fetch_states
from task_store import atomic_json_write

CONFIG_LIMIT = 20_000
RECORD_LOCK = threading.Lock()
LAST_ID = 0  # the newest id that `prepare` gave out; its caller holds RECORD_LOCK
TURN_OFF = "To turn it off, use automation.turn_off through home_assistant_call.call."
ID = re.compile(r"[A-Za-z0-9_]+")
ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


class Refused(ValueError):
    """A request that cannot be sent to the editor."""

    status = "refused"


class TooLarge(Refused):
    status = "too_large"


class Unavailable(Refused):
    status = "unavailable"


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
    operation = args.get("operation")
    if tool in PROMPT_TOOLS and operation == "save":
        required = {"operation", "title", "sentence", "request", "config"}
        optional = {"id"}
        if not isinstance(args.get("config"), dict):
            raise Refused("Give the automation configuration as an object.")
        if set(args["config"]) - {"triggers", "conditions", "actions", "mode"}:
            raise Refused("The configuration has an unknown field.")
        check_size(args["config"])
    elif tool in PROMPT_TOOLS and operation == "restore":
        required, optional = {"operation", "id", "title"}, set()
    elif tool not in PROMPT_TOOLS and operation in ("get", "made"):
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


def editor(access, method, automation_id, config=None):
    path = f"config/automation/config/{automation_id}"
    return ha_client.rest(access, method, path, config, timeout=10, allow_redirects=False)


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


def made(record):
    entries = sorted(record.values(), key=lambda entry: entry["saved_at"], reverse=True)
    result = {"status": "ok", "automations": [
        {**{key: entry[key] for key in ("id", "title", "saved_at", "made_here", "confirmed")},
         "has_earlier_version": bool(entry["versions"])} for entry in entries[:50]
    ]}
    while len(json.dumps(result).encode()) + 1 > RESPONSE_LIMIT:
        result["automations"].pop()
        result["truncated"] = True
    return result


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


def answer(tool, args, store, task_id, get_access, redact, is_active=lambda: True):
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
