"""State readback and service response helpers for Home Assistant calls."""

import json
import re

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

MAX_CHANGED_REPORTED = 50
# How long the readback waits for a service's known outcome.
READBACK_TIMEOUT_SECONDS = 3.0
# The longest text of one field of an app in an answer.
MAX_APP_FIELD_CHARS = 500
# The logs give their last bytes, up to this many.
MAX_LOG_BYTES = 20000
# The list and the logs, as serialized JSON, stay below this, so the whole answer fits the bridge's 64 KiB line.
MAX_APP_ANSWER_BYTES = 48000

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
# something else than Home Assistant reports, so the readback comes first. A domain not listed is not checked.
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
    the read-back state. A match only puts the readback line before Codex's words; it removes none of them.
    """
    states = DOMAIN_STATES.get(row["entity_id"].partition(".")[0], frozenset()) - {row["state"]}
    if any(re.search(state_words(state), summary, re.IGNORECASE) for state in states):
        return True
    return re.search(NEGATION + NEGATED_GAP + state_words(row["state"]), summary, re.IGNORECASE) is not None


def answer_with_readback(summary, entries):
    """Return the exchange's answer for its readbacks, given as (row, expected state) pairs.

    Codex's words are always kept. When every readback confirms the request (or had none to confirm) and the words
    neither name another state of the entity nor deny the one read back, the readback line follows them. Otherwise
    the two may disagree, and the readback line comes first.
    """
    line = readback_line(entries)
    if not line:
        return summary
    text = (summary or "").strip()
    if not text:
        return line
    for row, expected in entries:
        if readback_outcome(row, expected) not in {"confirmed", "read"} or contradicts_readback(text, row):
            return f"{line}\n\n{text}"
    return f"{text}\n\n{line}"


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


class AppAnswered(Exception):
    """A request to the Supervisor that gave no usable answer; it holds the answer for Codex."""

    def __init__(self, answer):
        """Keep the answer for Codex; its message is the exception's text."""
        super().__init__(answer["message"])
        self.answer = answer


def supervisor_data(response):
    """Return the data object of a Supervisor answer, or raise AppAnswered when it has none."""
    try:
        answer = response.json()
    except ValueError:
        answer = None
    data = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, dict):
        raise AppAnswered({"status": "failed", "message": "The Supervisor returned an invalid answer"})
    return data


def app_fields(app, names):
    """Return the named fields of one app: a text cut at MAX_APP_FIELD_CHARS, a number, true, false or null."""
    return {name: value if value is None or isinstance(value, (bool, int, float))
            else str(value)[:MAX_APP_FIELD_CHARS] for name in names for value in (app.get(name),)}


def log_tail(raw):
    """Return (text, cut): the last MAX_LOG_BYTES of the log, shortened from its start until its JSON form fits."""
    cut = len(raw) > MAX_LOG_BYTES
    text = raw[-MAX_LOG_BYTES:].decode("utf-8", "replace")
    # Quotes, line ends and color codes grow in a JSON string; the answer must still fit the bridge's line.
    while len(json.dumps(text)) > MAX_APP_ANSWER_BYTES:
        text, cut = text[len(text) // 8 + 1:], True
    return text, cut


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
