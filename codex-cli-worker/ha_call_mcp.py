"""Stdio MCP bridge for the home_assistant_call tools: one Home Assistant action, or one request about an app, per call.

The tools "call" and "app" are registered with the approval mode "prompt", so Codex asks the person before each
call; "app_read" only reads and is approved ahead. This bridge only forwards the request to the worker's socket,
with the tool's name and the thread id that Codex sent with the call. Under remote control the relay sets
HA_CALL_SOCKET to the app's own socket. The worker checks the chat (or, on the app's socket, that the relay runs)
and the form of the request (ha_call.py).
"""
from __future__ import annotations

import json
import os
import socket
import sys

import tool_threads

TOOL = {
    "name": "call",
    "title": "Home Assistant action",
    "description": (
        "Send one Home Assistant action (a service call): one that changes the house, for example light.turn_off, "
        "automation.reload or homeassistant.restart, or one that answers with data, for example calendar.get_events, "
        "weather.get_forecasts or todo.get_items. Codex asks the person before each call. "
        "Put entity_id, device_id, area_id, floor_id or label_id in target, and the other fields in data. "
        "For a device the person named, give name (their words) in place of target: the action is sent only "
        "when exactly one entity of the service's domain fits, else the answer lists the candidates. "
        "When target is only entity ids, the answer reads back the new state of the first 5 of them; "
        "for other targets, or more entities, read the state with a read tool. "
        "An action that answers with data returns it in response. Use this tool for those actions, not "
        "home_assistant_mcp's call_service_tool, which cannot return their data."
    ),
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "service": {"type": "string", "maxLength": 200,
                        "description": "domain.service, for example light.turn_on"},
            "target": {"type": "object", "additionalProperties": False,
                       "properties": {key: {"anyOf": [{"type": "string"},
                                                      {"type": "array", "items": {"type": "string"}}]}
                                      for key in ("entity_id", "device_id", "area_id", "floor_id", "label_id")}},
            "data": {"type": "object", "description": "The service's other fields, for example brightness_pct"},
            "name": {"type": "string", "maxLength": 120,
                     "description": "The device's name as the person said it, for example kitchen ceiling; "
                                    "in place of target"},
        },
        "required": ["service"],
    },
    # A tool that changes things: Codex treats it as one that needs the person's answer.
    "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
}
SLUG = {"type": "string", "maxLength": 200,
        "description": "The app's slug as the list gives it, for example example_app: lower-case letters, digits, "
                       "_ and - only"}
APP_TOOL = {
    "name": "app",
    "title": "Change a Home Assistant app",
    "description": (
        "Change one app (add-on) of this Home Assistant through the Supervisor: install it from the store, update "
        "it to its newest version, start, stop or restart it, or remove it with uninstall. Codex asks the person "
        "before each call. An install does not start the app. The answer reads the app's info back: name, slug, "
        "version, version_latest and state; report success only from that readback. An uninstall reads the store "
        "back instead, and its answer says ok only when the app is no longer installed: the app and its own data "
        "and settings go away, and it stays in the store to be installed again. An install or an update can take "
        "minutes. If the answer is a timeout, the work may still go on: read the app's info, or the store's list "
        "after a removal, with app_read before you try again. This app cannot update or remove itself this way: the "
        "Supervisor refuses an update of it, and the worker refuses an uninstall of it."
    ),
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["install", "update", "start", "stop", "restart", "uninstall"]},
            "slug": SLUG,
            "backup": {"type": "boolean",
                       "description": "For update only: whether the Supervisor backs the app up first"},
        },
        "required": ["action", "slug"],
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
}
APP_READ_TOOL = {
    "name": "app_read",
    "title": "Read Home Assistant apps",
    "description": (
        "Read about the apps (add-ons) of this Home Assistant; it changes nothing. list gives every app of the "
        "store, installed or not: slug, name, repository, version (the installed one, null when not installed) and "
        "version_latest; a long list is cut and says so, and search keeps the apps with that word in the name or "
        "the slug. info gives one app: name, slug, description, repository, version, version_latest, "
        "update_available, state, boot and auto_update. logs gives the end of one app's log, at most 20,000 bytes."
    ),
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["list", "info", "logs"]},
            "slug": {**SLUG, "description": SLUG["description"] + "; for info and logs"},
            "search": {"type": "string", "maxLength": 120,
                       "description": "For list only: a word of the name or the slug"},
        },
        "required": ["action"],
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
}
TOOLS = {tool["name"]: tool for tool in (TOOL, APP_TOOL, APP_READ_TOOL)}
# How long the bridge waits for the worker's answer, by tool: a little longer than the worker's own longest wait
# for that tool (ha_call.py: 60 s for call and for a read; 540 s and a readback of 15 s for an install or update),
# and shorter than this server's tool_timeout_sec (server.call_mcp_args).
WAIT_SECONDS = {"call": 80, "app": 570, "app_read": 80}
MAX_REQUEST_BYTES = 65536


def call(arguments, thread_id):
    """Forward the arguments of the call tool and the call's thread id to the worker once; return its answer."""
    return forward("call", arguments, thread_id)


def forward(tool, arguments, thread_id):
    """Forward one tool's arguments and the call's thread id to the worker once; return its answer."""
    encoded = json.dumps({"tool": tool, "thread_id": thread_id, "arguments": arguments}).encode() + b"\n"
    if len(encoded) > MAX_REQUEST_BYTES:
        raise ValueError("Call request is too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(WAIT_SECONDS[tool])
        client.connect(os.environ.get("HA_CALL_SOCKET", "/data/ha-call.sock"))
        client.sendall(encoded)
        with client.makefile("rb") as response:
            raw = response.readline(64 * 1024 + 1)
    if not raw or len(raw) > 64 * 1024:
        raise ValueError("Invalid call response")
    return json.loads(raw)


def respond(request):
    """Implement the MCP initialization, discovery and tool request surface."""
    method = request.get("method")
    if method == "initialize":
        return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": "home-assistant-call", "version": "1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(TOOLS.values())}
    if method == "tools/call":
        params = request.get("params", {})
        name = params.get("name")
        try:
            if not isinstance(name, str) or name not in TOOLS:
                raise ValueError("Unknown tool")
            arguments, thread_id = params.get("arguments", {}), tool_threads.thread_id_from_call(params)
            result = call(arguments, thread_id) if name == "call" else forward(name, arguments, thread_id)
        except (OSError, ValueError, TypeError):
            # A timeout is an OSError: the action may have reached Home Assistant, so read the state back.
            result = {"status": "unavailable",
                      "message": "No answer from the worker; read the state back before you try again"}
            if name == "app":
                result["message"] = ("No answer from the worker. The work may still go on: read the app's info, or "
                                     "the store's list after a removal, with app_read before you try again")
        return {"content": [{"type": "text", "text": json.dumps(result)}],
                "isError": result.get("status") != "ok"}
    raise ValueError("Method not found")


def main():
    """Read bounded newline-delimited JSON-RPC; stdout contains protocol data only."""
    while raw := sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 1):
        if len(raw) > MAX_REQUEST_BYTES:
            return 1
        try:
            request = json.loads(raw)
            if not isinstance(request, dict) or "id" not in request:
                continue
            response = {"jsonrpc": "2.0", "id": request["id"]}
            try:
                response["result"] = respond(request)
            except (ValueError, TypeError, AttributeError):
                response["error"] = {"code": -32601, "message": "Unsupported request"}
            print(json.dumps(response), flush=True)
        except (ValueError, UnicodeError):
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}),
                  flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
