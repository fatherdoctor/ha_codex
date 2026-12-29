"""Stdio MCP bridge for the page's own tools: exchange_info, ask_owner and report_failure."""
from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any

import tool_threads

# exchange_info can carry the page's whole rules (see server.PAGE_INSTRUCTIONS), which pass 8 KiB.
MAX_INFO_RESPONSE_BYTES = 32 * 1024
# The limits of a question to the owner and a failure reason. The worker holds the calls it reads to the same
# limits (server.status_call), and the page keeps at most three choices.
QUESTION_MAX_LENGTH = 2000
CHOICES_MAX = 3
CHOICE_MAX_LENGTH = 200
REASON_MAX_LENGTH = 2000
# The tools that the worker answers over its socket.
TOOLS = [
    {
        "name": "exchange_info",
        "description": "Read what is particular to this message from the Home Assistant page: its backup folder, "
                       "whether the owner's AGENTS.md exists and when it last changed, the documents and images a user attached, and notes on "
                       "the local documentation and GitHub. Call it once in a message before your first command, file "
                       "change or other tool call, and when the message can refer to a file, a document or something "
                       "you cannot see in this chat; an answer from an earlier message is out of date. A message you "
                       "can answer from what you know and from the chat needs no call. Takes no arguments and "
                       "changes nothing.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]

# ask_owner and report_failure are answered here and never reach the worker's socket. The worker reads each call
# from the exchange's events and sets the page's status, question and choices from it.
STATUS_TOOLS = [
    {
        "name": "ask_owner",
        "description": "Ask the user of the Home Assistant page one question and stop. Use it only when something is "
                       "missing (a name that fits two devices, a real choice) or when the step would do more than "
                       "was asked. A clear request is the yes: do the work, then say what you did in your answer. "
                       "Give up to three choices when the answer is one of a few options, each a few words of plain "
                       "text. After the call, end your turn and write the same question, with its choices, as your "
                       "answer. Changes nothing.",
        "inputSchema": {"type": "object", "additionalProperties": False,
                        "properties": {"question": {"type": "string", "minLength": 1, "maxLength": QUESTION_MAX_LENGTH},
                                       "choices": {"type": "array", "maxItems": CHOICES_MAX, "items": {
                                           "type": "string", "minLength": 1, "maxLength": CHOICE_MAX_LENGTH}}},
                        "required": ["question"]},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "report_failure",
        "description": "Tell the Home Assistant page that this task failed, with the reason. After the call, end "
                       "your turn and explain the reason in your answer. Changes nothing.",
        "inputSchema": {"type": "object", "additionalProperties": False,
                        "properties": {"reason": {"type": "string", "minLength": 1, "maxLength": REASON_MAX_LENGTH}},
                        "required": ["reason"]},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def fetch(name: str, arguments: Any, thread_id: str) -> dict[str, Any]:
    """Forward an allowlisted operation to the worker with the chat's thread id that Codex sent."""
    tool = next((tool for tool in TOOLS if tool["name"] == name), None)
    if tool is None or not isinstance(arguments, dict) or set(arguments) - set(tool["inputSchema"]["properties"]):
        raise ValueError("Unsupported data request")
    payload = {**arguments, "operation": name, "thread_id": thread_id}
    encoded = json.dumps(payload).encode() + b"\n"
    if len(encoded) > 16384:
        raise ValueError("Data request is too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        # Longer than the worker waits for a request line, and shorter than Codex waits for the tool.
        client.settimeout(75)
        client.connect(os.environ.get("HA_DATA_SOCKET", "/data/ha-data.sock"))
        client.sendall(encoded)
        with client.makefile("rb") as response:
            raw = response.readline(MAX_INFO_RESPONSE_BYTES + 1)
    if not raw or len(raw) > MAX_INFO_RESPONSE_BYTES:
        raise ValueError("Invalid data response")
    return json.loads(raw)


def status_text_problem(value: Any, limit: int) -> str:
    """Return why a text argument is not usable, or an empty string."""
    if not isinstance(value, str) or not value.strip():
        return "must be text that is not empty"
    if len(value) > limit:
        return f"must be at most {limit} characters"
    return ""


def record_status(name: str, arguments: Any) -> str:
    """Check an ask_owner or report_failure call and return the text Codex gets back."""
    if not isinstance(arguments, dict):
        raise ValueError("The arguments must be an object.")
    allowed = set(next(tool for tool in STATUS_TOOLS if tool["name"] == name)["inputSchema"]["properties"])
    if set(arguments) - allowed:
        raise ValueError("Unknown argument: " + ", ".join(sorted(set(arguments) - allowed)))
    if name == "report_failure":
        problem = status_text_problem(arguments.get("reason"), REASON_MAX_LENGTH)
        if problem:
            raise ValueError("reason " + problem)
        return "The failure is recorded. End your turn now, and explain the reason in your answer."
    problem = status_text_problem(arguments.get("question"), QUESTION_MAX_LENGTH)
    if problem:
        raise ValueError("question " + problem)
    choices = arguments.get("choices", [])
    if not isinstance(choices, list) or len(choices) > CHOICES_MAX:
        raise ValueError(f"choices must be a list of at most {CHOICES_MAX} items")
    for choice in choices:
        problem = status_text_problem(choice, CHOICE_MAX_LENGTH)
        if problem:
            raise ValueError("each choice " + problem)
    return "The question is recorded. End your turn now, and write the question, with its choices, as your answer."


def call_tool(name: Any, arguments: Any, thread_id: str = "") -> dict[str, Any]:
    """Answer a status tool here, and forward every other tool to the worker."""
    if name in {tool["name"] for tool in STATUS_TOOLS}:
        try:
            return {"content": [{"type": "text", "text": record_status(name, arguments)}], "isError": False}
        except ValueError as error:
            return {"content": [{"type": "text", "text": f"Not recorded: {error}. Call {name} again."}], "isError": True}
    try:
        result = fetch(name, arguments, thread_id)
    except (OSError, ValueError, TypeError, AttributeError):
        result = {"status": "unavailable", "message": "Data request failed or the task has ended"}
    return {"content": [{"type": "text", "text": json.dumps(result)}], "isError": result.get("status") == "unavailable"}


def respond(request: dict[str, Any]) -> dict[str, Any]:
    """Expose initialization, discovery, exchange_info and the two status tools."""
    method = request.get("method")
    if method == "initialize":
        return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": "home-assistant-data", "version": "1.0"},
                "instructions": "Use exchange_info for page session details, ask_owner for a question, "
                                "and report_failure when a fault prevents completion."}

    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS + STATUS_TOOLS}
    if method == "tools/call":
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        return call_tool(params.get("name"), params.get("arguments", {}), tool_threads.thread_id_from_call(params))
    raise ValueError("Method not found")


def main() -> int:
    """Serve bounded JSON-RPC lines, keeping all diagnostics out of stdout."""
    while raw := sys.stdin.buffer.readline(65537):
        if len(raw) > 65536:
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
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
