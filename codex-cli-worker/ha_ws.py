#!/usr/bin/env python3
"""Send one WebSocket message to Home Assistant through the Supervisor and print the answer.

Usage: ha-ws '{"type":"config/area_registry/create","name":"Office"}'

The key is SUPERVISOR_TOKEN from the environment; it is never printed. The exit code is 1 when it failed.
"""
import json
import os
import sys
from contextlib import closing

import websocket

URL = "ws://supervisor/core/websocket"
TIMEOUT_SECONDS = 60


def ask(message):
    """Sign in, send the message and return Home Assistant's answer to it, or its refusal of the sign-in."""
    with closing(websocket.create_connection(URL, timeout=TIMEOUT_SECONDS)) as connection:
        connection.recv()  # auth_required
        connection.send(json.dumps({"type": "auth", "access_token": os.environ.get("SUPERVISOR_TOKEN", "")}))
        answer = json.loads(connection.recv())
        if answer.get("type") != "auth_ok":
            return {**answer, "success": False}
        connection.send(json.dumps({**message, "id": 1}))
        while answer.get("id") != 1:
            answer = json.loads(connection.recv())
        return answer


def main(arguments):
    if arguments == ["--help"]:
        print(__doc__.strip())
        return 0
    try:
        [text] = arguments
        message = json.loads(text)
        if not isinstance(message, dict):
            raise ValueError
    except ValueError:
        print("ha-ws needs one JSON object. See ha-ws --help.", file=sys.stderr)
        return 1
    try:
        answer = ask(message)
    except Exception as error:  # No connection, a timeout, or an answer that is not JSON.
        print(f"ha-ws got no answer from Home Assistant: {error}", file=sys.stderr)
        return 1
    print(json.dumps(answer, ensure_ascii=False, indent=2))
    return 0 if answer.get("success", True) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
