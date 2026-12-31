"""How a Codex request is read and what its card says, apart from the session that carries it.

approvals.py owns the session, its transport and its decisions; this module owns the shape of a request, the words
of its card, and the answer that goes back. approvals.py imports every name below, so each of them can still be
imported from approvals.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import uuid
from typing import Any
from urllib.parse import urlsplit

import github_mcp
import hass_mcp
import policy
from approval_words import CODEX_APPS_SERVER, confirmation

DISPLAY_LIMIT = 32000
REQUEST_LIMIT = 50
COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"
PERMISSIONS_APPROVAL = "item/permissions/requestApproval"
TOOL_APPROVAL = "mcpServer/elicitation/request"
# The three limits of a question's fields; QUESTION_CARDS, the switch that decides whether a question is held at all,
# stays in approvals.py with the method that reads it.
QUESTION_FIELD_LIMIT = 12
QUESTION_OPTION_LIMIT = 50
QUESTION_LINK_LIMIT = 2000
# Codex's session decision for a command or a file change (app-server-protocol v2/item.rs at rust-v0.166.0): Codex then
# runs the same command in the same folder, or changes the same files, without a new question while the thread stays
# loaded (core tools/sandboxing.rs, with_cached_approval). The cache is in memory and starts empty after a new process.
SESSION_DECISION = "acceptForSession"
# The (server, tool) pairs whose action requests get a page card: the tools that change something, those of the other
# modules by the lists there; the ChatGPT apps get a card too (app_tool_request). Any other question is declined.
TOOL_CARDS = frozenset({(hass_mcp.SERVER_NAME, tool) for tool in hass_mcp.WRITE_TOOLS}
                        | {(github_mcp.SERVER_NAME, tool) for tool in github_mcp.ASKING_TOOLS})
# Codex 0.166.0 asks before a tool call with a form whose _meta has codex_approval_kind "mcp_tool_call" and the full
# arguments in tool_params; the tool name is only in its message (codex-rs/core/src/mcp_tool_call.rs fallback sentence).
_TOOL_QUESTION = re.compile(r'Allow the ([A-Za-z0-9_-]{1,64}) MCP server to run tool "([A-Za-z0-9_-]{1,64})"\?')
_SERVER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
# CODEX_APPS_SERVER is the server through which Codex reaches the ChatGPT apps. Its question has the same form, but its
# message is either "Allow <app> to run tool "<tool>"?" or an OpenAI-written sentence (mcp_tool_approval_templates.rs at
# rust-v0.166.0): the tool is named from the message in the first form, else from the tool title in _meta.
_APP_TOOL_QUESTION = re.compile(r'Allow .{1,64} to run tool "([A-Za-z0-9_.-]{1,128})"\?')
# An app or tool title is shown only when it is a short plain name; anything else reads as the generic word.
_PLAIN_TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()-]{0,63}")
_NOT_LOG_NAME = re.compile(r"[^A-Za-z0-9_.-]")  # The log line names a tool in first-form characters only.
# The characters that only set the reading direction (Unicode's Bidi_Control), and the diff shown for a new empty file.
_DIRECTION_MARKS = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
EMPTY_FILE = "Empty file"

def show_direction_marks(text: str) -> str:
    """Return the text with each direction mark as a code such as <U+202E>; it has no backslash, so JSON stays valid."""
    return _DIRECTION_MARKS.sub(lambda mark: f"<U+{ord(mark[0]):04X}>", text)

def _tool_confirmation(record: dict[str, Any]) -> dict[str, str]:
    """Describe a Home Assistant or GitHub change using the same redacted arguments the page displays."""
    server, _, tool = str(record.get("tool") or "").partition(".")
    words = None
    if record.get("kind") == "tool" and server == github_mcp.SERVER_NAME:
        words = github_mcp.card_words(tool, record)
    return words or confirmation(record)

def _elicitation_refusal(params: dict[str, Any]) -> str:
    """Name the tool server, when it has a plain name, in the refusal shown in the chat."""
    name = params.get("serverName")
    source = f"The {name} tool" if isinstance(name, str) and _SERVER_NAME.fullmatch(name) else "A tool"
    return f"{source} asked a question this page cannot show, so it was declined and nothing was changed."

def decision_result(kind: str, decision: str) -> dict[str, Any]:
    """The reply Codex reads for a request of this kind: a tool's form, or a command's or file change's decision."""
    if kind == "tool":
        if decision == "allow_chat":  # Only decide sends the session answer, for a card that offers it.
            raise ValueError("A tool request has no answer for this chat.")
        # Accept with no remember option is one approval; Codex asks again before the next call.
        return {"action": "accept" if decision == "allow" else "decline", "content": None, "_meta": None}
    return {"decision": {"allow": "accept", "allow_chat": SESSION_DECISION}.get(decision, "decline")}

def _is_tool_question(params: dict[str, Any]) -> bool:
    """True when this is Codex's own form before a tool call, not a question that a tool server asks."""
    meta = params.get("_meta")
    return params.get("mode") == "form" and isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call"

def _is_form_without_fields(params: dict[str, Any]) -> bool:
    """True for a form that asks for no value. In Full access under "never", Codex itself says yes to it
    (can_auto_accept_elicitation in codex-rs/codex-mcp/src/elicitation.rs at rust-v0.180.0).
    """
    schema = params.get("requestedSchema")
    return params.get("mode") == "form" and isinstance(schema, dict) and schema.get("properties") == {}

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
            or not 1 <= len(values) <= QUESTION_OPTION_LIMIT or not all(isinstance(text, str) for text in values + labels) or len(set(values)) != len(values)):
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
    """Read a tool's flat form; raise ValueError when any part of it is outside the supported shape. The shape is
    McpElicitationSchema (app-server-protocol v2/mcp.rs at rust-v0.179.0) without the list fields and the text formats.
    """
    if not isinstance(schema, dict) or schema.get("type") != "object" or not set(schema) <= {"$schema", "type", "properties", "required"}:
        raise ValueError("unsupported form")
    properties, required = schema.get("properties"), schema.get("required")
    if required is None:
        required = []
    if (not isinstance(properties, dict) or len(properties) > QUESTION_FIELD_LIMIT or not isinstance(required, list)
            or not all(isinstance(name, str) and name in properties for name in required)):
        raise ValueError("unsupported form")
    return [_question_field(name, field, name in required) for name, field in properties.items()]

def _question_link(address: Any) -> dict[str, str]:
    """Return the address and its host, or raise ValueError when a browser could open something else than it shows."""
    if (not isinstance(address, str) or not address.startswith("https://") or len(address) > QUESTION_LINK_LIMIT or not address.isprintable() or " " in address or "\\" in address):  # A browser could open something else.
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

class SessionCards:
    """The card half of approvals.AppServerSession: read a request, publish its card, and answer it.

    AppServerSession inherits this class and sets every attribute the methods here use in its own __init__; this class
    holds no state of its own and defines no __init__ of its own.
    """

    def _is_full_access(self) -> bool:
        """True only when this exchange runs in the danger-full-access sandbox."""
        if self.thread_params.get("sandbox") != "danger-full-access":
            return False
        sandbox_policy = self.turn_params.get("sandboxPolicy")
        return sandbox_policy is None or (
            isinstance(sandbox_policy, dict) and sandbox_policy.get("type") == "dangerFullAccess"
        )

    def _allow_in_full_access(
        self, request_id: Any, method: str, params: dict[str, Any], *, is_helper: bool = False,
    ) -> bool:
        """In Full access, accept every request with no card, except a tool server's question: a form with fields or a
        link. A scheduled run is no different here: these are the steps that Codex never asked about in this mode.
        """
        if not self._is_full_access():
            return False
        same_thread = params.get("threadId") == self.thread_id
        # Before the turn starts, turn_id is empty and a request without a turnId would match it.
        ours = bool(self.turn_id) and same_thread and params.get("turnId") == self.turn_id
        if method in {COMMAND_APPROVAL, FILE_APPROVAL}:
            result: dict[str, Any] = decision_result("command", "allow")
        elif method == PERMISSIONS_APPROVAL:
            granted = params.get("permissions")
            result = {"permissions": granted if isinstance(granted, dict) else {}, "scope": "turn"}
        elif method == TOOL_APPROVAL and _is_tool_question(params):
            result = decision_result("tool", "allow")
        elif method == TOOL_APPROVAL and _is_form_without_fields(params):
            # Codex cannot always name the turn of a tool server's form; one of another chat or turn is declined.
            ours = ours or (same_thread and params.get("turnId") is None)
            if not (is_helper or ours):
                return False
            result = {**decision_result("tool", "allow"), "content": {}}
        else:
            return False
        if request_id in self._pending.values():
            raise ValueError("duplicate live permission request")
        if not (is_helper or ours):
            raise ValueError("permission request does not belong to the active exchange")
        self._write({"id": request_id, "result": result})
        return True

    def _display(self, value: Any) -> tuple[str, bool]:
        """Redact display text, show direction marks as codes, and signal when review would hide part of an action."""
        raw = str(value or "")
        text = self.redact(raw)
        shown = show_direction_marks(text)
        return shown[:DISPLAY_LIMIT], text != raw or len(shown) > DISPLAY_LIMIT

    def _publish_tool(self, request_id: Any, params: dict[str, Any]) -> None:
        self._publish_approval(request_id, TOOL_APPROVAL, params)

    def _publish_approval(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        """Expose only a request for the active thread and turn, with an opaque UI ID; an unattended session refuses it."""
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
        # The counter's kind: a new command, input to a running one (shown, never allowed), a file change, or another.
        request_kind = params.get("kind", "command") if method == COMMAND_APPROVAL else ""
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
            record["arguments"], arguments_clipped = self._display(json.dumps(arguments, indent=2, sort_keys=True, ensure_ascii=False))
            clipped |= arguments_clipped
            record["scope"] = "Allow this one tool call once. Codex asks again before the next one."
            record["can_allow"] = isinstance(arguments, dict)
        elif method == COMMAND_APPROVAL:
            record["command"], truncated = self._display(params.get("command"))
            record["cwd"], folder_truncated = self._display(params.get("cwd"))
            clipped |= truncated or folder_truncated
            record["scope"] = "Allow this command once outside the configured sandbox. It may access the network and files available to the app, including files outside /homeassistant."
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
                change.get("path") and change.get("diff") and change.get("kind") in {"add", "update", "delete"} for change in record["changes"])
            clipped |= any(change.get("truncated") or change.get("redacted") for change in record["changes"])
        if clipped:
            record["can_allow"] = False
        if request_kind == "writeStdin":
            record["note"] = "Input to a running command cannot be allowed here. Deny it and ask for the whole action as one command."
        elif kind == "tool" and record["can_allow"]:
            record["note"] = "Known credentials are hidden. Allow once runs this call only; it does not change your permission mode or approve the next call."
        elif request_kind not in ("", "command"):
            record["note"] = "This kind of request cannot be allowed here. Deny it and ask for a single command or file change."
        elif not record["can_allow"]:
            record["note"] = "The complete action is missing, too large, or redacted. Deny it and request an action without hidden details."
        else:
            record["note"] = "Known credentials are hidden. This does not change your sandbox setting or approve future requests."
        record.update(self._chat_offer(record, (params.get("_meta") or {}).get("persist") if kind == "tool" else None))
        record["confirmation"] = _tool_confirmation(record)
        self._records.append(record)
        if self.unattended:
            # Saved before the answer: a failed save ends the exchange, and the request never enters _pending.
            self.on_approvals(copy.deepcopy(self._records))
            self._write({"id": request_id, "result": decision_result(kind, "deny")})
            return
        self._pending[record["approval_id"]] = request_id
        if method == FILE_APPROVAL:
            self._pending_files[record["approval_id"]] = str(params.get("itemId"))
        # Persist the reviewable request before it can receive a decision.
        self.on_approvals(copy.deepcopy(self._records))

    def _chat_offer(self, record: dict[str, Any], persist: Any = None) -> dict[str, Any]:
        """Say whether the card offers "Allow for this chat", with the button's label and what it means here.

        A command, a file change or a GitHub tool that can be allowed once gets it, a tool only when Codex offers it
        too (github_mcp.chat_words). For a command the offer does not follow availableDecisions: Codex 0.166.0 lists
        acceptForSession for a network request only, yet takes it for any command and keeps it for that exact command,
        folder and sandbox; test_live_proofs.py proves this on the pinned CLI. On the start path the answer is for one message.
        """
        tool = record["kind"] == "tool"
        what = github_mcp.chat_words(record["tool"], persist) if tool else ""
        if not record["can_allow"] or tool and not what:
            return {"can_allow_chat": False}
        if record["kind"] == "file_change":
            what = "Codex changes these same files without asking again"
        elif record.get("network"):
            what = f"Codex reaches {record['network']} without asking again"
        elif not tool:
            what = "Codex runs this same command in this folder without asking again"
        span, lasts = (("this message", "until this message is done") if self.owns_connection else ("this chat", "until the chat is paused or the app restarts. This also holds after a change of mode"))
        rest = "Read only still refuses it. Everything else still asks." if tool else "Other commands and files still ask."
        # The default note says the card approves no future request; with this offer only Allow once keeps that.
        return {"can_allow_chat": True, "chat_span": span, "chat_label": f"Allow for {span}",
                "chat_scope": f"Allow for {span}: {what}, {lasts}. {rest}",
                "note": "Known credentials are hidden. Allow once does not change your sandbox setting or approve future requests."}

    def _app_names(self, tool: str, connector_name: Any) -> tuple[str, str]:
        """The tool and app names that an app card and its log line show; a name that redaction changes is generic."""
        app = plain_title(connector_name)
        return (tool if self.redact(tool) == tool else "tool"), (app if self.redact(app) == app else "")

    def _tool_card(self, params: dict[str, Any]) -> tuple[str, str] | None:
        """Return (server, tool) when this tool question gets a page card in this chat, else None. A Read only chat
        promises that nothing changes, so there an app tool and a GitHub tool (READ_ONLY_OPERATIONS) are declined about.
        """
        if self.thread_params.get("sandbox") == "read-only":
            return None if params.get("serverName") == github_mcp.SERVER_NAME else tool_request(params)
        return tool_request(params) or app_tool_request(params)

    def _shown_answer(self, value: Any) -> Any:
        """Return an answer's value for the record: redacted and cut, and as it is when that changes nothing."""
        text, changed = self._display(value if isinstance(value, str) else str(value))
        return text if changed else value

    def _decline_tool_question(self, request_id: Any, params: dict[str, Any]) -> None:
        """Decline a tool question that has no card here, say so in the chat, and log the server's name."""
        self._write({"id": request_id, "result": {"action": "decline"}})
        message = _elicitation_refusal(params)
        # Test the mode too, so a later mode that declines one of these (_tool_card) does not show a Read only sentence.
        if tool_request(params) and self.thread_params.get("sandbox") == "read-only":
            message = github_mcp.READ_ONLY_DECLINED
        elif app_tool_request(params) and self.thread_params.get("sandbox") == "read-only":
            message = policy.app_tool_declined(self.read_only_option)
        self.on_event({"type": "error", "message": message})
        name = params.get("serverName")
        server = name if isinstance(name, str) and _SERVER_NAME.fullmatch(name) else "an unnamed server"
        print(f"Declined a tool question from {server}: the page has no card for it.", flush=True)
