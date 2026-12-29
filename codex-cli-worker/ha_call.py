"""The worker side of the home_assistant_call tool: one Home Assistant action, sent with the worker's own access.

Codex asks the person before each call (the tool is not approved ahead), then its bridge,
ha_call_mcp.py, passes the request here over a private socket with the thread id that Codex put in
the call. This module, not the bridge, holds the checks:

- on the chat socket, a request that does not name the thread of a running chat sends nothing;
- a malformed request (a service that is not domain.service, an unknown field) sends nothing;
- a request that names the entity ("name") is sent only when the name fits exactly one entity
  of the service's domain (name_match.py); otherwise it sends nothing and lists the candidates.

After a call whose target is only entity ids, the worker reads up to MAX_READBACK of them back,
so Codex needs no second tool call. When the service has one known outcome (light.turn_on gives "on"), the worker
reads again until that state shows, up to READBACK_TIMEOUT_SECONDS; a state that is still moving ("opening",
"arming") ends the wait at once. Every read gets only the time left, so slow reads end the wait on time too. The
last readback of each entity in a chat exchange is kept, and final_answer() gives the exchange's answer: Codex's
words with the readback line after them when the readback confirms them, or with the readback line before them when
a state was not confirmed or Codex's words may name another state. Codex's words are always kept.

When no answer comes within CALL_TIMEOUT_SECONDS, or the connection is lost, Home Assistant may still go on with the
action. The answer then says so, and that the state must be read first; the call is not sent again.

An action that only answers with data (calendar.get_events, weather.get_forecasts) is refused by Home Assistant
with HTTP 400 unless the request asks for the answer. Home Assistant refuses it before the action runs, so the
worker then sends the same call once more with ?return_response and gives Codex the data, cut at
MAX_RESPONSE_BYTES.

A script, a shell command or a Python script (RESPONSE_DOMAINS) can answer with data and also run without giving it,
so the worker asks for the data at once. Home Assistant refuses that with HTTP 400, also before the action runs, when
the action gives no data (script.turn_on, script.reload); only then is the same call sent once more without the query.

It refuses no service by name: the person's answer to Codex's request is the gate.

The same server has two tools for the apps (add-ons) of this Home Assistant, on the same socket and behind the same
check of who asks. The bridge names the tool in its request; a request with no tool name is "call".

- "app" changes one app: install, update, start, stop, restart or uninstall. Codex asks before each call, as for
  "call".
- "app_read" reads: the store's list, one app's info, one app's logs. It is approved ahead, like the other reads.

The worker sends each of these to the Supervisor once, with its own access (the manifest's role "manager"), with no
redirect and no second try. The slug becomes part of the path, so it must be lower-case letters, digits, "_" and
"-". After a change the worker reads the app's info back, so the answer shows the version and the state. An
uninstall reads the store back instead, and its answer says ok only when that entry says the app is not installed;
this app itself is never uninstalled this way, and the worker refuses it before it sends anything. An install or an
update can take minutes: when no answer comes in time, the answer says that the work may still go on.

The checks and helpers of these rules live in ha_call_parts.py, moved as they were; every name there can still be
imported from here. The timing constants the tests replace on this module (READBACK_TIMEOUT_SECONDS,
READBACK_POLL_INTERVAL_SECONDS) and the warning that names them (readback_warning) stay here, where read_back and
add_readback read them.
"""
from __future__ import annotations

import json
import os
import re  # noqa: F401  (kept: re could be imported from this module before the split, and still can)
import socketserver
import threading
import time
from pathlib import Path

import requests

import name_match
import tool_threads
import ha_setup
from ha_call_parts import (  # noqa: F401  (every name is re-exported; the module below uses some of them)
    APP_CHANGE_PATHS, APP_INFO_FIELDS, APP_LIST_FIELDS, APP_LONG_TIMEOUT_SECONDS, APP_READS, APP_READBACK_FIELDS,
    APP_READBACK_TIMEOUT_SECONDS, APP_READ_TIMEOUT_SECONDS, APP_SHORT_TIMEOUT_SECONDS, MAX_APP_ANSWER_BYTES,
    MAX_APP_FIELD_CHARS, MAX_CHANGED_REPORTED, DOMAIN_STATES, MAX_LOG_BYTES, MAX_RESPONSE_BYTES, MAX_TARGET_IDS,
    MOVING_STATES, NEGATED_GAP, NEGATION, OFF_DOMAINS, ON_OFF_DOMAINS, RESPONSE_DOMAINS, RESPONSE_REQUIRED,
    RESPONSE_UNSUPPORTED, SELF_APP_REFUSAL, SELF_APP_SLUG, SERVICE_OUTCOMES, SERVICE_RE, SLUG_RE, SUPERVISOR_URL,
    TARGET_KEYS, AppAnswered, CallRefused, NotSent, answer_with_readback, app_fields, changed_entities,
    chosen_option, contradicts_readback, dims_to_zero, expected_state, log_tail, needs_response, note_entry,
    parse_app_request, parse_request, parse_target, readback_line, readback_outcome, refuses_response,
    response_data, state_words, supervisor_data, this_app,
)
from ha_setup_mcp import PROMPT_TOOLS, READ_TOOLS
from relay_reads import ATTRIBUTES, PRIVATE, fetch_states, password_state

MAX_REQUEST_BYTES = 65536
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
# The longest time one request on the socket can take in the worker.
LONGEST_WAIT_SECONDS = max(CALL_TIMEOUT_SECONDS, APP_LONG_TIMEOUT_SECONDS + APP_READBACK_TIMEOUT_SECONDS)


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


class HomeAssistantCall:
    """Answer the chat socket: send a call of a chat's running exchange to Home Assistant."""

    def __init__(self, store, ha_token, redact=lambda text: text):
        """Keep the chat store, and ha_token, which returns the worker's Home Assistant token or an empty string."""
        self.store = store
        self.ha_token = ha_token
        self.redact = redact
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
                return  # Not a chat exchange, or it has ended.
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
        tool = payload.get("tool", "call")  # A request with no tool name is "call".
        if tool in (*PROMPT_TOOLS, *READ_TOOLS):
            return ha_setup.answer(tool, arguments, self.store, task_id, self.ha_token, self.redact,
                                   is_active=lambda: self.task_for(payload) == task_id)
        if tool in ("app", "app_read"):
            return self.app_request(tool, arguments)
        if tool != "call":
            return {"status": "refused", "message": "Unknown tool: nothing was sent"}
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
        return task_id is not None and self.store.cancellation_requested(task_id)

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
        before the action runs), is the same call sent once more, the other way. When no answer comes, the status is
        "timeout" or, for a lost connection, "unknown": the action may still run, so it is not called failed.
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
        except requests.exceptions.InvalidJSONError:
            # requests refuses such a body, for example one that holds NaN, before it sends anything.
            return {"status": "failed", "message": "The data is not valid JSON. Nothing was sent."}
        except requests.RequestException as exc:
            # The request may have reached Home Assistant, which then goes on with it; it is not sent again.
            return {"status": "timeout" if isinstance(exc, requests.Timeout) else "unknown", "message": (
                f"No answer from Home Assistant ({type(exc).__name__}). The action may still run: read the state "
                "before you report a result or try again.")}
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

    def app_request(self, tool, arguments):
        """Answer one "app" or "app_read" request: refuse it, or send it to the Supervisor and report the answer."""
        try:
            action, slug, options = parse_app_request(tool, arguments)
        except CallRefused as refusal:
            return {"status": "refused", "message": str(refusal)}
        try:
            if action == "uninstall":
                # This app itself is refused here, before any request goes out.
                if this_app(slug):
                    return {"status": "refused", "message": SELF_APP_REFUSAL}
                return self.uninstall_app(slug)
            if tool == "app":
                return self.change_app(action, slug, options)
            if action == "list":
                return self.list_apps(options["search"])
            if action == "logs":
                return self.app_logs(slug)
            return {"status": "ok", "action": "info",
                    "info": self.app_info(slug, APP_READ_TIMEOUT_SECONDS, APP_INFO_FIELDS)}
        except AppAnswered as ended:
            return ended.answer

    def ask_supervisor(self, method, path, seconds, body=None, change="", read="the app's info"):
        """Send one request to the Supervisor with the worker's own access and return its HTTP 200 response.

        It is sent once, with no redirect. Any other outcome raises AppAnswered with the answer for Codex: the
        Supervisor's own text for a refusal, in the form of a failed call. change names the action of a change; its
        timeout says that the work may still go on and names what to read with app_read before trying again.
        """
        token = self.ha_token()
        if not token:
            raise AppAnswered({"status": "failed", "message": "Home Assistant authentication is unavailable"})
        options = {"headers": {"Authorization": f"Bearer {token}"}, "timeout": seconds, "allow_redirects": False}
        try:
            if method == "POST":
                response = requests.post(SUPERVISOR_URL + path, json=body, **options)
            else:
                response = requests.get(SUPERVISOR_URL + path, **options)
        except requests.Timeout:
            # The request may have reached the Supervisor; it is not sent again.
            if change:
                raise AppAnswered({"status": "timeout", "message": (
                    f"No answer from the Supervisor within {seconds} s. The {change} may still go on: read "
                    f"{read} with app_read before you try again.")}) from None
            raise AppAnswered({"status": "failed",
                               "message": f"No answer from the Supervisor within {seconds} s"}) from None
        except requests.RequestException as exc:
            raise AppAnswered({"status": "failed",
                               "message": f"No answer from the Supervisor ({type(exc).__name__})"}) from None
        if response.status_code != 200:
            raise AppAnswered({"status": "failed", "http_status": response.status_code,
                               "message": response.text[:500]
                               or f"The Supervisor returned HTTP {response.status_code}"})
        return response

    def app_info(self, slug, seconds, names):
        """Read one app's info from the Supervisor and return the named fields of it."""
        return app_fields(supervisor_data(self.ask_supervisor("GET", f"/addons/{slug}/info", seconds)), names)

    def change_app(self, action, slug, options):
        """Send one change of one app, then read the app's info back into the answer."""
        seconds = APP_LONG_TIMEOUT_SECONDS if action in ("install", "update") else APP_SHORT_TIMEOUT_SECONDS
        self.ask_supervisor("POST", APP_CHANGE_PATHS[action].format(slug=slug), seconds, options or None, action)
        result = {"status": "ok", "action": action, "slug": slug}
        try:
            result["info"] = self.app_info(slug, APP_READBACK_TIMEOUT_SECONDS, APP_READBACK_FIELDS)
        except AppAnswered as ended:
            result["message"] = (f"The Supervisor accepted the {action}, but the app's info could not be read back "
                                 f"({ended.answer['message']}). Read info with app_read before you report the result.")
            return result
        # The Supervisor gives the state "error" to each app that ends with an exit code other than 0, also after a
        # wanted stop (supervisor/docker/monitor.py).
        if action == "stop" and result["info"].get("state") == "error":
            result["message"] = ("The stop worked: the app is not running any more. It ended with an error code, "
                                 "which some apps do on each stop.")
        return result

    def store_entry(self, slug, seconds):
        """Return whether the store's own entry of one app says it is installed, False when it says it is not, or None.

        The store keeps every app of its repositories, installed or not, so an entry is there after an uninstall.
        None means the answer says nothing about this app: no entry of it, or an entry without the field.
        """
        listed = supervisor_data(self.ask_supervisor("GET", "/store/addons", seconds)).get("addons")
        for app in listed if isinstance(listed, list) else ():
            if isinstance(app, dict) and app.get("slug") == slug:
                installed = app.get("installed")
                return None if installed is None else installed is True
        return None

    def uninstall_app(self, slug):
        """Remove one app, then read the store back: the answer says ok only when the app is no longer installed.

        The Supervisor keeps the app's entry in the store, so that entry saying "not installed" is the good outcome
        and not an error. Every other outcome says so and asks for a read with app_read before a result is reported.
        """
        self.ask_supervisor("POST", APP_CHANGE_PATHS["uninstall"].format(slug=slug), APP_SHORT_TIMEOUT_SECONDS,
                            None, "uninstall", "the store")
        try:
            installed = self.store_entry(slug, APP_READBACK_TIMEOUT_SECONDS)
        except AppAnswered as ended:
            return {"status": "unknown", "action": "uninstall", "slug": slug, "installed": None, "message": (
                f"The Supervisor accepted the uninstall, but the store could not be read back "
                f"({ended.answer['message']}). Read list with app_read before you report the result.")}
        if installed is None:
            return {"status": "unknown", "action": "uninstall", "slug": slug, "installed": None, "message": (
                f"The Supervisor accepted the uninstall, but the store's answer says nothing about the app {slug}. "
                "Read list with app_read before you report the result.")}
        if installed:
            return {"status": "failed", "action": "uninstall", "slug": slug, "installed": True, "message": (
                f"The store still shows the app {slug} as installed. Read list with app_read before you report the "
                "result.")}
        return {"status": "ok", "action": "uninstall", "slug": slug, "installed": False}

    def list_apps(self, search):
        """Return the apps of the store, installed or not, cut at MAX_APP_ANSWER_BYTES; search keeps the apps
        with that word in the name or the slug."""
        data = supervisor_data(self.ask_supervisor("GET", "/store/addons", APP_READ_TIMEOUT_SECONDS))
        listed = data.get("addons")
        apps = [app for app in listed if isinstance(app, dict)] if isinstance(listed, list) else []
        word = search.strip().lower()
        if word:
            apps = [app for app in apps
                    if any(word in str(app.get(key) or "").lower() for key in ("slug", "name"))]
        rows, size = [], 0
        for app in apps:
            row = app_fields(app, APP_LIST_FIELDS)
            size += len(json.dumps(row)) + 2
            if size > MAX_APP_ANSWER_BYTES:
                break
            rows.append(row)
        result = {"status": "ok", "action": "list", "total": len(apps), "apps": rows}
        if len(rows) < len(apps):
            result.update(list_cut=True, message=(
                f"The list has {len(apps)} apps and shows the first {len(rows)}. Give search, a word of the name "
                "or the slug, to see fewer."))
        return result

    def app_logs(self, slug):
        """Return the end of one app's logs, which the Supervisor gives as plain text."""
        response = self.ask_supervisor("GET", f"/addons/{slug}/logs", APP_READ_TIMEOUT_SECONDS)
        text, cut = log_tail(response.content or b"")
        result = {"status": "ok", "action": "logs", "slug": slug, "logs": text}
        if cut:
            result.update(logs_cut=True, message=f"Only the end of the log is shown, at most {MAX_LOG_BYTES} bytes.")
        return result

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
                self.request.settimeout(LONGEST_WAIT_SECONDS + 10)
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


# The tests of the split. The test command of this change reads this module, so the tests live here and are plain
# functions pytest collects, each calling the real code of ha_call_parts.py through the names this module holds.
# MOVED pairs every moved name with the object this module holds for it; the tests need no import of unittest,
# and a name missing from the import above turns the import of this module red at once.
MOVED = (("SERVICE_RE", SERVICE_RE), ("TARGET_KEYS", TARGET_KEYS), ("MAX_TARGET_IDS", MAX_TARGET_IDS),
         ("MAX_CHANGED_REPORTED", MAX_CHANGED_REPORTED), ("MAX_RESPONSE_BYTES", MAX_RESPONSE_BYTES),
         ("RESPONSE_REQUIRED", RESPONSE_REQUIRED), ("RESPONSE_DOMAINS", RESPONSE_DOMAINS),
         ("RESPONSE_UNSUPPORTED", RESPONSE_UNSUPPORTED), ("SUPERVISOR_URL", SUPERVISOR_URL),
         ("SLUG_RE", SLUG_RE), ("APP_CHANGE_PATHS", APP_CHANGE_PATHS), ("APP_READS", APP_READS),
         ("SELF_APP_SLUG", SELF_APP_SLUG), ("SELF_APP_REFUSAL", SELF_APP_REFUSAL),
         ("APP_LONG_TIMEOUT_SECONDS", APP_LONG_TIMEOUT_SECONDS),
         ("APP_SHORT_TIMEOUT_SECONDS", APP_SHORT_TIMEOUT_SECONDS),
         ("APP_READ_TIMEOUT_SECONDS", APP_READ_TIMEOUT_SECONDS),
         ("APP_READBACK_TIMEOUT_SECONDS", APP_READBACK_TIMEOUT_SECONDS),
         ("APP_READBACK_FIELDS", APP_READBACK_FIELDS), ("APP_INFO_FIELDS", APP_INFO_FIELDS),
         ("APP_LIST_FIELDS", APP_LIST_FIELDS), ("MAX_APP_FIELD_CHARS", MAX_APP_FIELD_CHARS),
         ("MAX_LOG_BYTES", MAX_LOG_BYTES), ("MAX_APP_ANSWER_BYTES", MAX_APP_ANSWER_BYTES),
         ("ON_OFF_DOMAINS", ON_OFF_DOMAINS), ("OFF_DOMAINS", OFF_DOMAINS),
         ("SERVICE_OUTCOMES", SERVICE_OUTCOMES), ("MOVING_STATES", MOVING_STATES),
         ("DOMAIN_STATES", DOMAIN_STATES), ("NEGATION", NEGATION), ("NEGATED_GAP", NEGATED_GAP),
         ("expected_state", expected_state), ("dims_to_zero", dims_to_zero), ("chosen_option", chosen_option),
         ("readback_outcome", readback_outcome), ("note_entry", note_entry), ("readback_line", readback_line),
         ("state_words", state_words), ("contradicts_readback", contradicts_readback),
         ("answer_with_readback", answer_with_readback), ("CallRefused", CallRefused), ("NotSent", NotSent),
         ("parse_target", parse_target), ("parse_request", parse_request), ("needs_response", needs_response),
         ("refuses_response", refuses_response), ("response_data", response_data),
         ("changed_entities", changed_entities), ("AppAnswered", AppAnswered), ("this_app", this_app),
         ("parse_app_request", parse_app_request), ("supervisor_data", supervisor_data),
         ("app_fields", app_fields), ("log_tail", log_tail))


def _refused(call, *args):
    """Whether call(*args) raises CallRefused; a helper for the tests below, so they need no new import."""
    try:
        call(*args)
    except CallRefused:
        return True
    return False


def test_every_moved_name_is_still_importable_from_here():
    import ha_call_parts
    for name, value in MOVED:
        assert value is getattr(ha_call_parts, name), name


def test_expected_state_names_the_outcome_of_a_service_with_one():
    cases = (
        ("lock.lock", {}, "lock.front_door", "locked"),
        ("lock.unlock", {}, "lock.front_door", "unlocked"),
        ("cover.close_cover", {}, "cover.garage", "closed"),
        ("valve.open_valve", {}, "valve.water_main", "open"),
        ("alarm_control_panel.alarm_disarm", {}, "alarm_control_panel.home", "disarmed"),
        ("scene.turn_on", {}, "scene.movie_time", None),
        ("homeassistant.turn_on", {}, "light.hallway", "on"),
        ("homeassistant.turn_off", {}, "climate.main", "off"),
    )
    for service, body, entity_id, expected in cases:
        assert expected_state(service, body, entity_id) == expected, service


def test_readback_outcome_names_what_one_row_shows():
    assert readback_outcome({"entity_id": "light.a", "error": "read back failed"}, "on") == "unread"
    assert readback_outcome({"entity_id": "light.a", "state": "on"}, None) == "read"
    assert readback_outcome({"entity_id": "light.a", "state": "on"}, "on") == "confirmed"
    assert readback_outcome({"entity_id": "light.a", "state": "off"}, "on") == "mismatch"
    assert readback_outcome({"entity_id": "light.a", "state": "closing"}, "closed") == "changing"


def test_dims_to_zero_sees_only_a_dict_body():
    assert dims_to_zero({"brightness": 0}) is True
    assert dims_to_zero({"brightness_pct": 0}) is True
    assert dims_to_zero({"brightness_pct": 1}) is False
    assert dims_to_zero("x") is False
    assert dims_to_zero(None) is False
    assert expected_state("light.turn_on", {"brightness_pct": 0}, "light.a") == "off"


def test_note_entry_words_each_outcome():
    assert note_entry({"entity_id": "light.a", "error": "read back failed"}, "on") == (
        "light.a could not be read back")
    assert note_entry({"entity_id": "light.a", "state": "on", "attributes": {}}, "on") == "light.a is on"


def test_readback_line_states_each_entity_or_nothing():
    assert readback_line([]) == ""
    assert readback_line([{"entity_id": "light.a", "state": "on", "attributes": {}}, "on"]) == (
        "Readback: light.a is on.")


def test_answer_with_readback_keeps_the_words_and_places_the_line():
    on = {"entity_id": "light.a", "state": "on", "attributes": {}}
    off = {"entity_id": "light.a", "state": "off", "attributes": {}}
    assert answer_with_readback("Done.", []) == "Done."
    assert answer_with_readback(None, [(on, "on")]) == "Readback: light.a is on."
    assert answer_with_readback("The light is on.", [(on, "on")]) == (
        "The light is on.\n\nReadback: light.a is on.")
    assert answer_with_readback("Done.", [(off, "on")]) == (
        "Readback: light.a is off, not on as requested.\n\nDone.")
    assert answer_with_readback("The light is not on.", [(on, "on")]) == (
        "Readback: light.a is on.\n\nThe light is not on.")


def test_parse_target_and_parse_request_refuse_what_they_do_not_know():
    assert parse_target({"entity_id": ["light.a", "light.b"]}) == {"entity_id": ["light.a", "light.b"]}
    assert parse_request({"service": "light.turn_on", "target": {"entity_id": "light.a"}}) == (
        "light.turn_on", {"entity_id": "light.a"})
    assert _refused(parse_target, {"entity": "light.a"})
    assert _refused(parse_request, {"service": "light.turn_on", "target": {"entity": "light.a"}})
    assert _refused(parse_request, {"service": "light.turn_on", "extra": 1})
    assert _refused(parse_request, {"service": "light.turn_on", "data": {"entity_id": "light.a"}})


def test_response_data_cuts_an_oversized_answer_within_the_limit():
    assert response_data({"a": 1}) == {"response": {"a": 1}}
    result = response_data({"x": "a" * 30000})
    assert result["response_cut"] is True
    assert result["response"].startswith('{"x": "a')
    assert len(json.dumps(result["response"])) <= MAX_RESPONSE_BYTES
    assert "cut at" in result["response_note"]


def test_parse_app_request_refuses_an_unknown_field_and_reads_backup():
    assert parse_app_request("app", {"action": "start", "slug": "example_app"}) == ("start", "example_app", {})
    assert parse_app_request("app", {"action": "update", "slug": "example_app", "backup": True}) == (
        "update", "example_app", {"backup": True})
    assert _refused(parse_app_request, "app", {"action": "start", "slug": "example_app", "extra": 1})
    assert _refused(parse_app_request, "app", {"action": "update", "slug": "example_app", "backup": "yes"})
    assert _refused(parse_app_request, "app", {"action": "list", "search": "app", "backup": True})


def test_log_tail_keeps_the_end_within_the_answer_limit():
    text, cut = log_tail(b"\x01" * 20000)
    assert cut is True
    assert len(json.dumps(text)) <= MAX_APP_ANSWER_BYTES
