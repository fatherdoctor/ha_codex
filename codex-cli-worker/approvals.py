"""Bridge Codex app-server turns to explicit, single-action user approvals.

The worker owns the process and authentication. This adapter owns JSON-RPC correlation and live requests; only redacted
display records leave it. Approval responses never install command rules. The one wider answer is "Allow for this chat",
which sends Codex's own session decision (acceptForSession) for a command or file change; Codex keeps it in memory for
the loaded thread only.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import threading
import time
import uuid
from typing import Any, Callable, TextIO
from urllib.parse import urlsplit

import hass_mcp

APPROVAL_GONE = "This permission request is no longer waiting for an answer."
DISPLAY_LIMIT = 32000
REQUEST_LIMIT = 50
# A plan update with more entries than this is ignored: nobody reads a plan that long.
PLAN_STEP_LIMIT = 50
# What starts the turn of a message (None) or of one of Codex's own commands, and the item that holds a command's answer.
COMPACT_REQUEST = "thread/compact/start"
COMMANDS = {None: ("turn/start", ""), "compact": (COMPACT_REQUEST, "contextCompaction"),
            "review": ("review/start", "exitedReviewMode")}
COMPACT_ANSWER = "This chat is shorter now. Codex goes on with a summary of what came before."
COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"
TOOL_APPROVAL = "mcpServer/elicitation/request"
# While this is off, each question that a tool server asks itself is declined. The page cannot draw the record yet.
QUESTION_CARDS = False
QUESTION_FIELD_LIMIT = 12
QUESTION_OPTION_LIMIT = 50
QUESTION_LINK_LIMIT = 2000
# The answers the page can send. "allow_chat" is the page's word, never a protocol value: the worker alone maps it to
# Codex's acceptForSession (decision_result), and only for a request that offers it (can_allow_chat). "answer" is for
# a tool's question only, which takes no "allow".
DECISIONS = frozenset({"allow", "allow_chat", "answer", "deny"})
# Codex's session decision for a command or a file change (app-server-protocol v2/item.rs at rust-v0.166.0). Codex
# then runs the same command in the same folder, or changes the same files, without a new question while the thread
# stays loaded (core tools/sandboxing.rs, with_cached_approval). The cache is in memory: a new process or a thread
# that unloads and resumes starts empty.
SESSION_DECISION = "acceptForSession"

# The (server, tool) pairs whose action requests get a page card: the two tools of home_assistant_call that change
# something (call, and app for the apps of this Home Assistant), and the write tools of the bundled Home Assistant MCP
# server (hass_mcp.py), which Codex asks about before each call. The tools of the ChatGPT apps get a card too
# (app_tool_request). Codex's question about any other server or tool is still declined (_elicitation_refusal).
TOOL_CARDS = frozenset({("home_assistant_call", "call"), ("home_assistant_call", "app"),
                        *((hass_mcp.SERVER_NAME, tool) for tool in hass_mcp.WRITE_TOOLS)})

# Codex 0.166.0 asks before a tool call with a form whose _meta has codex_approval_kind "mcp_tool_call" and the full
# arguments in tool_params. The tool name is only in its message, which for a tool outside the ChatGPT apps is always
# this sentence (codex-rs/core/src/mcp_tool_call.rs, build_mcp_tool_approval_fallback_message).
_TOOL_QUESTION = re.compile(r'Allow the ([A-Za-z0-9_-]{1,64}) MCP server to run tool "([A-Za-z0-9_-]{1,64})"\?')

_SERVER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

# The server through which Codex reaches the ChatGPT apps (GitHub, Calendar and others connected to the ChatGPT
# account). Codex asks before an app tool call in the same form, but its message is either "Allow <app> to run tool
# "<tool>"?" or a sentence that OpenAI writes for that tool, such as "Allow GitHub to add a comment to a pull
# request?" (codex-rs/core/src/mcp_tool_approval_templates.rs at rust-v0.166.0). So the tool is named from the
# message when it has the first form, else from the tool title in _meta.
CODEX_APPS_SERVER = "codex_apps"
_APP_TOOL_QUESTION = re.compile(r'Allow .{1,64} to run tool "([A-Za-z0-9_.-]{1,128})"\?')
# An app or tool title is shown only when it is a short plain name; anything else reads as the generic word.
_PLAIN_TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()-]{0,63}")
# The log line names a tool in the characters of the first-form tool name only, so a title with spaces and a period
# cannot add a second sentence to the line.
_NOT_LOG_NAME = re.compile(r"[^A-Za-z0-9_.-]")

def _elicitation_refusal(params: dict[str, Any]) -> str:
    """Name the tool server, when it has a plain name, in the refusal shown in the chat."""
    name = params.get("serverName")
    source = f"The {name} tool" if isinstance(name, str) and _SERVER_NAME.fullmatch(name) else "A tool"
    return f"{source} asked a question this page cannot show, so it was declined and nothing was changed."

def decision_result(kind: str, decision: str) -> dict[str, Any]:
    """The reply Codex reads for a request of this kind: a tool's form, or a command's or file change's decision."""
    if kind == "tool":
        if decision == "allow_chat":
            raise ValueError("A tool request has no answer for this chat.")
        # Accept with no remember option is one approval; Codex asks again before the next call.
        return {"action": "accept" if decision == "allow" else "decline", "content": None, "_meta": None}
    return {"decision": {"allow": "accept", "allow_chat": SESSION_DECISION}.get(decision, "decline")}

def _is_tool_question(params: dict[str, Any]) -> bool:
    """True when this is Codex's own form before a tool call, not a question that a tool server asks."""
    meta = params.get("_meta")
    return params.get("mode") == "form" and isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call"

def plain_title(value: Any) -> str:
    """The value when it is a short plain name, else an empty string."""
    text = value.strip() if isinstance(value, str) else ""
    return text if _PLAIN_TITLE.fullmatch(text) else ""

def tool_request(params: dict[str, Any]) -> tuple[str, str] | None:
    """Return (server, tool) when this is Codex's own request to run a tool that has a page card, else None."""
    if not _is_tool_question(params):
        return None
    question = _TOOL_QUESTION.fullmatch(str(params.get("message") or ""))
    server = params.get("serverName")
    if not question or question.group(1) != server or (server, question.group(2)) not in TOOL_CARDS:
        return None
    return server, question.group(2)

def app_tool_request(params: dict[str, Any]) -> tuple[str, str] | None:
    """Return (codex_apps, tool) when this is Codex's request to run a tool of a ChatGPT app, else None."""
    if params.get("serverName") != CODEX_APPS_SERVER or not _is_tool_question(params):
        return None
    question = _APP_TOOL_QUESTION.fullmatch(str(params.get("message") or ""))
    if question:
        return CODEX_APPS_SERVER, question.group(1)
    return CODEX_APPS_SERVER, plain_title(params["_meta"].get("tool_title")) or "tool"

def _looks_like_codex_form(params: dict[str, Any]) -> bool:
    """True when Codex itself may have made this form: an accept could then allow something the card cannot name."""
    meta = params.get("_meta")
    if meta is not None and (not isinstance(meta, dict) or "codex_approval_kind" in meta or "tool_params" in meta):
        return True
    text = " ".join(str(params.get("message") or "").split())
    return bool(_TOOL_QUESTION.search(text) or _APP_TOOL_QUESTION.search(text))

def _is_number(value: Any) -> bool:
    """True for a number that Codex can read: no yes or no, no infinity, nothing larger than a float holds."""
    return type(value) in (int, float) and abs(value) <= sys.float_info.max

def _value_problem(field: dict[str, Any], value: Any) -> str:
    """Say why the value does not fit the field, or return an empty string. Defaults and answers use the same rules."""
    kind, size, unit = field["type"], value, ""
    if kind == "boolean":
        return "" if type(value) is bool else "must be yes or no"
    if kind in ("number", "integer"):
        if not _is_number(value) or (kind == "integer" and type(value) is not int):
            return "must be a whole number" if kind == "integer" else "must be a number"
    elif not isinstance(value, str):
        return "must be text"
    elif kind == "choice":
        return "" if any(value == option["value"] for option in field["options"]) else "must be one of the choices"
    else:
        size, unit = len(value), " characters long"
    if field["low"] is not None and size < field["low"]:
        return f"must be at least {field['low']}{unit}"
    if field["high"] is not None and size > field["high"]:
        return f"must be at most {field['high']}{unit}"
    return ""

def _question_options(schema: dict[str, Any]) -> list[dict[str, str]]:
    """Read the options of a choice in one of its three forms; raise ValueError when they are not plain text."""
    if "oneOf" in schema:
        titled = schema["oneOf"]
        if not isinstance(titled, list) or not all(isinstance(item, dict) and set(item) == {"const", "title"} for item in titled):
            raise ValueError("unsupported options")
        values, labels = [item["const"] for item in titled], [item["title"] for item in titled]
    else:
        values = schema["enum"]
        labels = values if schema.get("enumNames") is None else schema["enumNames"]
    if (not isinstance(values, list) or not isinstance(labels, list) or len(values) != len(labels)
            or not 1 <= len(values) <= QUESTION_OPTION_LIMIT or not all(isinstance(text, str) for text in values + labels)
            or len(set(values)) != len(values)):
        raise ValueError("unsupported options")
    return [{"value": value, "label": label} for value, label in zip(values, labels)]

def _question_field(name: str, schema: Any, required: bool) -> dict[str, Any]:
    """Read one field with its limits (low, high); raise ValueError for a type or constraint that is not enforced here."""
    kind = schema.get("type") if isinstance(schema, dict) else None
    options: list[dict[str, str]] = []
    limits: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    if kind == "string" and ("enum" in schema or "oneOf" in schema):
        kind, options = "choice", _question_options(schema)
        extra = ("oneOf",) if "oneOf" in schema else ("enum", "enumNames")
    elif kind == "string":
        kind, limits = "text", ("minLength", "maxLength")
    elif kind in ("number", "integer"):
        limits = ("minimum", "maximum")
    elif kind != "boolean":
        raise ValueError("unsupported field type")
    if not name.strip() or not set(schema) <= {"type", "title", "description", "default", *limits, *extra}:
        raise ValueError("unsupported field")
    low, high = (schema.get(key) for key in limits) if limits else (None, None)
    for limit in (low, high):
        if limit is not None and not (type(limit) is int and limit >= 0 if kind == "text" else _is_number(limit)):
            raise ValueError("unsupported limit")
    title, description = (("" if schema.get(key) is None else schema[key]) for key in ("title", "description"))
    if not isinstance(title, str) or not isinstance(description, str) or None not in (low, high) and low > high:
        raise ValueError("unsupported field")
    field = {"name": name, "label": title if title.strip() else name, "type": kind, "required": required,
             "description": description, "options": options, "default": schema.get("default"), "low": low, "high": high}
    if field["default"] is not None and _value_problem(field, field["default"]):
        raise ValueError("the default does not fit the field")
    return field

def _question_fields(schema: Any) -> list[dict[str, Any]]:
    """Read a tool's flat form; raise ValueError when any part of it is outside the supported shape.

    The shape is McpElicitationSchema (codex-rs/app-server-protocol/src/protocol/v2/mcp.rs at rust-v0.179.0) without
    the list fields (choices of more than one) and without the text formats (email, uri, date, date-time).
    """
    if not isinstance(schema, dict) or schema.get("type") != "object" or not set(schema) <= {
            "$schema", "type", "properties", "required"}:
        raise ValueError("unsupported form")
    properties, required = schema.get("properties"), schema.get("required") or []
    if (not isinstance(properties, dict) or len(properties) > QUESTION_FIELD_LIMIT or not isinstance(required, list)
            or not all(isinstance(name, str) and name in properties for name in required)):
        raise ValueError("unsupported form")
    return [_question_field(name, field, name in required) for name, field in properties.items()]

def _question_link(address: Any) -> dict[str, str]:
    """Return the address and its host, or raise ValueError when a browser could open something else than it shows."""
    if (not isinstance(address, str) or not address.startswith("https://") or len(address) > QUESTION_LINK_LIMIT
            or not address.isprintable() or " " in address or "\\" in address):
        raise ValueError("unsupported link")
    parts = urlsplit(address)
    _ = parts.port  # A port that is no number raises ValueError.
    if not parts.hostname or "@" in parts.netloc or "%" in parts.netloc:
        raise ValueError("unsupported link")
    return {"address": address, "host": parts.hostname}

def _check_answer(fields: list[dict[str, Any]], content: Any) -> None:
    """Raise ValueError, naming the field by its label, unless the content answers this form."""
    if not isinstance(content, dict):
        raise ValueError("The answer must hold a value for each field by its name.")
    if not set(content) <= {field["name"] for field in fields}:
        raise ValueError("The answer has a field that this question does not have.")
    for field in fields:
        if field["name"] not in content:
            if field["required"]:
                raise ValueError(f"{field['label']}: an answer is required.")
        elif problem := _value_problem(field, content[field["name"]]):
            raise ValueError(f"{field['label']}: the answer {problem}.")

_SERVICE_PATH = re.compile(r"/api/services/([a-z0-9_]+)/([a-z0-9_]+)")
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

def _command_confirmation(command: str, cwd: str, network: str, alone: bool) -> dict[str, str]:
    """Plain words for a command: a Home Assistant action when one is named, else the command itself."""
    lower = (command or "").lower()
    call = _SERVICE_PATH.search(lower)
    if call:
        domain = call.group(1)
        targets = [entity for entity in _entity_ids(lower) if entity.split(".")[0] == domain] or _entity_ids(lower)
        return _service_confirmation(domain, call.group(2), targets)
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
        text = _command_confirmation(record["command"], record["cwd"], record.get("network", ""), alone)
    elif record["kind"] == "tool" and record["tool"].startswith(CODEX_APPS_SERVER + "."):
        text = _app_tool_confirmation(record, alone)
    elif record["kind"] == "tool":
        text = _tool_confirmation(record["tool"], record["arguments"], alone)
    else:
        text = _changes_confirmation(record["changes"], alone)
    if not record["can_allow"]:
        text["effect"] = "This request cannot be allowed here. " + record["note"]
    return text

# Codex's reviewer reports each review it makes in an Auto-review chat (app-server-protocol common.rs at
# rust-v0.166.0). It sends no request: it allows or denies in place of the person.
AUTO_REVIEW_EVENTS = {"item/autoApprovalReview/started", "item/autoApprovalReview/completed"}
AUTO_REVIEW_STATUSES = {"inProgress", "approved", "denied", "timedOut", "aborted"}
AUTO_REVIEW_RISKS = {"low", "medium", "high", "critical"}
AUTO_REVIEW_RATIONALE_LIMIT = 500

def auto_review_event(method: str, params: dict[str, Any], redact: Callable[[str], str]) -> dict[str, Any]:
    """Return the chat event for one review by Codex's reviewer: its id, status, risk, what it checked and why.

    Only known words pass: an unknown status reads as "unknown" and is shown as not allowed. The reviewer's reason is
    model text, so it is redacted and clipped like any other text the chat shows.
    """
    review = params.get("review") if isinstance(params.get("review"), dict) else {}
    action = params.get("action") if isinstance(params.get("action"), dict) else {}
    # A list or an object is not a word, and a set lookup of it would raise, so only text is looked up.
    status = review.get("status") if isinstance(review.get("status"), str) else None
    if method.endswith("/started"):
        status = "inProgress"
    elif status not in AUTO_REVIEW_STATUSES - {"inProgress"}:
        status = "unknown"
    risk = review.get("riskLevel") if isinstance(review.get("riskLevel"), str) else ""
    rationale = review.get("rationale") if isinstance(review.get("rationale"), str) else ""
    return {"type": "auto_review", "review_id": str(params.get("reviewId") or "")[:128], "status": status,
            "risk_level": risk if risk in AUTO_REVIEW_RISKS else "", "action": str(action.get("type") or "")[:40],
            "rationale": redact(rationale)[:AUTO_REVIEW_RATIONALE_LIMIT]}

class AppServerSession:
    """Run one app-server turn and correlate each user decision with its request.

    All state and writes use the worker's reentrant lock, including cancellation and the HTTP decision route. A browser
    cannot supply protocol request IDs, commands, permission scopes, or policy amendments.

    The session works in one of two ways:
    - It owns the connection (the default): one new app-server process for one exchange. The session sends initialize,
      then thread/start or thread/resume, then turn/start, and close ends the process input.
    - It does not own the connection (owns_connection=False): the process is shared by many chats and the thread in
      thread_params["threadId"] is already loaded. The session sends only turn/start, as the caller built it; the
      caller names the chat's model in turn_params, because no thread request carries it to a loaded thread. Its
      request IDs are unique to the session, so a reader of the shared output can give each reply to its session
      (owns_request). Close interrupts a running turn and leaves the input open for the other chats. The caller routes
      each message of the shared output by thread id and request ID; read is for an owned connection only, because on
      a shared output it would take the lines of the other chats.

    With unattended=True nobody is there to answer (a scheduled run). Each request is recorded as "needs_yes" and
    refused at once. It never waits, so it can never be allowed later.

    With a command (COMMANDS: "compact" or "review") the command's own request goes out in place of turn/start, with
    turn_params as its fields, and only the command's own item gives the answer.
    """

    def __init__(
        self, writer: TextIO, *, lock: Any, thread_params: dict[str, Any],
        turn_params: dict[str, Any], on_event: Callable[[dict[str, Any]], None],
        on_approvals: Callable[[list[dict[str, Any]]], None],
        on_final: Callable[[str], None], is_active: Callable[[], bool],
        redact: Callable[[str], str], owns_connection: bool = True, unattended: bool = False, command: str | None = None,
    ) -> None:
        """Bind a live transport to one worker exchange and its persistence callbacks."""
        attached_thread = thread_params.get("threadId")
        if not owns_connection and (not isinstance(attached_thread, str) or not attached_thread):
            raise ValueError("A session on a shared connection needs the thread id of a loaded thread.")
        self.writer = writer
        self.owns_connection = owns_connection
        self.unattended = unattended
        self._turn_method, self._answer_item = COMMANDS[command]
        # The prefix of every request ID that this session sends. On a shared connection a reply has no thread id,
        # so the ID alone says which session sent the request.
        self.request_prefix = "worker" if owns_connection else f"worker-{uuid.uuid4().hex}"
        self.lock = lock
        self.thread_params = copy.deepcopy(thread_params)
        self.turn_params = copy.deepcopy(turn_params)
        self.on_event = on_event
        self.on_approvals = on_approvals
        self.on_final = on_final
        self.is_active = is_active
        self.redact = redact
        self.finished = threading.Event()
        # When Codex last sent anything, or the user last answered; the worker's stall watchdog reads it.
        self.last_activity = time.monotonic()
        self.error = ""
        self.returncode = 1
        self.thread_id = ""
        self.turn_id = ""
        self._closed = self._turn_ended = self._turn_requested = False
        self._next_id = 0
        self._requests: dict[str, str] = {}
        self._pending: dict[str, Any] = {}
        self._pending_files: dict[str, str] = {}
        # The fields of each question that waits, with the limits its answer must keep; None for a link.
        self._questions: dict[str, list[dict[str, Any]] | None] = {}
        self._records: list[dict[str, Any]] = []
        self._file_changes: dict[str, list[dict[str, Any]]] = {}
        # Only requested summary text is retained, and only while its item is live.
        self._reasoning_summaries: dict[str, list[str]] = {}
        self._final_text = ""
        # The different pictures that the turn reported, and how many of them had arrived when _final_text was last set.
        self.image_count = self.images_before_answer = 0
        self._image_ids: dict[str, None] = {}  # In the order of arrival.

    def _write(self, message: dict[str, Any]) -> None:
        """Write one complete JSON-RPC message while the shared lock is held."""
        self.writer.write(json.dumps(message) + "\n")
        self.writer.flush()

    def _request(self, method: str, params: dict[str, Any]) -> None:
        """Send a client request with a namespace distinct from server request IDs."""
        self._next_id += 1
        request_id = f"{self.request_prefix}-{self._next_id}"
        self._requests[request_id] = method
        self._write({"id": request_id, "method": method, "params": params})

    def owns_request(self, request_id: Any) -> bool:
        """Return True when the ID has this session's prefix, so a reply with it belongs to this session.

        The check is by prefix only: the request may no longer wait. _reply ignores an ID it does not know.
        """
        return isinstance(request_id, str) and request_id.startswith(self.request_prefix + "-")

    @property
    def turn_running(self) -> bool:
        """Return True when turn/start was sent, Codex did not refuse it, and turn/completed has not arrived.

        On a shared connection, a caller reads this after close: the turn can still run in the process. Close sends
        turn/interrupt when it knows the turn id; when the reply to turn/start comes later, the session sends it
        then. The session still reads that reply and turn/completed after close, so the value turns False when the
        turn ends. On an owned connection close ends the process, and the value is not kept after close.
        """
        with self.lock:
            return self._turn_requested and not self._turn_ended

    def start(self) -> None:
        """Initialize the protocol; thread and turn creation follow their replies.

        On a shared connection the process is initialized and the thread is loaded, so the turn starts at once.
        """
        with self.lock:
            if self._closed or not self.is_active():
                self.close()
                return
            if not self.owns_connection:
                self.thread_id = self.thread_params["threadId"]
                self.on_event({"type": "thread.started", "thread_id": self.thread_id})
                self._start_turn({**self.turn_params, "threadId": self.thread_id})
                return
            self._request("initialize", {"clientInfo": {"name": "home_assistant_worker", "title": "Home Assistant", "version": "1"}})

    def _start_turn(self, params: dict[str, Any]) -> None:
        """Send turn/start, or the command's request in its place, and remember that a turn can now run."""
        self._turn_requested = True
        self._request(self._turn_method, params)

    def _interrupt(self) -> None:
        """Ask Codex to stop the turn; when the write fails, the process is gone and the turn with it."""
        try:
            self._write({"id": f"{self.request_prefix}-stop", "method": "turn/interrupt",
                         "params": {"threadId": self.thread_id, "turnId": self.turn_id}})
        except (OSError, ValueError):
            pass

    def read(self, handle: TextIO) -> None:
        """Read the JSONL transport until completion or EOF, failing closed on errors."""
        try:
            for line in iter(handle.readline, ""):
                self.receive(json.loads(line))
                if self.finished.is_set():
                    break
            if not self.finished.is_set():
                self.fail("Codex closed the permission connection before the exchange finished.")
        except Exception as exc:
            self.fail(f"Codex permission connection failed: {exc}")

    def fail(self, message: str) -> None:
        """Record a redacted transport error and invalidate every outstanding request."""
        with self.lock:
            self.error = self.redact(message)
            try:
                self.close()
            except OSError:
                pass  # A failed close must not keep the transport alive.

    def close(self) -> None:
        """Expire all live requests and close stdin; saved records cannot grant access.

        On a shared connection the input stays open: other chats use it. A running turn gets turn/interrupt there.
        """
        with self.lock:
            if self._closed:
                return
            self._closed = True
            if self.thread_id and self.turn_id and not self._turn_ended:
                self._interrupt()
            self._pending.clear()
            self._pending_files.clear()
            self._questions.clear()
            self._reasoning_summaries.clear()
            for record in self._records:
                if record["status"] == "pending":
                    record["status"] = "expired"
            try:
                if self._records:
                    self.on_approvals(copy.deepcopy(self._records))
            finally:
                self.finished.set()
                if self.owns_connection:
                    try:
                        self.writer.close()
                    except (OSError, ValueError):
                        pass

    def _display(self, value: Any) -> tuple[str, bool]:
        """Redact display text and signal when review would hide part of an action."""
        raw = str(value or "")
        text = self.redact(raw)
        return text[:DISPLAY_LIMIT], text != raw or len(text) > DISPLAY_LIMIT

    def _publish_approval(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        """Expose only a request for the active thread and turn, with an opaque UI ID.

        In an unattended session the request is saved as "needs_yes" and refused at once.
        """
        # Before the turn starts, turn_id is empty and a request without a turnId would match it.
        if not self.turn_id or params.get("threadId") != self.thread_id or params.get("turnId") != self.turn_id:
            raise ValueError("permission request does not belong to the active exchange")
        # A repeated request id is an error even when the request limit is reached.
        if request_id in self._pending.values():
            raise ValueError("duplicate live permission request")
        kind = {COMMAND_APPROVAL: "command", FILE_APPROVAL: "file_change", TOOL_APPROVAL: "tool"}[method]
        if len(self._records) >= REQUEST_LIMIT:
            self._write({"id": request_id, "result": decision_result(kind, "deny")})
            self.on_event({"type": "error", "message": "Too many permission requests in this exchange; request denied."})
            return
        reason, _ = self._display(params.get("reason"))
        clipped = False
        # Anything but a new command, such as input typed into a running one, is shown but never allowed.
        request_kind = params.get("kind", "command") if method == COMMAND_APPROVAL else ""
        # The counter's kind: a new command, input to a running one, a file change, or another request (a tool's too).
        prompt_kind = "file_change" if kind == "file_change" else "other"
        if kind == "command":
            prompt_kind = {"command": "command", "writeStdin": "command_input"}.get(request_kind, "other")
        record: dict[str, Any] = {
            "approval_id": uuid.uuid4().hex, "status": "needs_yes" if self.unattended else "pending",
            "reason": reason, "kind": kind, "prompt_kind": prompt_kind, "can_allow": True, "command": "", "cwd": "", "changes": [],
        }
        if kind == "tool":
            # Shown in full or not allowed: the arguments Codex will send, as JSON, after credentials are hidden.
            server, tool = self._tool_card(params)
            if server == CODEX_APPS_SERVER:
                tool, record["app"] = self._app_names(tool, params["_meta"].get("connector_name"))
                # Codex's own sentence, not model text; still redacted and clipped like the arguments.
                record["question"], clipped = self._display(params.get("message"))
            record["tool"] = f"{server}.{tool}"
            arguments = params["_meta"].get("tool_params")
            record["arguments"], arguments_clipped = self._display(
                json.dumps(arguments, indent=2, sort_keys=True, ensure_ascii=False))
            clipped |= arguments_clipped
            record["scope"] = "Allow this one tool call once. Codex asks again before the next one."
            record["can_allow"] = isinstance(arguments, dict)
        elif method == COMMAND_APPROVAL:
            record["command"], truncated = self._display(params.get("command"))
            record["cwd"], folder_truncated = self._display(params.get("cwd"))
            clipped |= truncated or folder_truncated
            record["scope"] = ("Allow this command once outside the configured sandbox. It may access the network and files "
                               "available to the app, including files outside /homeassistant.")
            if request_kind == "writeStdin":
                record["scope"] = "Send this input to a command that is already running outside the configured sandbox."
            record["can_allow"] = bool(record["command"] and record["cwd"]) and request_kind == "command"
            network = params.get("networkApprovalContext")
            if isinstance(network, dict):
                record["network"], _ = self._display(network.get("host"))
        else:
            record["changes"] = copy.deepcopy(self._file_changes.get(str(params.get("itemId")), []))
            record["scope"] = "Allow these file changes once, including any listed paths outside /homeassistant."
            record["can_allow"] = bool(record["changes"]) and all(
                change.get("path") and change.get("diff") and change.get("kind") in {"add", "update", "delete"}
                for change in record["changes"])
            clipped |= any(change.get("truncated") or change.get("redacted") for change in record["changes"])
        if clipped:
            record["can_allow"] = False
        if request_kind == "writeStdin":
            record["note"] = "Input to a running command cannot be allowed here. Deny it and ask for the whole action as one command."
        elif kind == "tool" and record["can_allow"]:
            record["note"] = ("Known credentials are hidden. Allow once runs this call only; it does not change your "
                              "permission mode or approve the next call.")
        elif request_kind not in ("", "command"):
            record["note"] = "This kind of request cannot be allowed here. Deny it and ask for a single command or file change."
        elif not record["can_allow"]:
            record["note"] = "The complete action is missing, too large, or redacted. Deny it and request an action without hidden details."
        else:
            record["note"] = "Known credentials are hidden. This does not change your sandbox setting or approve future requests."
        record.update(self._chat_offer(record))
        record["confirmation"] = confirmation(record)
        self._records.append(record)
        if self.unattended:
            # Saved before the answer. If the save fails, the error ends the exchange and Codex gets no answer.
            # The request never enters _pending, so decide cannot allow it.
            self.on_approvals(copy.deepcopy(self._records))
            self._write({"id": request_id, "result": decision_result(kind, "deny")})
            return
        self._pending[record["approval_id"]] = request_id
        if method == FILE_APPROVAL:
            self._pending_files[record["approval_id"]] = str(params.get("itemId"))
        # Persist the reviewable request before it can receive a decision.
        self.on_approvals(copy.deepcopy(self._records))

    def _chat_offer(self, record: dict[str, Any]) -> dict[str, Any]:
        """Say whether the card offers "Allow for this chat", with the button's label and what it means here.

        Only a command or a file change that can be allowed once gets it, because only those have Codex's session
        decision. A tool question is left out: its session answer would allow every later call of that tool with any
        arguments, which the card cannot show. The offer does not follow the request's availableDecisions: Codex
        0.166.0 lists acceptForSession for a network request only, yet takes it for any command and keeps it for
        that exact command, folder and sandbox (app-server does not check the answer against the list; core caches
        by ApprovalAction keys). test_live_proofs.py proves this on the pinned CLI, so a pin that changes it fails.
        On the start path the Codex process ends with the exchange, so the answer lasts for this message only.
        """
        if record["kind"] not in ("command", "file_change") or not record["can_allow"]:
            return {"can_allow_chat": False}
        if record["kind"] == "file_change":
            what = "Codex changes these same files without asking again"
        elif record.get("network"):
            what = f"Codex reaches {record['network']} without asking again"
        else:
            what = "Codex runs this same command in this folder without asking again"
        if self.owns_connection:
            span, lasts = "this message", "until this message is done"
        else:
            span, lasts = "this chat", "until the chat is paused or the app restarts"
        # The default note says the card approves no future request; with this offer only Allow once keeps that.
        return {"can_allow_chat": True, "chat_span": span, "chat_label": f"Allow for {span}",
                "chat_scope": f"Allow for {span}: {what}, {lasts}. Other commands and files still ask.",
                "note": "Known credentials are hidden. Allow once does not change your sandbox setting or approve "
                        "future requests."}

    def _app_names(self, tool: str, connector_name: Any) -> tuple[str, str]:
        """The tool and app names that an app card and its log line show; a name that redaction changes is generic."""
        app = plain_title(connector_name)
        return (tool if self.redact(tool) == tool else "tool"), (app if self.redact(app) == app else "")

    def _tool_card(self, params: dict[str, Any]) -> tuple[str, str] | None:
        """Return (server, tool) when this tool question gets a page card in this chat, else None.

        A Read only chat promises that nothing changes, and an app tool acts outside the sandbox, in the app's own
        service, so there an app tool question is declined as before.
        """
        if self.thread_params.get("sandbox") == "read-only":
            return tool_request(params)
        return tool_request(params) or app_tool_request(params)

    def _hold_question(self, request_id: Any, params: dict[str, Any]) -> bool:
        """Save a tool server's own question as a waiting record; return False when it must be declined instead."""
        if not QUESTION_CARDS:
            return False
        # Before any reply: a decline with this ID would answer the request that already waits.
        if request_id in self._pending.values():
            raise ValueError("duplicate live permission request")
        if (self.unattended or len(self._records) >= REQUEST_LIMIT or _looks_like_codex_form(params) or not self.turn_id
                or params.get("threadId") != self.thread_id or params.get("turnId") != self.turn_id):
            return False
        question, fields, link = params.get("message"), None, None
        try:
            if params.get("mode") == "form":
                fields = _question_fields(params.get("requestedSchema"))
            elif params.get("mode") == "url":
                link = _question_link(params.get("url"))
            else:
                return False
        except ValueError:
            return False
        if not isinstance(question, str) or not question.strip():
            return False
        # Shown in full or not at all.
        texts = [question, *(link or {}).values()]
        for field in fields or []:
            texts += [field["name"], field["label"], field["description"]]
            texts += [text for option in field["options"] for text in option.values()]
            texts += [] if field["default"] is None else [str(field["default"])]
        if any(self._display(text)[1] for text in texts):
            return False
        name = params.get("serverName")
        plain = isinstance(name, str) and _SERVER_NAME.fullmatch(name) and not self._display(name)[1]
        server = name if plain else ""
        record: dict[str, Any] = {
            "approval_id": uuid.uuid4().hex, "status": "pending", "reason": "", "kind": "question", "prompt_kind": "other",
            "can_allow": True, "can_allow_chat": False, "command": "", "cwd": "", "changes": [],
            "server": server, "question": question,
            "scope": "Answer this one question. It does not allow a command, a file change or a tool call.",
            "note": "Your answer goes to the tool as you give it. Do not enter a password or another credential.",
        }
        effect = "Nothing is sent until you answer. The tool decides what it does with your answer."
        if link:
            record["link"] = link
            effect = "Your answer tells the tool that you agree to open its link. It sends nothing else."
        else:
            record["fields"] = [{key: value for key, value in field.items() if key not in ("low", "high")}
                                for field in fields or []]
        record["confirmation"] = {"what": f"Answer a question from {f'the {server} tool' if server else 'a tool'}.",
                                  "where": "The answer goes to the tool that asked.", "effect": effect}
        self._records.append(record)
        self._pending[record["approval_id"]] = request_id
        self._questions[record["approval_id"]] = fields
        # Persist the question before it can receive an answer.
        self.on_approvals(copy.deepcopy(self._records))
        return True

    def _shown_answer(self, value: Any) -> Any:
        """Return an answer's value for the record: redacted and cut, and as it is when that changes nothing."""
        text, changed = self._display(value if isinstance(value, str) else str(value))
        return text if changed else value

    def _decline_tool_question(self, request_id: Any, params: dict[str, Any]) -> None:
        """Decline a tool question that has no card here, say so in the chat, and log the server's name."""
        self._write({"id": request_id, "result": {"action": "decline"}})
        message = _elicitation_refusal(params)
        # Today only Read only declines an app tool question (see _tool_card); test both, so a later mode that
        # declines one does not show this Read only sentence.
        if app_tool_request(params) and self.thread_params.get("sandbox") == "read-only":
            message = ("A ChatGPT app asked to run one of its tools. A Read only chat changes nothing, so it was "
                       "declined. Switch the chat to Default to approve app tools one call at a time.")
        self.on_event({"type": "error", "message": message})
        name = params.get("serverName")
        server = name if isinstance(name, str) and _SERVER_NAME.fullmatch(name) else "an unnamed server"
        print(f"Declined a tool question from {server}: the page has no card for it.", flush=True)

    def waiting_for_user(self) -> bool:
        """Return True while a permission request waits for the user, when silence from Codex is expected."""
        with self.lock:
            return bool(self._pending) and not self._closed

    def decide(self, approval_id: str, decision: str, decided_by: dict[str, str] | None = None, content: Any = None) -> None:
        """Apply exactly one response to a still-live request; content holds the values of an answer to a tool's form.

        Persistence precedes the write to Codex. If either fails, the connection
        is closed so a retry cannot accidentally authorize the action twice.
        """
        if decision not in DECISIONS:
            raise ValueError("decision must be allow, allow_chat, answer or deny")
        with self.lock:
            if self._closed or not self.is_active() or approval_id not in self._pending:
                raise LookupError(APPROVAL_GONE)
            record = next(item for item in self._records if item["approval_id"] == approval_id)
            if decision != "deny" and not record["can_allow"]:
                raise ValueError(record["note"])  # The note already says why this request can only be denied.
            if decision == "allow_chat" and not record.get("can_allow_chat"):
                raise ValueError("This request cannot be allowed for the whole chat. Allow it once or deny it.")
            question = record["kind"] == "question"
            if decision != "deny" and question != (decision == "answer"):
                raise ValueError("Answer this question or deny it." if question else "This request takes no answer. Allow it or deny it.")
            result = decision_result("tool" if question else record["kind"], "allow" if decision == "answer" else decision)
            if decision == "answer":
                fields = self._questions[approval_id]
                if fields is not None:  # A link is accepted with no content.
                    _check_answer(fields, content)
                    result["content"] = content
                record["answer"] = {name: self._shown_answer(value) for name, value in (result["content"] or {}).items()}
            request_id = self._pending.pop(approval_id)
            self._pending_files.pop(approval_id, None)
            self._questions.pop(approval_id, None)
            # The stall clock starts again from the answer, not from when the request arrived.
            self.last_activity = time.monotonic()
            record["status"] = "denied" if decision == "deny" else "allowed"
            if decision == "allow_chat":
                record["allowed_for"] = f"Allowed for {record['chat_span']}"
            if decided_by:
                record["decided_by"] = dict(decided_by)
            try:
                self.on_approvals(copy.deepcopy(self._records))
                self._write({"id": request_id, "result": result})
            except (OSError, ValueError):
                record["status"] = "expired"
                self.fail("Could not deliver the permission decision. The exchange was stopped.")
                raise OSError(self.error) from None
            finally:
                if question or record["kind"] == "tool":
                    # Logged after delivery, so the line shows the final status: a decision that could not
                    # reach Codex reads expired, not allowed. Names only: the arguments can hold a message's text.
                    outcome = record["status"] + " by the owner"
                    if record["status"] == "expired":
                        outcome = "expired: the owner's decision did not reach Codex"
                    subject = (f"Question from {record['server'] or 'an unnamed server'}" if question
                               else f"Tool call {_NOT_LOG_NAME.sub('_', record['tool'])}")
                    print(f"{subject} {outcome}.", flush=True)

    def receive(self, message: dict[str, Any]) -> None:
        """Dispatch a server message without treating model prose as permission."""
        with self.lock:
            self.last_activity = time.monotonic()
            if self._closed:
                if not self.owns_connection:
                    self._track_closed_turn(message)
                return
            if not isinstance(message, dict):
                raise ValueError("invalid app-server message")
            method = message.get("method")
            params = message.get("params") or {}
            ours = params.get("threadId") == self.thread_id and params.get("turnId") == self.turn_id
            if "id" in message and method:
                if not self.is_active():
                    self.close()
                elif method in {COMMAND_APPROVAL, FILE_APPROVAL}:
                    self._publish_approval(message["id"], method, params)
                elif method == "item/permissions/requestApproval":  # Broad turn/session grants are deliberately unsupported.
                    self._write({"id": message["id"], "result": {"permissions": {}, "scope": "turn"}})
                    self.on_event({"type": "error", "message": "Broad permission grant denied. Request a single command or file change instead."})
                elif method == TOOL_APPROVAL and self._tool_card(params):
                    self._publish_approval(message["id"], method, params)
                elif method == TOOL_APPROVAL:
                    # A tool question that gets no card is declined in the chat, not where nobody can see it.
                    if not self._hold_question(message["id"], params):
                        self._decline_tool_question(message["id"], params)
                else:
                    self._write({"id": message["id"], "error": {"code": -32601, "message": "Unsupported worker request"}})
                return
            if "id" in message:
                self._reply(message)
                return
            if method == "serverRequest/resolved":
                changed = False
                for approval_id, request_id in list(self._pending.items()):
                    if request_id == params.get("requestId") and params.get("threadId") == self.thread_id:
                        self._pending.pop(approval_id)
                        self._pending_files.pop(approval_id, None)
                        next(item for item in self._records if item["approval_id"] == approval_id)["status"] = "expired"
                        changed = True
                if changed:
                    self.on_approvals(copy.deepcopy(self._records))
            elif method == "turn/started":
                if params.get("threadId") == self.thread_id:
                    self.turn_id = params["turn"]["id"]
                    self.on_event({"type": "turn.started"})
            elif ours and method in {"item/started", "item/completed"}:
                self._item(method, params["item"])
            elif ours and self.turn_id and method == "item/reasoning/summaryTextDelta":
                self._reasoning_delta(params)
            elif ours and method in AUTO_REVIEW_EVENTS:
                self.on_event(auto_review_event(method, params, self.redact))
            elif ours and self.turn_id and method == "turn/plan/updated":
                self._plan(params.get("plan"))
            elif ours and self.turn_id and method == "thread/tokenUsage/updated":
                self._token_usage(params.get("tokenUsage"))
            elif ours and method == "item/fileChange/patchUpdated":
                self._cache_file_changes(str(params["itemId"]), params.get("changes") or [])
            elif method == "turn/completed" and params.get("threadId") == self.thread_id:
                turn = params["turn"]
                if turn.get("id") != self.turn_id:
                    raise ValueError("completion does not belong to the active exchange")
                self._turn_ended = True
                if turn.get("status") == "completed" and self._final_text:
                    self.on_final(self._final_text)
                    self.returncode = 0
                else:
                    self.error = self.redact(str((turn.get("error") or {}).get("message") or "Codex finished without a final answer."))
                self.close()

    def _track_closed_turn(self, message: Any) -> None:
        """Keep the turn state of a closed session on a shared connection, and nothing else.

        The process goes on with the turn after close, so turn_running must still see it end. These messages count: the
        reply to the request that starts the turn (an error means no turn ran), turn/started for a compact, whose reply
        names no turn, and turn/completed for this thread and turn. A new turn id gets the turn/interrupt that close
        could not send yet. A closed session sends no event, final text, approval or decision.
        """
        if not isinstance(message, dict):
            return
        params, turn = message.get("params") or {}, {}
        if "id" in message and "method" not in message:
            if self._requests.get(message["id"]) != self._turn_method:
                return
            self._requests.pop(message["id"])
            turn = (message.get("result") or {}).get("turn") or {}
            if message.get("error") or not (turn.get("id") or self._turn_method == COMPACT_REQUEST):
                self._turn_requested = False
        elif params.get("threadId") != self.thread_id:
            return
        elif message.get("method") == "turn/started" and self._turn_method == COMPACT_REQUEST and not self.turn_id:
            turn = params.get("turn") or {}
        elif message.get("method") == "turn/completed" and self.turn_id:
            self._turn_ended |= (params.get("turn") or {}).get("id") == self.turn_id
        if turn.get("id"):
            self.turn_id = turn["id"]
            if not self._turn_ended:
                self._interrupt()

    def _reply(self, message: dict[str, Any]) -> None:
        """Advance initialization only after the preceding request succeeded."""
        method = self._requests.pop(message["id"], None)
        if method is None:
            return
        if message.get("error"):
            if method == self._turn_method:
                self._turn_requested = False  # Codex refused the turn, so no turn runs.
            raise ValueError(f"{method}: {message['error'].get('message', 'request failed')}")
        result = message.get("result") or {}
        if method == "initialize":
            self._write({"method": "initialized"})
            self._request("thread/resume" if self.thread_params.get("threadId") else "thread/start", self.thread_params)
        elif method in {"thread/start", "thread/resume"}:
            self.thread_id = result["thread"]["id"]
            expected = self.thread_params.get("threadId")
            if expected and self.thread_id != expected:
                raise ValueError("Codex resumed a different conversation")
            self.on_event({"type": "thread.started", "thread_id": self.thread_id})
            self._start_turn({**self.turn_params, "threadId": self.thread_id})
        elif method == self._turn_method != COMPACT_REQUEST:  # The id of a compact's turn comes with turn/started.
            self.turn_id = result["turn"]["id"]

    def _cache_file_changes(self, item_id: str, raw_changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Bound and redact complete file actions, refusing to replace a pending review."""
        changes = []
        remaining = DISPLAY_LIMIT
        for change in raw_changes[:REQUEST_LIMIT]:
            kind = change.get("kind") or {}
            entry: dict[str, Any] = {"kind": str(kind.get("type") or "unknown"), "truncated": False, "redacted": False}
            for key, raw in (("path", change.get("path")), ("move_path", kind.get("move_path")), ("diff", change.get("diff"))):
                raw = str(raw or "")
                text = self.redact(raw)
                entry["redacted"] |= text != raw
                entry["truncated"] |= len(text) > max(remaining, 0)
                entry[key] = text[:max(remaining, 0)]
                remaining -= len(text)
            changes.append(entry)
        if len(raw_changes) > REQUEST_LIMIT and changes:
            changes[-1]["truncated"] = True
        if item_id in self._pending_files.values() and self._file_changes.get(item_id) != changes:
            raise ValueError("File changes were updated while permission was pending. The exchange was stopped.")
        self._file_changes[item_id] = changes
        return changes

    def _plan(self, plan: Any) -> None:
        """Show Codex's plan as one to-do step; ignore an update that does not have the expected shape.

        Each entry must be a dictionary with a text "step" and a text "status". The text is not
        trusted here: the event goes to on_event like every other step, where server.py redacts it
        (redact_event) and cuts it to the activity length limit (clip_activity_text).
        """
        if not isinstance(plan, list) or len(plan) > PLAN_STEP_LIMIT or not all(
                isinstance(entry, dict) and isinstance(entry.get("step"), str) and isinstance(entry.get("status"), str)
                for entry in plan):
            return
        items = [{"text": entry["step"], "completed": entry["status"] == "completed"} for entry in plan]
        self.on_event({"type": "item.updated", "item": {"id": "app-server:plan", "type": "todo_list", "items": items}})

    def _token_usage(self, usage: Any) -> None:
        """Report how full the chat is; ignore an update whose numbers are not whole numbers."""
        usage = usage if isinstance(usage, dict) else {}
        last, total = (part.get("totalTokens") if isinstance(part, dict) else None
                       for part in (usage.get("last"), usage.get("total")))
        window = usage.get("modelContextWindow")
        if all(type(count) is int and count >= 0 for count in (last, total, 0 if window is None else window)):
            self.on_event({"type": "token_usage", "last_tokens": last, "total_tokens": total, "context_window": window})

    def _spawned(self, method: str, item: dict[str, Any]) -> bool:
        """Return True for the completed spawn item of this thread, the only collab item whose ids Codex made.

        In the other collab tools (send_input, wait, resume_agent, close_agent and the rest) the model writes the
        receiver, so those ids may name the thread of another chat.
        """
        return (method == "item/completed" and item.get("tool") == "spawnAgent"
                and item.get("senderThreadId") == self.thread_id)

    def _reasoning_delta(self, params: dict[str, Any]) -> None:
        """Update a live summary part without exposing the separate reasoning content."""
        item_id, index, delta = params.get("itemId"), params.get("summaryIndex"), params.get("delta")
        if (not isinstance(item_id, str) or item_id not in self._reasoning_summaries
                or type(index) is not int or not 0 <= index < REQUEST_LIMIT or not isinstance(delta, str)):
            return
        parts = self._reasoning_summaries[item_id]
        while len(parts) <= index:
            parts.append("")
        remaining = max(0, DISPLAY_LIMIT - sum(len(part) for part in parts))
        if not delta or not remaining:
            return
        parts[index] += delta[:remaining]
        self.on_event({"type": "item.updated", "item": {
            "id": item_id, "type": "reasoning", "status": "in_progress", "text": "\n".join(parts)}})

    def _item(self, method: str, item: dict[str, Any]) -> None:
        """Translate app-server items into the worker's existing activity format."""
        kind = item.get("type")
        if kind == "collabAgentToolCall":
            if self._spawned(method, item):
                # The ids of the sub-agents that this thread started. Their tool calls name their own thread.
                threads = [value for value in item.get("receiverThreadIds") or [] if isinstance(value, str)]
                if threads:
                    self.on_event({"type": "agent.threads", "parent": self.thread_id, "threads": threads})
            return
        if self._answer_item and kind in (self._answer_item, "agentMessage"):
            # Codex repeats a review as a message: a second copy, not a step of the work.
            if kind == self._answer_item and method == "item/completed":
                self._final_text = COMPACT_ANSWER if kind == "contextCompaction" else str(item.get("review") or "")
            return
        mapped = {"agentMessage": "agent_message", "commandExecution": "command_execution",
                  "fileChange": "file_change", "mcpToolCall": "mcp_tool_call", "webSearch": "web_search"}
        if kind not in mapped and kind != "reasoning":
            # No event, no image bytes in the log: a picture comes from the session file, its place from this report.
            if kind == "imageGeneration" and method == "item/completed" and not self._answer_item:
                self._image_ids[str(item.get("id"))] = None
                self.image_count = len(self._image_ids)
            return
        event_item = {**item, "type": mapped.get(kind, kind)}
        if item.get("status") == "inProgress":
            event_item["status"] = "in_progress"
        if kind == "commandExecution":
            event_item.update(aggregated_output=item.get("aggregatedOutput"), exit_code=item.get("exitCode"))
        elif kind == "fileChange":
            changes = self._cache_file_changes(str(item["id"]), item.get("changes") or [])
            if method == "item/completed":
                self._file_changes.pop(str(item["id"]), None)
            event_item["changes"] = [{"path": c["path"], "kind": c["kind"], "move_path": c["move_path"]} for c in changes]
        elif kind == "reasoning":
            if method == "item/started" and len(self._reasoning_summaries) < REQUEST_LIMIT:
                self._reasoning_summaries[str(item["id"])] = []
            elif method == "item/completed":
                self._reasoning_summaries.pop(str(item["id"]), None)
            event_item = {"id": item["id"], "type": "reasoning", "text": "\n".join(item.get("summary") or [])}
        elif kind == "agentMessage" and method == "item/completed" and item.get("phase") != "commentary":
            self._final_text = str(item.get("text") or "")
            self.images_before_answer = self.image_count
        self.on_event({"type": method.replace("/", "."), "item": event_item})
