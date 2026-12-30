"""Stdio tools for schedule proposals and the schedule list, never approvals."""
from __future__ import annotations
import json
import os
import socket
import sys
from typing import Any

import scheduling
import tool_threads

PROPOSAL: dict[str, Any] = {'type': 'object', 'additionalProperties': False,
            'properties': {'name': {'type': 'string', 'maxLength': 80},
                           'prompt': {'type': 'string', 'maxLength': 16000},
                           'mode': {'enum': ['default', 'read-only']},
                           'spec': {'type': 'object', 'description': 'interval: kind/seconds; cron: kind/expression (five numeric fields in the Home Assistant time zone); once: kind/at (an ISO time; without an offset it is in the Home Assistant time zone).'}},
            'required': ['name', 'prompt', 'spec']}
# No minimum or maximum here: a limit outside 1-20 is clamped by the service
# (a larger one returns 20 items and a next_offset), never refused.
LIMIT: dict[str, Any] = {'type': 'integer', 'description': 'Items per page, 1-20 (default 10). A larger number returns 20 items and a next_offset to continue from.'}
TOOLS: list[dict[str, Any]] = [
    {'name': 'propose_schedule', 'description': 'Save a schedule. A one-time wakeup (kind once) is on when saved and runs in this chat at its time. A repeating schedule remains disabled until a Home Assistant administrator approves its exact current contents on the page; this tool cannot approve or activate it. The answer gives next_run in the Home Assistant time zone.', 'inputSchema': PROPOSAL},
    {'name': 'list_schedules', 'description': 'Read a bounded page of schedule summaries: active, paused and waiting ones first, then one-time wakeups that already ran. This does not enable or change schedules.',
     'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {'offset': {'type': 'integer', 'minimum': 0, 'maximum': scheduling.LISTED}, 'limit': LIMIT}}},
]


UNCONFIRMED = ('The proposal was sent, but no usable answer came back, so the save could not be confirmed. The schedule may '
               'be saved, and a one-time wakeup may already be on. Do not propose it again before you check: read '
               'list_schedules, tell the user that the save could not be confirmed, and ask them to look at Schedules on '
               'the Codex page (Settings > Scheduled runs). A list page without it does not prove that it was not saved.')


class SaveUnconfirmed(Exception):
    """A proposal may have reached the service, but no usable answer came back: it may be saved or not."""


def usable_proposal_answer(answer: dict[str, Any]) -> bool:
    """A confirmation must contain the details the service gives for a saved proposal."""
    if not answer['ok']:
        return isinstance(answer.get('error'), str) and bool(answer['error'])
    return (all(isinstance(answer.get(field), str) and answer[field]
                for field in ('schedule_id', 'next_run', 'timezone', 'message'))
            and all(isinstance(answer.get(field), bool) for field in ('approved', 'enabled')))


def fetch(name: Any, arguments: Any, thread_id: str) -> Any:
    """Send one tool call to the add-on's scheduling socket and return its decoded answer.

    The name and the arguments come from Codex unchecked, so they are checked here first; each refusal is a
    ValueError with a fixed sentence. A proposal that fails once sending has begun raises SaveUnconfirmed, because
    the service saves before it answers.
    """
    tool = next((t for t in TOOLS if t['name'] == name), None)
    if tool is None:
        raise ValueError('Unknown scheduling tool; the tools are ' + ', '.join(t['name'] for t in TOOLS) + '.')
    allowed = tool['inputSchema']['properties']
    if not isinstance(arguments, dict) or set(arguments) - set(allowed):
        raise ValueError(f'{name} accepts only these arguments: ' + ', '.join(allowed) + '.')
    try:
        # As UTF-8 text, not as escapes: a prompt of 16,000 letters fits in 64 KiB in every script.
        data = json.dumps({'operation': name, 'arguments': arguments, 'thread_id': thread_id},
                          ensure_ascii=False).encode() + b'\n'
    except UnicodeEncodeError:  # A lone surrogate, such as JSON "\ud800".
        raise ValueError('The text holds a character that cannot be stored.') from None
    if len(data) > 65536:
        raise ValueError('The request is larger than 64 KiB.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect(os.environ.get('CODEX_SCHEDULE_SOCKET', '/data/schedules.sock'))
        try:
            client.sendall(data)
            with client.makefile('rb') as response:
                raw = response.readline(65537)
            if not raw or len(raw) > 65536:
                raise ValueError('The scheduling service sent no usable answer.')
            answer = json.loads(raw)
            if not isinstance(answer, dict) or not isinstance(answer.get('ok'), bool):
                raise ValueError('The scheduling service sent no usable answer.')
            if name == 'propose_schedule' and not usable_proposal_answer(answer):
                raise ValueError('The scheduling service sent no usable answer.')
        except (OSError, ValueError) as exc:
            if name == 'propose_schedule':
                raise SaveUnconfirmed from exc
            raise
    return answer


def respond(request: dict[str, Any]) -> dict[str, Any]:
    """Return the result of one MCP request; raise ValueError for a method this server does not have."""
    method = request.get('method')
    if method == 'initialize':
        return {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'codex_scheduling', 'version': '1'}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': TOOLS}
    if method == 'tools/call':
        try:
            params = request.get('params', {})
            result = fetch(params.get('name'), params.get('arguments', {}), tool_threads.thread_id_from_call(params))
        except SaveUnconfirmed:
            result = {'ok': False, 'outcome': 'unknown', 'error': UNCONFIRMED}
        except OSError:
            result = {'ok': False, 'error': 'The scheduling service is not reachable; the add-on may be restarting.'}
        except json.JSONDecodeError:
            # A JSONDecodeError is a ValueError, so it is caught first.
            result = {'ok': False, 'error': 'The scheduling service sent no usable answer.'}
        except ValueError as exc:
            # fetch() raises only the fixed sentences above.
            result = {'ok': False, 'error': str(exc)}
        except (TypeError, AttributeError):
            result = {'ok': False, 'error': 'A tool call needs params with a name and an arguments object.'}
        return {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': not result.get('ok')}
    raise ValueError('Unsupported method')


def main() -> int:
    """Answer MCP requests, one JSON line each, on stdin and stdout until stdin closes."""
    while raw := sys.stdin.buffer.readline(65537):
        if len(raw) > 65536:
            return 1
        try:
            request = json.loads(raw)
            if not isinstance(request, dict) or 'id' not in request:
                continue
            response = {'jsonrpc': '2.0', 'id': request['id']}
            try:
                response['result'] = respond(request)
            except (ValueError, TypeError, AttributeError):
                response['error'] = {'code': -32601, 'message': 'Unsupported request'}
        except (ValueError, UnicodeError):
            response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Invalid JSON'}}
        print(json.dumps(response), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
