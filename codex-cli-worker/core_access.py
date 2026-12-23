"""Detect when Home Assistant Core counts failed sign-ins from this app's direct IP address, or has blocked it."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests
import yaml

from app_paths import CONFIG_ROOT
import core_address
import ha_client
import task_store

STATE_FILE = "core_access.json"
IP_BANS_FILE = "ip_bans.yaml"
IP_BANS_MAX_BYTES = 1024 * 1024
SELF_INFO_URL = "http://supervisor/addons/self/info"
NOTIFICATION_ID = "codex_cli_core_access"
NOTIFICATION_TITLE = "Home Assistant blocked this app"
COUNTED_TITLE = "Home Assistant counts failed sign-ins from this app"
LOGIN_NOTIFICATION_ID = "http-login"  # Home Assistant's own notification "Login attempt failed"
# The client counts reply frames separately from the two authentication frames.
LOGIN_READ_LIMITS = ha_client.WsLimits(timeout=5, deadline=5, max_frame_bytes=256 * 1024, max_frames=3)
PROBE_MAX_BYTES = 65536
PROBE_TIMEOUT = (1, 2)
CHECK_TIMEOUT = 3.0
SUPERVISOR_TIMEOUT = (1, 1)
BAN_BODY = b"403: Forbidden"
STATES = frozenset(("clear", "counted", "banned", "restart_needed", "unknown"))

BLOCKED_MESSAGE = (
    "Home Assistant has blocked this app after too many failed sign-ins. "
    "The Home Assistant tools still work. Commands that call Home Assistant directly do not."
)
COUNTED_MESSAGE = (
    "Home Assistant refused requests from this app as failed sign-ins. "
    "If this continues, Home Assistant will block the app."
)
RESTART_STEPS = "The entry is gone from the block list. Restart Home Assistant to lift the block."

# Matches an HTTP 401 or 403 response line, curl error, status field, or Home Assistant's short body.
AUTH_RESPONSE_RE = re.compile(
    r"(?i)"
    r"(?:\bHTTP(?:/\d(?:\.\d)?)?\s+(?:Error\s+)?(?:401|403)\b"
    r"|\bHTTP(?:[ _]status)?(?:[ _]code)?\s*[:=]\s*(?:401|403)\b"
    r"|\b401:?\s+Unauthorized\b"
    r"|\b403:?\s+Forbidden\b"
    r"|\b(?:401|403) Client Error: (?:Unauthorized|Forbidden) for url:"
    r"|\breturned error:\s*(?:401|403)\b"
    r"|\bstatus(?:_code)?[\"']?\s*[:=]\s*(?:401|403)\b)"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_ip(value: Any) -> str | None:
    """Return a canonical IP string, or None when value is not an IP address."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


def _local_address(response: Any) -> str | None:
    """Return the local IP address of the response's socket, or None when unavailable."""
    raw = getattr(response, "raw", None)
    sock = getattr(getattr(raw, "_connection", None), "sock", None)
    if sock is None:
        fp = getattr(raw, "_fp", None)
        sock = getattr(getattr(getattr(fp, "fp", None), "raw", None), "_sock", None)
    if sock is None:
        return None
    try:
        peer = sock.getsockname()
    except OSError:
        return None
    if isinstance(peer, tuple) and peer and isinstance(peer[0], str):
        return _normalize_ip(peer[0])
    return None


def describe(state: str, address: str | None) -> tuple[str, str]:
    """Return (message, steps) for a state and optional IP address; empty strings when clear."""
    if state == "clear":
        return "", ""
    if state == "counted":
        return COUNTED_MESSAGE, ""
    if state == "restart_needed":
        return BLOCKED_MESSAGE, RESTART_STEPS
    if address:
        steps = (
            f"To lift the block, remove the entry for {address} from ip_bans.yaml in "
            "Home Assistant's configuration folder, then restart Home Assistant."
        )
    else:
        steps = (
            "To lift the block, remove this app's entry from ip_bans.yaml in "
            "Home Assistant's configuration folder, then restart Home Assistant."
        )
    return BLOCKED_MESSAGE, steps


class ManifestSession(requests.Session):
    def get_redirect_target(self, response: requests.Response) -> None:
        # Requests otherwise drains a redirect body even when allow_redirects is False.
        return None


def probe_manifest(url: str) -> tuple[int | None, str | None]:
    """GET /manifest.json without credentials or redirects; return (status, local_ip) or (None, None)."""
    target = url.rstrip("/") + "/manifest.json"
    deadline = time.monotonic() + PROBE_TIMEOUT[0] + PROBE_TIMEOUT[1]
    try:
        with ManifestSession() as client:
            client.trust_env = False
            with client.get(
                target,
                headers={},
                timeout=PROBE_TIMEOUT,
                allow_redirects=False,
                stream=True,
            ) as response:
                status = response.status_code
                if status not in (200, 403):
                    return None, None
                local_ip = _local_address(response)
                data = bytearray()
                for chunk in response.iter_content(4096):
                    data.extend(chunk)
                    if len(data) > PROBE_MAX_BYTES or time.monotonic() > deadline:
                        return None, None
                if status == 403 and bytes(data) != BAN_BODY:
                    return None, None
                return status, local_ip
    except Exception:
        return None, None


def read_self_ip(credential: str) -> str | None:
    """Return this app's ip_address from Supervisor's /addons/self/info, or None."""
    if not credential:
        return None
    data = core_address.get_json(SELF_INFO_URL, credential, PROBE_MAX_BYTES, timeout=SUPERVISOR_TIMEOUT)
    if not isinstance(data, dict) or data.get("result") != "ok" or not isinstance(data.get("data"), dict):
        return None
    return _normalize_ip(data["data"].get("ip_address"))


def read_ip_bans(address: str) -> bool | None:
    """Return True if address is in CONFIG_ROOT/ip_bans.yaml, False if absent, None if unreadable or invalid."""
    target = _normalize_ip(address)
    if target is None:
        return None
    path = CONFIG_ROOT / IP_BANS_FILE
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > IP_BANS_MAX_BYTES:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            raw = handle.read(IP_BANS_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw) > IP_BANS_MAX_BYTES:
        return None
    try:
        text = raw.decode("utf-8")
        parsed = yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError):
        return None
    if parsed is None:
        return None if any(line.strip() and not line.lstrip().startswith("#") for line in text.splitlines()) else False
    if not isinstance(parsed, dict):
        return None
    return any(_normalize_ip(key) == target for key in parsed)


def _notification_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and all(
        isinstance(entry.get(field), str) for field in ("created_at", "message", "notification_id")
    ) and "title" in entry and (entry["title"] is None or isinstance(entry["title"], str))


def read_counted(credential: str, address: str) -> bool:
    """Return whether Home Assistant's "Login attempt failed" notification names address; False when it cannot tell."""
    try:
        entries = ha_client.ws(credential, [{"type": "persistent_notification/get"}], LOGIN_READ_LIMITS)[0]
    except Exception as exc:
        print(f"Could not read Home Assistant's notifications: {type(exc).__name__}", flush=True)
        return False
    if isinstance(entries, list) and all(_notification_entry(entry) for entry in entries):
        message = next((entry.get("message") for entry in entries
                        if entry.get("notification_id") == LOGIN_NOTIFICATION_ID), "")
        # The message reads "... from HOST (ADDRESS). See the log for details."
        return any(_normalize_ip(word.strip(".,")) == address for word in re.split(r"[\s()]+", message))
    print("Home Assistant's notifications have an unknown shape.", flush=True)
    return False


def text_has_auth_response(text: Any) -> bool:
    """Return whether command output contains an HTTP 401 or 403 response."""
    return isinstance(text, str) and bool(AUTH_RESPONSE_RE.search(text))


def exchange_had_auth_response(activity: dict[str, Any] | None) -> bool:
    """Return whether the current exchange's command output recorded an HTTP 401 or 403 response."""
    if not isinstance(activity, dict):
        return False
    if activity.get("auth_response"):
        return True
    for step in activity.get("steps") or ():
        if isinstance(step, dict) and step.get("kind") == "command" and text_has_auth_response(step.get("output")):
            return True
    return False


class CoreAccess:
    """Track whether Home Assistant Core counts failed sign-ins from this app's direct IP address or has blocked it."""

    def __init__(
        self,
        state_path: Path | Callable[[], Path],
        *,
        probe: Callable[[str], tuple[int | None, str | None]] = probe_manifest,
        read_supervisor: Callable[[str], str | None] = read_self_ip,
        read_bans: Callable[[str], bool | None] = read_ip_bans,
        create_notification: Callable[[str, str, str], Any] = ha_client.create_persistent_notification,
        dismiss_notification: Callable[[str], Any] = ha_client.dismiss_persistent_notification,
        now: Callable[[], str] = _utc_now,
    ) -> None:
        self._state_path = state_path
        self._probe = probe
        self._read_supervisor = read_supervisor
        self._read_bans = read_bans
        self._create_notification = create_notification
        self._dismiss_notification = dismiss_notification
        self._now = now
        self.lock = threading.RLock()
        self._inflight = False
        self.state = "clear"
        self.address: str | None = None
        self.since: str | None = None
        self._load()

    def _path(self) -> Path:
        return self._state_path() if callable(self._state_path) else self._state_path

    def _load(self) -> None:
        try:
            path = self._path()
            if not path.is_file():
                return
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        state = data.get("state")
        if not isinstance(state, str) or state not in STATES:
            return
        address = _normalize_ip(data.get("address"))
        since = data.get("since") if isinstance(data.get("since"), str) and data.get("since") else None
        with self.lock:
            self.state = state
            self.address = None if state == "clear" else address
            self.since = None if state == "clear" else since

    def _save(self, snap: dict[str, Any]) -> None:
        record = {"state": snap["state"], "address": snap["address"], "since": snap["since"]}
        try:
            path = self._path()
            path.parent.mkdir(parents=True, exist_ok=True)
            task_store.atomic_json_write(path, record)
        except OSError:
            pass

    def _snapshot_locked(self) -> dict[str, Any]:
        message, steps = describe(self.state, self.address)
        return {
            "state": self.state,
            "message": message,
            "steps": steps,
            "address": self.address,
            "since": self.since,
        }

    def snapshot(self) -> dict[str, Any]:
        """Return the current state, words, address and timestamp for /status."""
        with self.lock:
            return self._snapshot_locked()

    def _notify(self, snap: dict[str, Any]) -> None:
        try:
            if snap["state"] == "clear":
                self._dismiss_notification(NOTIFICATION_ID)
            else:
                body = f"{snap['message']}\n\n{snap['steps']}".strip()
                title = COUNTED_TITLE if snap["state"] == "counted" else NOTIFICATION_TITLE
                self._create_notification(title, body, NOTIFICATION_ID)
        except Exception:
            pass

    def check(self, url: str | None, credential: str = "") -> dict[str, Any]:
        """Run at most one check at a time, waiting no longer than the overall deadline."""
        if not url:
            return self.snapshot()
        finished = threading.Event()
        deadline = time.monotonic() + CHECK_TIMEOUT
        with self.lock:
            if self._inflight:
                return self._snapshot_locked()
            self._inflight = True

        def run() -> None:
            try:
                self._check(url, credential, deadline)
            except Exception:
                pass
            finally:
                with self.lock:
                    self._inflight = False
                finished.set()

        try:
            threading.Thread(target=run, daemon=True).start()
            finished.wait(max(0, deadline - time.monotonic()))
        except Exception:
            with self.lock:
                self._inflight = False
        return self.snapshot()

    def _check(self, url: str, credential: str, deadline: float) -> None:
        try:
            status, local_raw = self._probe(url)
        except Exception:
            return self.snapshot()
        if status not in (200, 403) or time.monotonic() >= deadline:
            return

        local_ip = _normalize_ip(local_raw)
        own_address: str | None = None
        if credential and local_ip is not None:
            try:
                supervisor_ip = _normalize_ip(self._read_supervisor(credential))
            except Exception:
                supervisor_ip = None
            if supervisor_ip is not None and supervisor_ip == local_ip:
                own_address = local_ip
        new_address = own_address
        if status == 200:
            if own_address is not None and read_counted(credential, own_address):
                new_state = "counted"
            else:
                new_state = "clear"
                new_address = None
        elif own_address is None:
            new_state = "unknown"
        else:
            try:
                listed = self._read_bans(own_address)
            except Exception:
                listed = None
            if listed is True:
                new_state = "banned"
            elif listed is False:
                new_state = "restart_needed"
            else:
                new_state = "unknown"

        # The caller has its own wait limit. Keep a recognized response even if enrichment runs longer.
        with self.lock:
            previous_state = self.state
            if new_state == "clear":
                new_since = None
            elif previous_state != "clear" and self.since:
                new_since = self.since
            else:
                new_since = self._now()
            self.state = new_state
            self.address = new_address
            self.since = new_since
            snap = self._snapshot_locked()
            changed = new_state != previous_state
        self._save(snap)
        if changed and credential:
            self._notify(snap)
        return snap
