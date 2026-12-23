"""The worker side of the home_assistant_call tool: one Home Assistant action, sent with the worker's own access.

Codex asks the person before each call (the tool is not approved ahead), then its bridge,
ha_call_mcp.py, passes the request here over a private socket with the thread id that Codex put in
the call. A chat and the ChatGPT app's remote control each have their own socket, so the socket
tells the worker which of the two asks. This module, not the bridge, holds the checks:

- on the chat socket, a request that does not name the thread of a running chat sends nothing;
- on the app's socket (RelayCall), a request while remote control does not run sends nothing;
- a malformed request (a service that is not domain.service, an unknown field) sends nothing;
- a request that names the entity ("name") is sent only when the name fits exactly one entity
  of the service's domain (name_match.py); otherwise it sends nothing and lists the candidates.

After a call whose target is only entity ids, the worker reads up to MAX_READBACK of them back,
so Codex needs no second tool call. When the service has one known outcome (light.turn_on gives "on"), the worker
reads again until that state shows, up to READBACK_TIMEOUT_SECONDS; a state that is still moving ("opening",
"arming") ends the wait at once. Every read gets only the time left, so slow reads end the wait on time too. The
last readback of each entity in a chat exchange is kept, and final_answer() gives the exchange's answer: Codex's
words with the readback line after them when the readback confirms them, or the readback line alone when a state
was not confirmed or Codex's words name another state, so the answer never states two different ones.

An action that only answers with data (calendar.get_events, weather.get_forecasts) is refused by Home Assistant
with HTTP 400 unless the request asks for the answer. Home Assistant refuses it before the action runs, so the
worker then sends the same call once more with ?return_response and gives Codex the data, cut at
MAX_RESPONSE_BYTES.

A script, a shell command or a Python script (RESPONSE_DOMAINS) can answer with data and also run without giving it,
so the worker asks for the data at once. Home Assistant refuses that with HTTP 400, also before the action runs, when
the action gives no data (script.turn_on, script.reload); only then is the same call sent once more without the query.

It refuses no service by name: the person's answer to Codex's request is the gate.
"""
from __future__ import annotations

import json
import os
import re
import socketserver
import threading
import time
from pathlib import Path

import requests

import name_match
import tool_threads
from relay_reads import ATTRIBUTES, PRIVATE, fetch_states, password_state

SERVICE_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
TARGET_KEYS = frozenset({"entity_id", "device_id", "area_id", "floor_id", "label_id"})
MAX_REQUEST_BYTES = 65536
MAX_TARGET_IDS = 50
MAX_CHANGED_REPORTED = 50
MAX_READBACK = 5
CALL_TIMEOUT_SECONDS = 60
# How long the readback waits for a service's known outcome, and how often it reads in that time.
READBACK_TIMEOUT_SECONDS = 3.0
READBACK_POLL_INTERVAL_SECONDS = 0.2
# The longest wait to connect for one readback; the whole read is also cut to the time left in the wait.
READBACK_CONNECT_SECONDS = 1.0
# The most entities of one exchange whose last readback is kept for its answer.
MAX_NOTED = 20
CORE_SERVICES_URL = "http://supervisor/core/api/services/"
# The data of an action that answers with data is given to Codex up to this size, as serialized JSON.
MAX_RESPONSE_BYTES = 20000
# Home Assistant's text when a call needs ?return_response (homeassistant/components/api/__init__.py). It answers
# this before the action runs, so the call may be sent again with the query.
RESPONSE_REQUIRED = "requires responses but caller did not ask for responses"
# Domains whose actions may give data without requiring that the caller asks: their calls ask for it first.
RESPONSE_DOMAINS = frozenset({"script", "shell_command", "python_script"})
# Home Assistant's whole message, from the same file, when ?return_response is sent to an action that gives no data.
# It answers this before the action runs too, so the call may be sent again without the query.
RESPONSE_UNSUPPORTED = "Service does not support responses. Remove return_response from request."
# The task name of the ChatGPT app's remote control. A page chat's id never has this form (it starts with a
# date). The app's calls hold while the relay process runs, not for one turn.
RELAY_TASK = "remote-control"

# Domains whose turn_on and turn_off end in "on" and "off". A scene, script or climate turn_on, and a media
# player's turn_off (it may settle in "standby" or "idle"), have no one outcome, so their readback is read once.
ON_OFF_DOMAINS = frozenset({
    "automation", "fan", "humidifier", "input_boolean", "light", "remote", "siren", "switch",
})
OFF_DOMAINS = ON_OFF_DOMAINS | frozenset({"climate", "water_heater"})
SERVICE_OUTCOMES = {
    "lock": {"lock": "locked", "unlock": "unlocked"},
    "cover": {"open_cover": "open", "close_cover": "closed"},
    "valve": {"open_valve": "open", "close_valve": "closed"},
    "alarm_control_panel": {
        "alarm_disarm": "disarmed", "alarm_arm_home": "armed_home", "alarm_arm_away": "armed_away",
        "alarm_arm_night": "armed_night", "alarm_arm_vacation": "armed_vacation",
    },
}
# States of a device still on its way: a motor runs, or an alarm's exit delay counts down. Waiting a few seconds
# cannot see the end, so the readback reports the state as still changing instead of as a mismatch.
MOVING_STATES = frozenset({"opening", "closing", "locking", "unlocking", "arming", "disarming", "pending"})
# The states each domain can show. An answer that names one of them other than the state read back may say
# something else than Home Assistant reports, so the readback replaces it. A domain not listed is not checked.
DOMAIN_STATES = {
    **{domain: frozenset({"on", "off"}) for domain in ON_OFF_DOMAINS},
    "lock": frozenset({"locked", "unlocked", "locking", "unlocking", "jammed", "open", "opening"}),
    "cover": frozenset({"open", "closed", "opening", "closing"}),
    "valve": frozenset({"open", "closed", "opening", "closing"}),
    "alarm_control_panel": frozenset({
        "disarmed", "armed_home", "armed_away", "armed_night", "armed_vacation", "armed_custom_bypass",
        "arming", "disarming", "pending", "triggered",
    }),
    "climate": frozenset({"off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"}),
}


def expected_state(service, body, entity_id):
    """Return the state the entity should show after the service, or None when the service has no one outcome."""
    domain, _, action = service.partition(".")
    if domain == "homeassistant":
        domain = entity_id.partition(".")[0]
    if action == "turn_on" and domain in ON_OFF_DOMAINS:
        return "off" if domain == "light" and dims_to_zero(body) else "on"
    if action == "turn_off" and domain in OFF_DOMAINS:
        return "off"
    if action in SERVICE_OUTCOMES.get(domain, {}):
        return SERVICE_OUTCOMES[domain][action]
    return chosen_option(domain, action, body)


def dims_to_zero(body):
    """Whether a light.turn_on body sets the brightness to zero, which Home Assistant treats as off."""
    return any(body.get(key) == 0 for key in ("brightness", "brightness_pct")) if isinstance(body, dict) else False


def chosen_option(domain, action, body):
    """Return the mode or option a climate.set_hvac_mode or select_option body names, or None."""
    if not isinstance(body, dict):
        return None
    if domain == "climate" and action == "set_hvac_mode":
        value = body.get("hvac_mode")
    elif domain in {"select", "input_select"} and action == "select_option":
        value = body.get("option")
    else:
        return None
    return value if isinstance(value, str) and value else None


def readback_outcome(row, expected):
    """Name what one readback row shows: confirmed, changing, mismatch, unread, or read (no expected state)."""
    if "error" in row:
        return "unread"
    if expected is None:
        return "read"
    if row["state"] == expected:
        return "confirmed"
    return "changing" if row["state"] in MOVING_STATES else "mismatch"


def readback_warning(rows, expected):
    """Return a message for Codex when a readback did not confirm the requested state, else None."""
    problems = []
    for row in rows:
        want = expected.get(row["entity_id"])
        outcome = readback_outcome(row, want)
        if outcome == "unread":
            problems.append(f"{row['entity_id']} could not be read back")
        elif outcome == "changing":
            problems.append(f"{row['entity_id']} is {row['state']} (still changing toward {want})")
        elif outcome == "mismatch":
            problems.append(f"{row['entity_id']} is {row['state']} (requested {want})")
    if not problems:
        return None
    return (f"The readback within {READBACK_TIMEOUT_SECONDS:g} s did not confirm the requested state: "
            + "; ".join(problems) + ". Tell the user the state that was read back.")


def note_entry(row, expected):
    """Return the words for one entity in the readback line of an answer."""
    attributes = row.get("attributes") or {}
    name = attributes.get("friendly_name")
    label = f"{name} ({row['entity_id']})" if isinstance(name, str) and name.strip() else row["entity_id"]
    outcome = readback_outcome(row, expected)
    if outcome == "unread":
        return f"{label} could not be read back"
    if outcome == "changing":
        return f"{label} is {row['state']}, still changing toward {expected}"
    if outcome == "mismatch":
        return f"{label} is {row['state']}, not {expected} as requested"
    return f"{label} is {row['state']}"


def readback_line(entries):
    """Return the line that states each entity's last readback, from (row, expected state) pairs, or ""."""
    if not entries:
        return ""
    return "Readback: " + "; ".join(note_entry(row, expected) for row, expected in entries) + "."


def state_words(state):
    """Return a pattern for a state as a whole word: "armed_away" also matches "armed away"."""
    return r"(?<![\w-])" + r"[ _]".join(map(re.escape, state.split("_"))) + r"(?![\w-])"


# A word that turns the state after it into its opposite: "not on", "isn't on", "did not turn on", "failed to open".
NEGATION = r"(?:\b(?:not|never|no longer|cannot|failed to|unable to)\b|n['\u2019]t\b)"
# Up to two words may stand between the negation and the state ("not turned on", "didn't turn on"), within one
# sentence.
NEGATED_GAP = r"(?:[^\w.;!?]+[\w'\u2019-]+){0,2}?[^\w.;!?]+"


def contradicts_readback(summary, row):
    """Whether the answer names a state of the entity's domain other than the one read back, or denies that one.

    The check errs toward a match: "on" as a word in any sentence counts, and so does "not" up to two words before
    the read-back state. A match only costs Codex's words, never the truth of the answer.
    """
    states = DOMAIN_STATES.get(row["entity_id"].partition(".")[0], frozenset()) - {row["state"]}
    if any(re.search(state_words(state), summary, re.IGNORECASE) for state in states):
        return True
    return re.search(NEGATION + NEGATED_GAP + state_words(row["state"]), summary, re.IGNORECASE) is not None


def answer_with_readback(summary, entries):
    """Return the exchange's answer for its readbacks, given as (row, expected state) pairs.

    When every readback confirms the request (or had none to confirm) and the answer neither names another state of
    the entity nor denies the one read back, the answer is kept and the readback line follows it. Otherwise the
    readback line replaces the answer, so the answer never states one state and the readback another.
    """
    line = readback_line(entries)
    if not line:
        return summary
    text = (summary or "").strip()
    for row, expected in entries:
        if readback_outcome(row, expected) not in {"confirmed", "read"} or contradicts_readback(text, row):
            return line
    return f"{text}\n\n{line}" if text else line


class CallRefused(ValueError):
    """A request the worker will not send to Home Assistant; the message says why, for Codex."""


class NotSent(Exception):
    """A request by name that fits no entity, or more than one: nothing is sent, and the answer lists the candidates."""

    def __init__(self, answer):
        """Keep the answer for Codex; its message is the exception's text."""
        super().__init__(answer["message"])
        self.answer = answer


def parse_target(target):
    """Return the target as a dict of id lists, or raise CallRefused if it holds anything but known id fields."""
    if target is None:
        return {}
    if not isinstance(target, dict):
        raise CallRefused("target must be an object")
    unknown = set(target) - TARGET_KEYS
    if unknown:
        raise CallRefused("target accepts only " + ", ".join(sorted(TARGET_KEYS)))
    parsed = {}
    for key, value in target.items():
        ids = [value] if isinstance(value, str) else value
        if not isinstance(ids, list) or not ids or len(ids) > MAX_TARGET_IDS:
            raise CallRefused(f"target {key} must be one id or a list of 1 to {MAX_TARGET_IDS} ids")
        if not all(isinstance(item, str) and item and len(item) <= 255 for item in ids):
            raise CallRefused(f"target {key} must hold text ids")
        parsed[key] = ids if isinstance(value, list) else value
    return parsed


def parse_request(arguments):
    """Check the tool's arguments and return (service, body); raise CallRefused for a request not to send.

    The body is what Home Assistant receives: the data, with the target's id fields beside it.
    """
    if not isinstance(arguments, dict):
        raise CallRefused("expected an object with service, target and data")
    unknown = set(arguments) - {"service", "target", "data"}
    if unknown:
        raise CallRefused("unsupported field: " + ", ".join(sorted(unknown)))
    service = arguments.get("service")
    if not isinstance(service, str) or not SERVICE_RE.fullmatch(service):
        raise CallRefused("service must be domain.service, for example light.turn_off")
    target = parse_target(arguments.get("target"))
    data = arguments.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise CallRefused("data must be an object")
    overlap = TARGET_KEYS & set(data)
    if overlap:
        raise CallRefused("put " + ", ".join(sorted(overlap)) + " in target, not in data")
    return service, {**data, **target}


def needs_response(response):
    """Whether Home Assistant refused the call only because the action answers with data and the request did not ask."""
    return response.status_code == 400 and RESPONSE_REQUIRED in (response.text or "")


def refuses_response(response):
    """Whether Home Assistant refused the call only because the request asked for data and the action gives none.

    The message must be the whole answer: an error from inside a script that ran is also a 400 with a message.
    """
    try:
        return response.status_code == 400 and response.json() == {"message": RESPONSE_UNSUPPORTED}
    except ValueError:
        return False


def response_data(data):
    """Return the fields that give Codex an action's data: whole when small, else a cut text and a note."""
    serialized = json.dumps(data)
    if len(serialized) <= MAX_RESPONSE_BYTES:
        return {"response": data}
    cut = serialized[:MAX_RESPONSE_BYTES]
    # The cut text travels as a JSON string, whose quotes and backslashes are escaped; keep that within the limit too.
    while len(json.dumps(cut)) > MAX_RESPONSE_BYTES:
        cut = cut[:MAX_RESPONSE_BYTES - (len(json.dumps(cut)) - len(cut))]
    return {"response": cut, "response_cut": True,
            "response_note": (f"The response was {len(serialized)} bytes and was cut at {len(cut)} bytes, so it is "
                              "incomplete and not valid JSON. Ask for less, for example a shorter period.")}


def changed_entities(answer):
    """Return the entity ids of the states Home Assistant reports as changed, at most MAX_CHANGED_REPORTED."""
    if not isinstance(answer, list):
        return []
    ids = [item.get("entity_id") for item in answer if isinstance(item, dict)]
    return [entity for entity in ids if isinstance(entity, str)][:MAX_CHANGED_REPORTED]


class HomeAssistantCall:
    """Answer the chat socket: send a call of a chat's running exchange to Home Assistant."""

    def __init__(self, store, ha_token):
        """Keep the chat store, and ha_token, which returns the worker's Home Assistant token or an empty string."""
        self.store = store
        self.ha_token = ha_token
        self.begun = set()
        # task id -> {entity id: (last readback row, expected state)} for the running exchange.
        self.noted = {}
        self.lock = threading.Lock()

    def begin(self, task_id):
        """Allow calls for the task's running exchange; run_task calls this for every exchange, a scheduled run's included."""
        with self.lock:
            self.begun.add(task_id)
            self.noted[task_id] = {}

    def end(self, task_id):
        """End the task's calls, so a later request for it sends nothing."""
        with self.lock:
            self.begun.discard(task_id)
            self.noted.pop(task_id, None)

    def remember(self, task_id, rows, expected):
        """Keep each row as the entity's last readback in the exchange; a later call on it replaces the earlier one."""
        with self.lock:
            noted = self.noted.get(task_id)
            if noted is None:
                return  # Not a chat exchange (the app's relay), or it has ended.
            for row in rows:
                noted.pop(row["entity_id"], None)
                noted[row["entity_id"]] = (row, expected.get(row["entity_id"]))
            while len(noted) > MAX_NOTED:
                noted.pop(next(iter(noted)))

    def noted_entries(self, task_id):
        """Return the exchange's last readback of each entity it changed, as (row, expected state) pairs."""
        with self.lock:
            return list((self.noted.get(task_id) or {}).values())

    def readback_note(self, task_id):
        """Return the line that states each changed entity's last readback in the exchange, or "" when none."""
        return readback_line(self.noted_entries(task_id))

    def final_answer(self, task_id, summary):
        """Return the exchange's answer with its readbacks (answer_with_readback); unchanged when it has none."""
        return answer_with_readback(summary, self.noted_entries(task_id))

    def task_for(self, payload):
        """Return the chat task that may send this request, or None.

        The request names its chat by the thread id that Codex wrote into the call: that chat needs a running
        exchange that is not canceled (begin ran for it and end did not). Who started the exchange, a person or
        a schedule, makes no difference here: Codex's question before the call is the gate, and it waits in the
        chat for a person. No request on this socket is the app's, whatever it holds.
        """
        task_id = tool_threads.CHATS.task_for(payload.get("thread_id"))
        with self.lock:
            begun = task_id is not None and task_id in self.begun
        if not begun:
            return None
        if self.store.cancellation_requested(task_id):
            return None
        with self.store.lock:
            if self.store.tasks.get(task_id, {}).get("status") != "running":
                return None
        return task_id

    def dispatch(self, payload):
        """Answer one request from the bridge: refuse it, or send it and report what Home Assistant said."""
        if not isinstance(payload, dict):
            return {"status": "unavailable", "message": "Invalid call request"}
        task_id = self.task_for(payload)
        if task_id is None:
            return {"status": "unavailable", "message": "No running exchange: nothing was sent"}
        arguments = payload.get("arguments")
        try:
            if isinstance(arguments, dict) and "name" in arguments:
                arguments = self.target_by_name(arguments)
            service, body = parse_request(arguments)
        except NotSent as not_sent:
            return not_sent.answer
        except CallRefused as refusal:
            return {"status": "refused", "message": str(refusal)}
        result = self.send(service, body)
        target = arguments.get("target") or {}
        if result["status"] == "ok" and set(target) == {"entity_id"}:
            self.add_readback(task_id, result, service, body, target["entity_id"])
        return result

    def add_readback(self, task_id, result, service, body, target_ids):
        """Read the targets back into the result, warn Codex when the requested state did not show, and keep it."""
        ids = ([target_ids] if isinstance(target_ids, str) else target_ids)[:MAX_READBACK]
        expected = {entity_id: state for entity_id in ids
                    if (state := expected_state(service, body, entity_id)) is not None}
        rows = self.read_back(ids, expected, task_id)
        result["readback"] = rows
        warning = readback_warning(rows, expected)
        if warning:
            result["message"] = warning
        self.remember(task_id, rows, expected)

    def target_by_name(self, arguments):
        """Return the arguments with the named entity as the target, or raise NotSent when no one entity fits.

        The service and data are checked first, so a malformed request is refused before Home Assistant is read.
        """
        rest = {key: value for key, value in arguments.items() if key != "name"}
        if "target" in rest:
            raise CallRefused("give a name or a target, not both")
        service, _ = parse_request(rest)
        token = self.ha_token()
        if not token:
            raise CallRefused("Home Assistant authentication is unavailable")
        try:
            states = fetch_states("/states", token)
        except (ValueError, requests.RequestException) as exc:  # relay_reads.ReadError is a ValueError
            raise CallRefused(f"Could not read the entity list ({type(exc).__name__}). Nothing was sent.") from None
        if not isinstance(states, list):
            raise CallRefused("Home Assistant returned an invalid entity list. Nothing was sent.")
        try:
            found = name_match.resolve(states, arguments["name"], service)
        except ValueError as exc:
            raise CallRefused(str(exc)) from None
        if "entity_id" in found:
            return {**rest, "target": {"entity_id": found["entity_id"]}}
        count = found["total"]
        if count:
            message = (f"{count} entities fit this name. Nothing was sent: ask the person which one, "
                       "then call again with target.entity_id.")
        else:
            message = f"No {service.split('.', 1)[0]} entity fits this name. Nothing was sent."
        raise NotSent({"status": "not_sent", "message": message, "candidates": found["candidates"],
                       "total_matches": count})

    def read_back(self, entity_ids, expected=None, task_id=None):
        """Return the new state and the common attributes of up to MAX_READBACK target entities.

        An entity with an expected state is read again, every READBACK_POLL_INTERVAL_SECONDS up to
        READBACK_TIMEOUT_SECONDS, until it shows that state or a state still on its way; a failed read is tried
        again in that time too, since Home Assistant may answer the next one. The wait ends early when the
        exchange is canceled. Each read gets only the time left, and no read starts after the wait ends: an entity
        not read by then is reported as not read back. Credential-like and password-mode entities are left out, as
        they are for every read.
        """
        expected = expected or {}
        token = self.ha_token()
        ids = ([entity_ids] if isinstance(entity_ids, str) else entity_ids)[:MAX_READBACK]
        rows = {}
        deadline = time.monotonic() + READBACK_TIMEOUT_SECONDS
        pending = ids
        while True:
            for entity_id in pending:
                left = deadline - time.monotonic()
                if left > 0:
                    rows[entity_id] = self.read_entity(entity_id, token, left)
                elif entity_id not in rows:
                    rows[entity_id] = {"entity_id": entity_id, "error": "not read back in time"}
            pending = [entity_id for entity_id in pending if rows[entity_id] is not None
                       and readback_outcome(rows[entity_id], expected.get(entity_id)) in {"mismatch", "unread"}]
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0 or self.canceled(task_id):
                break
            time.sleep(min(READBACK_POLL_INTERVAL_SECONDS, remaining))
        return [rows[entity_id] for entity_id in ids if rows.get(entity_id) is not None]

    def canceled(self, task_id):
        """Whether the exchange that made the call was canceled, which ends the readback's wait."""
        return task_id is not None and task_id != RELAY_TASK and self.store.cancellation_requested(task_id)

    @staticmethod
    def read_entity(entity_id, token, seconds):
        """Return one entity's readback row, read within seconds, or None for a credential-like or password-mode entity."""
        if PRIVATE.search(entity_id.split(".", 1)[-1]):
            return None
        try:
            row = fetch_states(f"/states/{entity_id}", token,
                               timeout=(min(READBACK_CONNECT_SECONDS, seconds), seconds))
        except (ValueError, requests.RequestException) as exc:
            return {"entity_id": entity_id, "error": f"read back failed ({type(exc).__name__})"}
        if not isinstance(row, dict) or password_state(row):
            return None
        attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
        return {"entity_id": entity_id, "state": str(row.get("state"))[:120],
                "attributes": {key: attributes[key] for key in sorted(ATTRIBUTES & set(attributes))}}

    def send(self, service, body):
        """Send one service call to Home Assistant and return the result for Codex.

        The call is sent once, with ?return_response for a domain in RESPONSE_DOMAINS and without it for any other.
        Only when Home Assistant refuses it because the action needs that query, or does not support it (it refuses
        before the action runs), is the same call sent once more, the other way.
        """
        token = self.ha_token()
        if not token:
            return {"status": "failed", "message": "Home Assistant authentication is unavailable"}
        domain, name = service.split(".", 1)
        url = CORE_SERVICES_URL + f"{domain}/{name}"
        with_response = domain in RESPONSE_DOMAINS

        def post():
            """Send the call, with the query when with_response is set."""
            return requests.post(url + ("?return_response" if with_response else ""), json=body,
                                 headers={"Authorization": f"Bearer {token}"},
                                 timeout=CALL_TIMEOUT_SECONDS, allow_redirects=False)

        try:
            response = post()
            if refuses_response(response) if with_response else needs_response(response):
                with_response = not with_response
                response = post()
        except requests.RequestException as exc:
            # The request may have reached Home Assistant; it is not sent again.
            return {"status": "failed", "message": f"No answer from Home Assistant ({type(exc).__name__})"}
        if response.status_code != 200:
            return {"status": "failed", "http_status": response.status_code,
                    "message": response.text[:500] or f"Home Assistant returned HTTP {response.status_code}"}
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not with_response:
            return {"status": "ok", "service": service, "changed": changed_entities(answer)}
        # With ?return_response Home Assistant answers {"changed_states": [...], "service_response": {...}}.
        if isinstance(answer, dict) and ("changed_states" in answer or "service_response" in answer):
            changed, data = changed_entities(answer.get("changed_states")), answer.get("service_response")
        else:
            changed, data = changed_entities(answer), answer
        return {"status": "ok", "service": service, "changed": changed, **response_data(data)}

    def serve(self, path):
        """Start a Unix socket server at path, readable by the worker's user only, that answers call requests.

        A command in a Codex sandbox cannot connect to it (tests/test_sandbox_sockets.py); only a tool bridge
        that Codex starts outside the sandbox, or a command a person or Codex's reviewer let out of it, can.
        """
        engine = self

        class Handler(socketserver.StreamRequestHandler):
            """Answer one newline-terminated JSON request per connection."""

            def handle(self):
                """Read one bounded request, dispatch it and write the result as one JSON line."""
                self.request.settimeout(CALL_TIMEOUT_SECONDS + 10)
                try:
                    raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
                    if len(raw) > MAX_REQUEST_BYTES:
                        raise ValueError("Request too large")
                    result = engine.dispatch(json.loads(raw))
                except (OSError, ValueError):
                    result = {"status": "unavailable", "message": "Invalid call request"}
                try:
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass  # The bridge may have gone with a cancelled turn.

        Path(path).unlink(missing_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class RelayCall(HomeAssistantCall):
    """Answer the ChatGPT app's own socket: a request on it is remote control's, and holds while the relay runs.

    The socket, not a key, says that the request is the app's: only the relay's bridge gets this
    socket's path (server.relay_env), and a page chat's bridge uses the chat socket. The app has no chat on the
    page; Codex in the relay asks the person in the app before each call.
    """

    def __init__(self, store, ha_token, relay_running):
        """Keep the store and the token as the chat tool does, and relay_running, which says whether the
        remote-control process runs now."""
        super().__init__(store, ha_token)
        self.relay_running = relay_running

    def task_for(self, payload):
        """Return RELAY_TASK while the relay runs and is not stopping, else None; the request's thread id is not read."""
        return RELAY_TASK if self.relay_running() else None
