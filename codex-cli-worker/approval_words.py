"""The plain words of a permission card: what a command, a tool call or a file change does, where, and its effect.

approvals.py owns the requests and the answers; this module only describes a record that is already redacted.
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

import hass_mcp

# The server through which Codex reaches the ChatGPT apps; approvals.py says how Codex asks about their tools.
CODEX_APPS_SERVER = "codex_apps"

# The address of an action of this Home Assistant, or its path alone.
_SERVICE_ADDRESS = re.compile(
    r"(?:https?://(?:supervisor/core|(?:homeassistant(?:\.local(?:\.hass\.io)?)?|localhost|127\.0\.0\.1)(?::[0-9]+)?))?"
    r"/api/services/([a-z0-9_]+)/([a-z0-9_]+)(?:\?return_response)?")
_SERVICE_WORDS = {"turn_on": "turns on", "turn_off": "turns off", "toggle": "toggles"}
_RELOADS = {
    ("automation", "reload"): ("Reload the automations.", "Automations read their configuration again; none is run by this step."),
    ("script", "reload"): ("Reload the scripts.", "Scripts read their configuration again; none is run by this step."),
    ("scene", "reload"): ("Reload the scenes.", "Scenes read their configuration again; none is applied by this step."),
    ("homeassistant", "restart"): ("Restart Home Assistant.", "Home Assistant is unavailable for a minute or two."),
}

_FILE_EFFECTS = (
    (re.compile(r"(^|/)automations\.yaml$"), "Your automations change once automations are reloaded."),
    (re.compile(r"(^|/)scripts\.yaml$"), "Your scripts change once scripts are reloaded."),
    (re.compile(r"(^|/)scenes\.yaml$"), "Your scenes change once scenes are reloaded."),
    (re.compile(r"(^|/)\.storage/lovelace"), "A dashboard changes; open it to see the change."),
    (re.compile(r"(^|/)(configuration\.yaml|packages/.+\.ya?ml)$"),
     "Home Assistant's configuration changes; most parts take effect after a reload or a restart."),
    (re.compile(r"\.ya?ml$"), "A configuration file changes; it takes effect when Home Assistant next reads it."),
)

_KIND_WORDS = {"add": "Create", "update": "Change", "delete": "Delete"}
_ENTITY_ID = re.compile(r"(?<![\w.-])[a-z_][a-z0-9_]*\.[a-z0-9_]+\b")

def _entity_ids(text: str) -> list[str]:
    """Return the entity ids a command names, in order, without repeats."""
    return list(dict.fromkeys(_ENTITY_ID.findall(text)))

def _service_confirmation(domain: str, service: str, targets: list[str]) -> dict[str, str]:
    """Plain words for one Home Assistant action on the named targets, or on all it reaches when none is named."""
    if (domain, service) in _RELOADS:
        what, effect = _RELOADS[(domain, service)]
        return {"what": what, "where": "This Home Assistant.", "effect": effect}
    where = ", ".join(targets) if targets else f"every {domain} the action reaches"
    verb = _SERVICE_WORDS.get(service, f"runs {domain}.{service} on")
    if domain == "scene" and service == "turn_on":
        verb = "applies"
    return {"what": f"Run the Home Assistant action {domain}.{service}.",
            "where": (where[0].upper() + where[1:] if where.startswith("every ") else where) + ".",
            "effect": f"This {verb} {where}."}

# The most characters of a command, of a tool's arguments or of a path in the words of a refused step.
STEP_LIMIT = 300
_BREAKS = re.compile(r"(?:[\x00-\x1f\x7f-\x9f\u200b\u200e\u200f\u2028-\u202e\u2060-\u2069\ufeff]\s*)+")

def _one_line(text: str) -> str:
    """The text on one line, cut; line ends, control characters and invisible direction marks become a space."""
    line = _BREAKS.sub(" ", text).strip()
    return line[:STEP_LIMIT] + "…" if len(line) > STEP_LIMIT else line

def _refused_command(command: str) -> str:
    """Name the command in a Markdown code span whose fence is longer than any run of backticks inside it."""
    line = _one_line(command)
    if not line:
        return "Run one command outside the sandbox. Codex did not say which."
    fence = "`" * (max(map(len, re.findall("`+", line)), default=0) + 1)
    pad = " " if "`" in (line[0], line[-1]) else ""
    return f"Run this command outside the sandbox: {fence}{pad}{line}{pad}{fence}."

# Words that a shell only splits and unquotes: no operator, pattern, substitution or line end. A variable may stand in
# double quotes; _plain_call takes it in a header only.
_PLAIN_WORD = (r"""(?:[A-Za-z0-9_@%+=:,./-]|'[^']*'|"(?:[^"\\$`]|\\["\\]|\$(?:[A-Za-z_]|\{[A-Za-z0-9_]+\}))*")+""")
_PLAIN_WORDS = re.compile(rf"{_PLAIN_WORD}(?: +{_PLAIN_WORD})*")
_SHELL = re.compile(r"(?:/(?:usr/)?bin/)?(?:ba|z)?sh")
_CURL = re.compile(r"(?:/usr/bin/)?curl")
_QUIET_OPTION = re.compile(r"-[sSf]+|--silent|--show-error|--fail")
_CALL_HEADER = re.compile(r"(?:authorization|content-type|accept):.*", re.IGNORECASE)

def _split_command(command: str) -> list[str] | None:
    """Split a command of plain words, without the shell that Codex may put around it; None for any other command."""
    for _ in range(2):
        if not command.isprintable():
            return None
        command = command.strip()
        if not command.isprintable() or not _PLAIN_WORDS.fullmatch(command):
            return None
        words = shlex.split(command)
        if len(words) != 3 or not _SHELL.fullmatch(words[0]) or words[1] not in ("-c", "-lc"):
            return words
        command = words[2]
    return None

def _plain_call(command: str) -> tuple[str, str, str] | None:
    """The domain, the service and the data of a command that is one Home Assistant action call and nothing else.

    Only the words of such a call are known here: curl, one address of this Home Assistant, POST, the usual headers,
    one text of data and the quiet options. Any other word gives None, so the card then uses the general words.
    """
    words = _split_command(command)
    if not words or not _CURL.fullmatch(words[0]):
        return None
    rest = iter(words[1:])
    call, data, post = None, None, False
    for word in rest:
        if word in ("-H", "--header"):
            if not _CALL_HEADER.fullmatch(next(rest, "")):
                return None
        elif word in ("-X", "--request"):
            if next(rest, "") != "POST":
                return None
            post = True
        elif word in ("-d", "--data", "--data-raw", "--json"):
            value = next(rest, None)
            # A value that starts with @ names a file, and the card cannot say what that file holds.
            if value is None or data is not None or value.startswith("@") or "$" in value:
                return None
            data = value
        elif address := _SERVICE_ADDRESS.fullmatch(word):
            if call:
                return None
            call = address
        elif word == "-XPOST":
            post = True
        elif not _QUIET_OPTION.fullmatch(word):
            return None
    return (call.group(1), call.group(2), data or "") if call and (post or data is not None) else None

def _call_targets(domain: str, data: str) -> list[str]:
    """Name what the data of a call reaches: the target fields of a JSON object, else the entity ids in the text."""
    try:
        parsed = json.loads(data)
    except (ValueError, RecursionError):
        return _entity_ids(data.lower())
    return _data_targets(domain, parsed) if isinstance(parsed, dict) else []

def _ha_command_confirmation(command: str) -> dict[str, str] | None:
    """Describe one plain Home Assistant CLI command."""
    match _split_command(command):
        case ["ha", "apps", action, slug]:
            return _app_confirmation({"action": action, "slug": slug})
        case ["ha", "core", "restart"]:
            return _service_confirmation("homeassistant", "restart", [])
        case ["ha", "core", "check"]:
            return {"what": "Check the Home Assistant configuration.", "where": "This Home Assistant.",
                    "effect": "Home Assistant checks its configuration without applying changes."}
        case _:
            return None


def _command_confirmation(command: str, cwd: str, network: str, alone: bool, whole: bool) -> dict[str, str]:
    """Plain words for a command: a Home Assistant action when it is one plain call, else the command itself.

    whole is False when a part of the command may be hidden or cut, so nobody can say that it is only that call.
    """
    if whole and (call := _plain_call(command or "")):
        domain, service, data = call
        return _service_confirmation(domain, service, _call_targets(domain, data))
    if whole and (words := _ha_command_confirmation(command)):
        return words
    where = f"In {cwd}" + (f", reaching {network}" if network else "") + "." if cwd else "On this Home Assistant."
    what = _refused_command(command) if alone else "Run one command outside the sandbox, shown below."
    return {"what": what, "where": where,
            "effect": "Only what that command does; it may read files and use the network."}

_SERVICE_NAME = re.compile(r"([a-z0-9_]+)\.([a-z0-9_]+)")

# The id fields a target can hold besides entity_id, and how the card names each of their ids.
_TARGET_WORDS = {"device_id": "of device", "area_id": "in area", "floor_id": "on floor", "label_id": "with label"}

def _target_names(domain: str, target: Any) -> list[str]:
    """Name every id the target holds, so the card says no less than the call reaches.

    Entity ids are named as they are, of any domain; an area, device, floor or label id as "every <domain> in area
    <id>" and so on. A target that is not an object of these fields, each one id or a list of ids, gives no names,
    so the words fall back to every <domain> the action reaches; the JSON on the card still shows it in full.
    """
    if not isinstance(target, dict) or not set(target) <= {"entity_id", *_TARGET_WORDS}:
        return []
    names: list[str] = []
    for key in ("entity_id", *_TARGET_WORDS):
        value = target.get(key, [])
        ids = [value] if isinstance(value, str) else value
        if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            return []
        if key == "entity_id":
            names += [f"every {domain}" if item == "all" else item for item in ids]
        else:
            names += [f"every {domain} {_TARGET_WORDS[key]} {item}" for item in ids]
    return names

# The target fields a Home Assistant action's data can hold at its top level.
_TARGET_FIELDS = ("entity_id", *_TARGET_WORDS)

def _data_targets(domain: str, data: dict[str, Any]) -> list[str]:
    """Name what an action reaches from the target fields at the top level of its data (the REST API's form)."""
    return _target_names(domain, {key: data[key] for key in _TARGET_FIELDS if key in data})

_SERVICE_NAME_PART = re.compile(r"[a-z0-9_]+")
_ENTITY_ACTIONS = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}

# What each dashboard tool of hass-mcp does, in the card's words.
_DASHBOARD_WORDS = {
    "set_dashboard_config": "Replace the whole configuration of a dashboard.",
    "add_card": "Add a card to a dashboard.",
    "update_card": "Replace a card on a dashboard.",
    "remove_card": "Remove a card from a dashboard.",
    "move_card": "Move a card on a dashboard.",
    "add_view": "Add a view to a dashboard.",
    "remove_view": "Remove a view from a dashboard.",
    "update_view": "Change a view of a dashboard.",
    "restore_dashboard": "Restore a dashboard from one of its backups.",
}

def _hass_mcp_confirmation(tool: str, parsed: Any) -> dict[str, str] | None:
    """Plain words for a write tool of the Home Assistant MCP server, or None when the arguments do not fit its form.

    entity_action and call_service_tool are Home Assistant actions and get the same words as home_assistant_call.
    entity_action sends {"entity_id": entity_id, **params} (hass-mcp 0.6.0, app/server.py), so a target inside
    params replaces the entity id, and the card names what params holds.
    """
    arguments = parsed if isinstance(parsed, dict) else {}
    if tool == "restart_ha":
        return _service_confirmation("homeassistant", "restart", [])
    if tool == "entity_action":
        entity_id, params = arguments.get("entity_id"), arguments.get("params") or {}
        service = _ENTITY_ACTIONS.get(arguments.get("action"))
        if not isinstance(entity_id, str) or not _ENTITY_ID.fullmatch(entity_id):
            return None
        if not service or not isinstance(params, dict):
            return None
        domain = entity_id.split(".")[0]
        return _service_confirmation(domain, service, _data_targets(domain, {"entity_id": entity_id, **params}))
    if tool == "call_service_tool":
        domain, service, data = arguments.get("domain"), arguments.get("service"), arguments.get("data") or {}
        if not all(isinstance(name, str) and _SERVICE_NAME_PART.fullmatch(name) for name in (domain, service)):
            return None
        if not isinstance(data, dict):
            return None
        return _service_confirmation(domain, service, _data_targets(domain, data))
    if tool in _DASHBOARD_WORDS:
        url_path = arguments.get("url_path")
        where = f"The dashboard {url_path}." if isinstance(url_path, str) and url_path else "The default dashboard."
        if arguments.get("dry_run") is True:
            effect = "Nothing changes: this is a dry run that only shows what the change would be."
        else:
            effect = "The dashboard changes at once; open it to see the change."
        return {"what": _DASHBOARD_WORDS[tool], "where": where, "effect": effect}
    return None

# What each action of the app tool does (ha_call.py), in the card's words: the verb, and the effect in one sentence.
_APP_WORDS = {
    "install": ("Install", "The Supervisor downloads the app and installs it; the app is not started."),
    "update": ("Update", "The app is replaced by its newest version, and starts again if it was running."),
    "start": ("Start", "The app starts running."),
    "stop": ("Stop", "The app stops running until it is started again."),
    "restart": ("Restart", "The app stops and starts again; it is unavailable for a moment."),
    "uninstall": ("Uninstall", "The app is removed, and its own data and settings go away with it; the store keeps "
                               "its entry, so it can be installed again."),
}
def _app_confirmation(parsed: Any) -> dict[str, str] | None:
    """Plain words for one change of an app (the app tool, ha_call.py), or None when the arguments do not fit its form."""
    action, slug = (parsed.get("action"), parsed.get("slug")) if isinstance(parsed, dict) else (None, None)
    words = _APP_WORDS.get(action) if isinstance(action, str) else None
    if not words or not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9_-]+", slug):
        return None
    return {"what": f"{words[0]} the app {slug}.", "where": "This Home Assistant.", "effect": words[1]}

def _tool_confirmation(tool: str, arguments: str, alone: bool) -> dict[str, str]:
    """Plain words for a tool request: the Home Assistant action or app change it names, else the tool and its arguments."""
    try:
        parsed = json.loads(arguments)
    except ValueError:
        parsed = None
    if tool == "home_assistant_call.app" and (words := _app_confirmation(parsed)):
        return words
    server, _, name = tool.partition(".")
    if server == hass_mcp.SERVER_NAME:
        words = _hass_mcp_confirmation(name, parsed)
        if words:
            if alone and name in _DASHBOARD_WORDS:  # A dashboard tool names no Home Assistant action.
                words["what"] = f"Run the tool {tool} with {_one_line(arguments)}."
            return words
    service = parsed.get("service") if isinstance(parsed, dict) else None
    call = _SERVICE_NAME.fullmatch(service) if isinstance(service, str) else None
    if call:
        # Only the target or the name says what the action reaches; an entity id inside data (a message, say) does not.
        domain = call.group(1)
        label = _one_line(parsed["name"]) if isinstance(parsed.get("name"), str) else ""
        if label and "target" not in parsed and call.groups() not in _RELOADS:  # ha_call.py sends it to one entity or none.
            return {**_service_confirmation(*call.groups(), [f"that {domain}"]), "where": f'The one {domain} named "{label}".'}
        return _service_confirmation(domain, call.group(2), _target_names(domain, parsed.get("target")))
    what = f"Run the tool {tool} with {_one_line(arguments)}." if alone else f"Run the tool {tool}, with the arguments shown below."
    return {"what": what, "where": "This Home Assistant.", "effect": "Only what the tool does with these arguments."}

def _app_tool_confirmation(record: dict[str, Any], alone: bool) -> dict[str, str]:
    """Plain words for a ChatGPT app's tool call: which app and tool, and that it acts outside Home Assistant."""
    app = record.get("app") or "a ChatGPT app"
    tool = record["tool"].partition(".")[2]
    effect = "Only what the app does with these arguments, in that service, outside this Home Assistant."
    if record.get("question"):
        effect = f"Codex asks: {record['question']} " + effect
    what = (f"Run the tool {tool} with {_one_line(record['arguments'])}." if alone
            else f"Let {app} run its tool {tool}, with the arguments shown below.")
    return {"what": what, "where": f"Your {app} account, connected through your ChatGPT sign-in.", "effect": effect}

def _file_effect(paths: list[str]) -> str:
    """The plain effect of changing these files: the most specific one that applies to each, without repeats."""
    effects: list[str] = []
    for path in paths:
        effect = next((text for pattern, text in _FILE_EFFECTS if pattern.search(path)), "The file changes.")
        if effect not in effects:
            effects.append(effect)
    return " ".join(effects)

def _changes_confirmation(changes: list[dict[str, Any]], alone: bool) -> dict[str, str]:
    """Plain words for a file change: create, change or delete, which files, and what that does."""
    present = {str(change.get("kind") or "update") for change in changes}
    verbs = " and ".join(word.lower() for kind, word in _KIND_WORDS.items() if kind in present) or "change"
    paths = list(dict.fromkeys(str(change[key]) for change in changes for key in ("path", "move_path") if change.get(key)))
    count = len(changes)
    what = f"{verbs[0].upper() + verbs[1:]} {count} file{'s' if count != 1 else ''}."
    if alone and paths:
        more = f" and {len(paths) - 3} more" if len(paths) > 3 else ""
        what = f"{what[:-1]}: {', '.join(map(_one_line, paths[:3]))}{more}."
    return {"what": what, "where": (", ".join(paths) + ".") if paths else "Not given.", "effect": _file_effect(paths)}

def confirmation(record: dict[str, Any]) -> dict[str, str]:
    """Describe the redacted action without making or suppressing its approval decision."""
    alone = record.get("status") == "needs_yes"  # The page shows a refused step's words with no command below them.
    if record["kind"] == "command":
        # approvals.py never lets a command with a hidden or cut part be allowed.
        text = _command_confirmation(record["command"], record["cwd"], record.get("network", ""), alone, record["can_allow"])
    elif record["kind"] == "tool" and record["tool"].startswith(CODEX_APPS_SERVER + "."):
        text = _app_tool_confirmation(record, alone)
    elif record["kind"] == "tool":
        text = _tool_confirmation(record["tool"], record["arguments"], alone)
    else:
        text = _changes_confirmation(record["changes"], alone)
    if not record["can_allow"]:
        text["effect"] = "This request cannot be allowed here. " + record["note"]
    return text
