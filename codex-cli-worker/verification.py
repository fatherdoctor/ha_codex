"""Bounded Home Assistant checks, owned by the worker, not the model."""
from __future__ import annotations

import json
import os
import re
import secrets
import socketserver
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


import ha_client
from relay_reads import PRIVATE, ReadError, fetch_states, password_state
import tool_threads
from task_store import TaskStore, task_turns

MAX_CHECKS = 24
MAX_FIND_MATCHES = 10
ENTITY_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
DOMAIN_RE = re.compile(r"[a-z_][a-z0-9_]*")
PATH_RE = re.compile(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)?/?")
# A dashboard read: 15 seconds a frame, 1 MiB a frame, 20 frames for the reply.
DASHBOARD_LIMITS = ha_client.WsLimits(timeout=15, max_frame_bytes=1024 * 1024, max_frames=20)
DASHBOARD_ERRORS = {
    "auth": "Home Assistant WebSocket authentication failed",
    "timeout": "Home Assistant did not return a result",
    "too_large": "Dashboard response exceeds the verification limit",
    "invalid": "Home Assistant returned an invalid dashboard reply",
    "failed": "Home Assistant could not read this dashboard",
    "no_result": "Home Assistant did not return a result",
}


@dataclass
class DashboardFiles:
    """What a pending dashboard save needs of the worker: the configuration folder and the functions that read it.

    find_refs names the storage dashboards that Home Assistant uses and whose file is a valid dashboard, validate
    returns the errors of the files it is given, and save sends one dashboard to Home Assistant with the
    configuration it is given, which is the configuration the file held when it was read and checked, and returns
    (accepted, message).
    """

    config_root: Path
    find_refs: Callable[[], list[dict[str, str]]]
    validate: Callable[[dict[str, list[str]]], list[str]]
    save: Callable[[dict[str, str], Any], tuple[bool, str]]


def public_check(entry: Any) -> Any:
    """Return a check without exact blocked-request details, saved scopes or grants.

    Only dashboard captures of versions before 0.4.0 have these fields, and saved chats keep them. Request
    parameters can carry values the denylists don't recognize, so the agent, Home Assistant events and
    token-authenticated API callers get each request's label only.
    """
    if not isinstance(entry, dict):
        return entry
    result = {key: value for key, value in entry.items() if key not in {"permission_scope", "permission_grants"}}

    def labels(items: Any) -> list[dict[str, Any]]:
        """Keep only the readable label of each described request."""
        return [{"label": item.get("label", "")} for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    if "permission_candidates" in entry:
        result["permission_candidates"] = [{"id": item.get("id"), "kind": item.get("kind"), "label": item.get("label", "")}
                                           for item in entry["permission_candidates"] or [] if isinstance(item, dict)]
    for key in ("permission_review", "permission_decision"):
        if isinstance(entry.get(key), dict):
            result[key] = {**entry[key], **{name: labels(entry[key][name]) for name in ("approved", "carried") if name in entry[key]}}
    return result


def dashboard_path(payload: dict[str, Any]) -> str:
    """Return the payload's dashboard path, /lovelace/0 when it names none; raise ValueError when it is not local."""
    path = payload.get("path", "/lovelace/0")
    if not isinstance(path, str) or not PATH_RE.fullmatch(path):
        raise ValueError("Use a local dashboard path such as /lovelace/0")
    return path


def find_row(row: dict[str, Any], words: list[str], domain: str | None) -> tuple[int, dict[str, str]] | None:
    """Return (other words, answer row) for one item of Core's state list, or None when it does not match or is hidden.

    A match holds every word across its friendly name and entity id. Rank by the fewest extra words in either
    field that holds the whole query. If the words are split across both fields, rank by their combined words.
    The answer row carries only the entity id, friendly name and state.
    """
    entity_id = row.get("entity_id")
    state = row.get("state")
    if not isinstance(entity_id, str) or not ENTITY_RE.fullmatch(entity_id) or not isinstance(state, str):
        return None
    entity_domain, object_id = entity_id.split(".", 1)
    if domain is not None and entity_domain != domain:
        return None
    if PRIVATE.search(object_id) or password_state(row):
        return None
    attributes = row.get("attributes")
    friendly = attributes.get("friendly_name") if isinstance(attributes, dict) else None
    name = friendly if isinstance(friendly, str) else ""
    fields = (name.lower(), object_id.replace("_", " "))
    matching_fields = [field for field in fields if all(word in field for word in words)]
    if not matching_fields:
        combined = " ".join(fields)
        if not all(word in combined for word in words):
            return None
        matching_fields = [combined]
    query_words = set(words)
    other_words = min(len(set(re.findall(r"[a-z0-9]+", field)) - query_words) for field in matching_fields)
    return other_words, {"entity_id": entity_id, "name": name[:120], "state": state[:120]}


class Verification:
    """Run the bounded checks a running task may request with its capability, and record them on its current turn."""

    def __init__(self, store: TaskStore, *, ha_token: Callable[[], str], api_token: Callable[[], str],
                 redact: Callable[[str], str], check_config: Callable[[], dict[str, str]],
                 task_options: Callable[[str], dict[str, Any]], dashboards: DashboardFiles) -> None:
        """Keep the chat store and the worker's access to Home Assistant; no capability is issued yet.

        ha_token and api_token return the worker's Home Assistant token and its own API token. redact removes
        secrets from text, check_config runs Home Assistant's configuration check, and task_options returns the
        app options for a chat's turn. dashboards is what a pending dashboard save needs.
        """
        self.store = store
        self.ha_token = ha_token
        self.api_token = api_token
        self.redact = redact
        self.check_config = check_config
        self.task_options = task_options
        self.dashboards = dashboards
        # One private exchange id per running task; the manual check from the page still sends one. A chat's tool
        # request names its thread instead (tool_threads.py); the name and the "capability expired" answer are
        # kept from earlier versions.
        self.capabilities: dict[str, str] = {}
        self.lock = threading.RLock()
        self.execution_lock = threading.Lock()

    def begin(self, task_id: str) -> str:
        """Start the exchange's checks: a new exchange id and no recorded checks.

        The exchange id stays in the worker. A request names its chat by thread id (tool_threads).
        """
        with self.lock:
            capability = secrets.token_urlsafe(32)
            self.capabilities[task_id] = capability
        self.store.update(task_id, {"verification": [], "verification_attachments": []}, touch=True)
        return capability

    def end(self, task_id: str) -> None:
        """End the exchange's checks, so later requests for its chat are refused."""
        with self.lock:
            self.capabilities.pop(task_id, None)

    def dispatch(self, payload: Any) -> dict[str, Any]:
        """Run a request's check for the chat that its thread id names; raise ValueError if no exchange runs there."""
        if not isinstance(payload, dict):
            raise ValueError("Expected a verification object")
        task_id = tool_threads.CHATS.task_for(payload.get("thread_id"))
        with self.lock:
            supplied = self.capabilities.get(task_id) if task_id else None
        if not supplied or self.store.cancellation_requested(task_id):
            raise ValueError("No running exchange for this chat")
        with self.store.lock:
            if self.store.tasks.get(task_id, {}).get("status") != "running":
                raise ValueError("No running exchange for this chat")
        return self.run(task_id, {k: v for k, v in payload.items() if k != "thread_id"}, supplied)

    def active(self, task_id: str, turn_id: str | None, capability: str | None) -> bool:
        """Reject checks that outlive cancellation, completion, or a replaced turn."""
        with self.lock:
            current = self.capabilities.get(task_id)
        with self.store.lock:
            task = self.store.tasks.get(task_id, {})
            authorized = current == capability and task.get("status") == "running"
            return bool(capability and task and authorized and task.get("current_turn_id") == turn_id
                        and not self.store.cancellation_requested(task_id))

    def core(self, method: str, path: str, **kwargs: Any) -> Any:
        """Call a Core API path through the Supervisor proxy and return the JSON of its answer.

        Requests to the integration's own codex_cli/ paths also carry the worker token in their JSON body.
        Raises ValueError when no token is available, the answer is not HTTP 200, or its body exceeds 256 KiB.
        """
        token = self.ha_token()
        if not token:
            raise ValueError("Home Assistant authentication is unavailable")
        if path.startswith("codex_cli/"):
            kwargs["json"] = {**kwargs.get("json", {}), "worker_token": self.api_token()}
        # The automatic token belongs to the Supervisor proxy, never a supplied URL: ha_client sends it there only.
        try:
            status, content = ha_client.read_limited(token, method, path, max_bytes=256 * 1024, timeout=20, **kwargs)
        except ha_client.ResponseTooLarge:
            raise ValueError("Home Assistant response exceeds the diagnostic limit") from None
        if status != 200:
            raise ValueError(f"Home Assistant returned HTTP {status}")
        return json.loads(content)

    def ws_read(self, message: dict[str, Any]) -> Any:
        """Send one command over the Core WebSocket and return its result.

        Raises ValueError when authentication fails, a reply exceeds 1 MiB, or no successful result arrives.
        """
        try:
            return ha_client.ws(self.ha_token(), [message], DASHBOARD_LIMITS)[0]
        except ha_client.WsError as exc:
            raise ValueError(DASHBOARD_ERRORS[exc.kind]) from None

    def run(self, task_id: str, payload: dict[str, Any], capability: str | None = None) -> dict[str, Any]:
        """Run one check for the task's current turn and add its redacted result to the turn's verification list.

        Returns an "unavailable" result instead of raising when another check is running, the capability
        has expired, the turn's check limit is reached, or the operation fails.
        """
        # One inspection at a time, even if the agent launches parallel commands.
        if not self.execution_lock.acquire(blocking=False):
            return {"status": "unavailable", "message": "Another verification is running"}
        try:
            with self.lock:
                capability = capability or self.capabilities.get(task_id)
            with self.store.lock:
                task = self.store.tasks.get(task_id, {})
                turn_id = task.get("current_turn_id")
                entries = list(task.get("verification") or [])
            if not self.active(task_id, turn_id, capability):
                return {"status": "unavailable", "message": "Verification capability expired"}
            if len(entries) >= MAX_CHECKS:
                return {"status": "unavailable", "message": "Verification limit reached for this turn"}
            operation = payload.get("operation")
            entry = {"operation": str(operation)[:40], "checked_at": self.store.now()}
            try:
                if operation == "entity":
                    entry.update(self.entity(payload))
                elif operation == "find":
                    entry.update(self.find(payload))
                elif operation == "config_check":
                    entry.update(self.check_config())
                    entry["status"] = {"valid": "passed", "invalid": "failed"}.get(entry["result"], "unavailable")
                    # The chat page shows a check's message.
                    message = entry.get("errors") or entry.get("warnings")
                    if message:
                        entry["message"] = message
                elif operation == "logs":
                    target = payload.get("target", "core")
                    if target != "core":
                        raise ValueError("Only Core logs are available to verification")
                    result = self.core("POST", "codex_cli/diagnostic_logs", json={"target": target})
                    entry.update(status="observed", target=target, message=result["text"], truncated=result.get("truncated", False))
                elif operation == "dashboard_readback":
                    # Check the path before anything is saved, so a bad path saves nothing.
                    path = dashboard_path(payload)
                    expected = payload.get("expected_config")
                    saved = (self.save_pending_dashboard(task_id, path, turn_id, capability)
                             if payload.get("save_pending") is True else None)
                    entry.update(self.dashboard_readback(path, saved if expected is None else expected))
                    if saved is not None and entry["status"] == "passed":
                        entry["message"] = "The dashboard was saved to Home Assistant, and a fresh readback matches it."
                else:
                    raise ValueError("Supported operations: entity, find, config_check, logs, dashboard_readback")
            except Exception as exc:
                # Do not persist network exception URLs, tokens, or response bodies.
                detail = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else type(exc).__name__
                entry.update(status="unavailable", message=f"Verification could not finish: {detail[:200]}")
            entry = json.loads(self.redact(json.dumps(entry)))
            with self.store.lock:
                if self.active(task_id, turn_id, capability):
                    self.store.update(task_id, {"verification": [*entries, entry]}, touch=True)
                else:
                    return {"status": "unavailable", "message": "Verification capability expired"}
            return entry
        finally:
            self.execution_lock.release()

    def entity(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Read an entity's state from Core, compare it with any expected_state, and keep only the named attributes."""
        entity_id = payload.get("entity_id", "")
        if not isinstance(entity_id, str) or not ENTITY_RE.fullmatch(entity_id):
            raise ValueError("Invalid entity_id")
        expected = payload.get("expected_state")
        if expected is not None and (not isinstance(expected, str) or len(expected) > 255):
            raise ValueError("expected_state must be a short string")
        # Only explicitly requested attributes are retained. No blanket state dump.
        keys = payload.get("attributes", [])
        if not isinstance(keys, list) or len(keys) > 10 or any(not isinstance(k, str) or len(k) > 80 for k in keys):
            raise ValueError("Request at most ten named attributes")
        state = self.core("GET", f"states/{entity_id}")
        attributes = {key: state.get("attributes", {}).get(key) for key in keys}
        if len(json.dumps(attributes)) > 8000:
            raise ValueError("Requested attributes exceed the diagnostic limit")
        return {"status": "observed" if expected is None else "passed" if state.get("state") == expected else "failed",
                "entity_id": entity_id, "state": state.get("state"), "expected_state": expected,
                "attributes": attributes, "last_updated": state.get("last_updated"),
                "message": "Fresh entity state readback. This does not verify automation triggers, conditions, or actions."}

    def find(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Find entities by the name a person uses for them, so a device command needs no search of the registry files.

        An entity matches when its friendly name or entity id holds every word of the name. The answer is at
        most MAX_FIND_MATCHES rows of entity id, friendly name and state, the closest name first.
        Credential-like and password-mode entities are left out, as they are for relay reads.
        """
        name = payload.get("name")
        if not isinstance(name, str) or len(name) > 120:
            raise ValueError("name must be a short string")
        words = re.findall(r"[a-z0-9]+", name.lower())
        if not words:
            raise ValueError("name must hold a letter or a digit")
        domain = payload.get("domain")
        if domain is not None and (not isinstance(domain, str) or len(domain) > 64 or not DOMAIN_RE.fullmatch(domain)):
            raise ValueError("Invalid domain")
        token = self.ha_token()
        if not token:
            raise ValueError("Home Assistant authentication is unavailable")
        try:
            states = fetch_states("/states", token)
        except ReadError as exc:
            raise ValueError(str(exc)) from None
        if not isinstance(states, list):
            raise ValueError("Home Assistant returned an invalid entity list")
        found = [find_row(row, words, domain) for row in states if isinstance(row, dict)]
        # The closest name first: the device itself before its extra sensors, buttons and settings.
        ranked = sorted((pair for pair in found if pair), key=lambda pair: (pair[0], pair[1]["entity_id"]))
        matches = [row for _, row in ranked]
        shown = matches[:MAX_FIND_MATCHES]
        message = ("No entity matches this name. Try fewer words or another domain." if not matches
                   else "Entities whose name or entity id holds every word. Use the exact entity_id for the action.")
        return {"status": "observed", "name": name, "domain": domain, "matches": shown,
                "total_matches": len(matches), "truncated": len(matches) > len(shown), "message": message}

    def dashboard_readback(self, path: str, expected: Any) -> dict[str, Any]:
        """Read the dashboard at a checked path from Core and compare it with expected when one is given."""
        dashboard = path.strip("/").split("/")[0]
        message = {"type": "lovelace/config"}
        if dashboard != "lovelace":
            message["url_path"] = dashboard
        actual = self.ws_read(message)
        return {"status": "observed" if expected is None else "passed" if actual == expected else "failed",
                "path": path, "message": "Fresh dashboard configuration readback" +
                (" matches the saved configuration." if expected is not None and actual == expected else
                 " differs from the saved configuration." if expected is not None else "."),
                "view_count": len(actual.get("views", []))}

    def require_dashboard_save_permission(self, task_id: str) -> None:
        """Worker writes obey the same narrowed mode as the current chat turn."""
        options = self.task_options(task_id)
        if options.get("codex_sandbox") == "read-only":
            raise ValueError("Dashboard saves are disabled in read-only mode")

    def save_pending_dashboard(self, task_id: str, path: str, turn_id: str | None = None,
                               capability: str | None = None) -> dict[str, Any] | None:
        """Save the storage file of the dashboard at path when Home Assistant's configuration differs from it.

        Return the saved configuration, or None when Home Assistant already had it. Raise ValueError when the
        dashboard has no valid storage file or the save fails. Nothing here can tell who edited the file.

        turn_id and capability name the turn this check runs in and the exchange that authorized it; a caller
        that names neither leaves the chat's current turn and the exchange the worker holds in their place. Both
        are asked again just before each save, so a chat that was stopped, ended, or replaced while its dashboard
        was being read sends nothing to Home Assistant.
        """
        # The turn and the exchange of the check that started, taken now: a later exchange is not this one's.
        if turn_id is None:
            with self.store.lock:
                turn_id = self.store.tasks.get(task_id, {}).get("current_turn_id")
        if capability is None:
            with self.lock:
                capability = self.capabilities.get(task_id)
        self.require_dashboard_save_permission(task_id)
        dashboard = path.strip("/").split("/")[0]
        refs = [ref for ref in self.dashboards.find_refs()
                if (ref.get("url_path") or "lovelace") == dashboard]
        if not refs:  # The file is missing, is not a valid dashboard, or the dashboard is kept in YAML.
            raise ValueError("No valid storage file was found for this dashboard, so nothing was saved")
        saved = None
        for ref in refs:
            errors = self.dashboards.validate({"added": [], "changed": [ref["storage_file"]], "deleted": []})
            if errors:
                raise ValueError("The edited dashboard failed JSON validation")
            storage = json.loads((self.dashboards.config_root / ref["storage_file"]).read_text(encoding="utf-8"))
            config = storage["data"]["config"]
            try:
                if self.dashboard_readback(path, config)["status"] == "passed":
                    continue  # Home Assistant already has it.
            except ValueError:
                pass  # Home Assistant has no configuration for a new dashboard until its first save.
            self.require_dashboard_save_permission(task_id)
            if not self.active(task_id, turn_id, capability):
                raise ValueError("This chat no longer runs this exchange, so the pending dashboard was not saved")
            # The configuration that was read and checked is the configuration that goes out: the save reads no file.
            ok, _ = self.dashboards.save(ref, config)
            if not ok:
                raise ValueError("Home Assistant did not accept the pending dashboard")
            if self.dashboard_readback(path, config)["status"] != "passed":
                raise ValueError("The pending dashboard was accepted but API readback differs")
            saved = config
        return saved

    def cleanup(self) -> None:
        """Delete expired dashboard screenshots that versions before 0.4.0 kept, from known conversation metadata.

        Version 0.4.0 takes no screenshots, and the last ones expire seven days after the update.
        Remove this method after version 0.5.
        """
        with self.store.lock:
            tasks = list(self.store.tasks.values())
        for task in tasks:
            root = self.store.task_dir(task["task_id"]).resolve()
            for turn in task_turns(task):
                for item in (turn.get("verification_attachments") or []):
                    if item.get("origin") != "verification" or item.get("expires_at", 0) > time.time():
                        continue
                    path = (root / item.get("path", "")).resolve()
                    if path.is_relative_to(root) and path.is_file():
                        path.unlink(missing_ok=True)

    def serve(self, path: str | Path) -> socketserver.ThreadingUnixStreamServer:
        """Start a Unix socket server at path that answers verification requests in background threads, and return it.

        Any existing socket file is replaced, and the new one is accessible to its owner only.
        """
        engine = self

        class Handler(socketserver.StreamRequestHandler):
            """Answer one newline-terminated JSON request per connection."""

            def handle(self) -> None:
                """Read one request of at most 16384 bytes, dispatch it and write the result as a JSON line.

                A request that is invalid, too large or refused gets a generic "unavailable" result.
                """
                self.request.settimeout(240)
                try:
                    raw = self.rfile.readline(16385)
                    if len(raw) > 16384:
                        raise ValueError("Request too large")
                    result = engine.dispatch(json.loads(raw))
                except (OSError, ValueError):
                    result = {"status": "unavailable", "message": "Invalid or expired verification request"}
                try:
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass  # A cancelled caller may have closed its pipe/socket.

        Path(path).unlink(missing_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
