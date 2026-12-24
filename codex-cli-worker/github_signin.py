"""GitHub's device sign-in and the worker's private store: the errors, the HTTP wrapper, the credential folder.

The worker holds the credential in /data/github (0700, files 0600); github_access.py reads it from here, judges what
the sign-in means, runs git for Codex and answers the page. The device flow takes the public Client ID, the HTTP
wrapper and the success callback from its caller: this module imports nothing of the worker's own, and keeps no
state beyond the one sign-in the flow holds in memory.

Nothing here runs a model and nothing here logs: the token reaches only the credential file the store writes, and
every sentence this module raises is a fixed one that never quotes a token, a response body or a path.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

# GitHub's device sign-in: the two endpoints, the grant it asks for, and the bound on every request.
DEVICE_CODE_URL = "https://github.com/login/device/code"
ACCESS_TOKEN_URL = "https://github.com/login/oauth/access_token"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
HTTP_TIMEOUT = 10
# An approved sign-in that cannot be stored yet is tried again until its code expires, and at least this long.
APPROVAL_HOLD_SECONDS = 120
# F4: the shape of a repository name; valid_repository and the access check both read it.
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")


class GitHubError(Exception):
    """A fixed sentence for the owner or the agent; it never quotes a token or a response body."""


class Revoked(GitHubError):
    pass


class Unreachable(GitHubError):
    pass


class NeedsInstall(GitHubError):
    """GitHub approved the sign-in, and the App is not installed on a repository yet."""


class TryAgain(GitHubError):
    """The new sign-in could not be checked now (network or HTTP error); a later try may work."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds") if value else None


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    for form in ("%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            parsed = datetime.strptime(text.replace("Z", "+0000") if form.endswith("%z") else text, form)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def valid_repository(value: Any) -> str:
    if not isinstance(value, str) or not REPOSITORY_RE.fullmatch(value) or ".." in value or value.endswith(".git"):
        raise GitHubError("Use a repository name of the form owner/repository.")
    return value


class Store:
    """/data/github: credential.json (the token, 0600) and state.json (no secret)."""

    def __init__(self, root: Path | Callable[[], Path]):
        self._root = root
        self.lock = threading.RLock()

    @property
    def root(self) -> Path:
        return Path(self._root() if callable(self._root) else self._root)

    @property
    def credential_path(self) -> Path:
        return self.root / "credential.json"

    @property
    def state_path(self) -> Path:
        return self.root / "state.json"

    def ensure(self) -> None:
        if self.root.is_symlink():
            raise OSError("The GitHub folder was replaced by a link.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _write(self, path: Path, value: Any) -> None:
        self.ensure()
        temporary = path.with_name(path.name + ".tmp")
        temporary.unlink(missing_ok=True)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            if path.is_symlink():
                return None
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def write_credential(self, kind: str, token: str, expires_at: str | None) -> None:
        with self.lock:
            self._write(self.credential_path, {"kind": kind, "token": token, "created_at": iso(utc_now()),
                                               "expires_at": expires_at})

    def read_credential(self) -> dict[str, Any] | None:
        with self.lock:
            value = self._read(self.credential_path)
        if not value or not isinstance(value.get("token"), str) or value.get("kind") not in ("app", "token"):
            return None
        return value

    def restore_credential(self, credential: dict[str, Any] | None) -> None:
        """Put back what read_credential gave, after a new sign-in could not be stored completely."""
        with self.lock:
            if credential:
                self._write(self.credential_path, credential)
            else:
                self.credential_path.unlink(missing_ok=True)

    def read_token(self) -> str | None:
        credential = self.read_credential()
        return credential["token"] if credential else None

    def read_state(self) -> dict[str, Any]:
        with self.lock:
            return self._read(self.state_path) or {}

    def write_state(self, value: dict[str, Any]) -> None:
        with self.lock:
            self._write(self.state_path, value)

    def clear(self) -> None:
        with self.lock:
            for path in (self.credential_path, self.state_path,
                         self.credential_path.with_name("credential.json.tmp"),
                         self.state_path.with_name("state.json.tmp")):
                path.unlink(missing_ok=True)


class Http:
    """A small requests wrapper: no proxies from the environment, JSON only, bounded time."""

    def __init__(self, session=None):
        self._session = session

    def session(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
            self._session.trust_env = False
        return self._session

    @staticmethod
    def _api_headers(token):
        return {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": "Bearer " + token, "User-Agent": "codex-for-home-assistant"}

    def get(self, url, token, params=None):
        return self.session().get(url, headers=self._api_headers(token), params=params, timeout=HTTP_TIMEOUT,
                                  allow_redirects=False)

    def post_json(self, url, token, value):
        """A POST to GitHub's API with the sign-in; post below is for the device sign-in and sends no token."""
        return self.session().post(url, headers=self._api_headers(token), json=value, timeout=HTTP_TIMEOUT,
                                   allow_redirects=False)

    def post(self, url, data):
        headers = {"Accept": "application/json", "User-Agent": "codex-for-home-assistant"}
        return self.session().post(url, data=data, headers=headers, timeout=HTTP_TIMEOUT, allow_redirects=False)


def _json(response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


class DeviceFlow:
    """GitHub's device sign-in for a GitHub App: only the public Client ID is used.

    GitHub gives the token once. The flow holds it, in memory only, until on_success stored it or refused it for
    good; on NeedsInstall and TryAgain it tries again at each interval, up to the deadline. on_success also gets
    the `cancelled` event, to look at it once more just before it stores.
    """

    def __init__(self, http, client_id: str, on_success: Callable[[str, threading.Event], None],
                 sleep: Callable[[float], bool] | None = None):
        self.http = http
        self.client_id = client_id
        self.on_success = on_success
        self.cancelled = threading.Event()
        self.sleep = sleep or (lambda seconds: self.cancelled.wait(seconds))
        self.device_code = ""
        self.token = ""  # held after the approval; never in `public`, a log or a file
        self.interval = 5
        self.deadline = 0.0
        self.public: dict[str, Any] = {"status": "idle", "user_code": "", "verification_uri": "", "expires_at": None,
                                       "error": ""}

    def start(self) -> dict[str, Any]:
        if not self.client_id:
            raise GitHubError("No GitHub App Client ID is set. Set the add-on option github_client_id.")
        response = self.http.post(DEVICE_CODE_URL, {"client_id": self.client_id})
        body = _json(response) if response.status_code == 200 else None
        if not isinstance(body, dict) or not body.get("device_code") or not body.get("user_code"):
            reason = body.get("error") if isinstance(body, dict) else ""
            raise GitHubError("GitHub did not start a sign-in" + (f" ({reason})" if reason in (
                "device_flow_disabled", "incorrect_client_credentials", "unauthorized_client") else "") + ".")
        self.device_code = str(body["device_code"])
        self.interval = max(int(body.get("interval") or 5), 1)
        expires_in = max(int(body.get("expires_in") or 900), 1)
        self.deadline = time.monotonic() + expires_in
        uri = str(body.get("verification_uri") or "https://github.com/login/device")
        if not uri.startswith("https://github.com/"):
            uri = "https://github.com/login/device"
        self.public = {"status": "waiting_for_user", "user_code": str(body["user_code"])[:16], "verification_uri": uri,
                       "expires_at": iso(utc_now() + timedelta(seconds=expires_in)), "error": ""}
        return dict(self.public)

    def finish(self, status: str, error: str = "") -> None:
        if self.cancelled.is_set() and status != "completed":  # what a canceled flow ran into no longer matters
            status, error = "canceled", ""
        self.device_code = ""
        self.token = ""
        self.public = {**self.public, "status": status, "user_code": "" if status != "waiting_for_user" else
                       self.public.get("user_code", ""), "error": error}

    def poll_once(self) -> bool:
        """One poll; returns True while the flow should keep waiting."""
        if self.cancelled.is_set():
            self.finish("canceled")
            return False
        try:
            return self._use_token() if self.token else self._ask_token()
        except Exception:  # for example a store that cannot write; its text could quote a path or a value
            self.finish("failed", "The add-on could not finish the sign-in. Get a new code to try again.")
            return False

    def _ask_token(self) -> bool:
        """Ask GitHub whether the code was approved; the poll after the deadline is the last one."""
        last = time.monotonic() >= self.deadline
        try:
            response = self.http.post(ACCESS_TOKEN_URL, {"client_id": self.client_id, "device_code": self.device_code,
                                                         "grant_type": DEVICE_GRANT})
            body = _json(response)
        except Exception:
            body = None  # a network hiccup: keep polling until the code expires
        body = body if isinstance(body, dict) else {}
        token = body.get("access_token")
        if isinstance(token, str) and token:
            self.token = token
            self.deadline = max(self.deadline, time.monotonic() + APPROVAL_HOLD_SECONDS)
            return self._use_token()
        error = body.get("error")
        if error == "slow_down":
            self.interval += 5
        # No error and no token is not an answer of the sign-in (a 5xx page), so it says nothing about the code.
        waiting = not error or error in ("authorization_pending", "slow_down")
        if waiting and not last:
            return True
        if waiting or error == "expired_token":
            self.finish("expired", "The code expired before it was entered on GitHub.")
        elif error == "access_denied":
            self.finish("failed", "The sign-in was refused on GitHub.")
        elif error == "device_flow_disabled":
            self.finish("failed", "The GitHub App does not allow device sign-in.")
        else:
            self.finish("failed", "GitHub did not complete the sign-in.")
        return False

    def _use_token(self) -> bool:
        """Check and store the held token; the try after the deadline is the last one."""
        last = time.monotonic() >= self.deadline
        try:
            self.on_success(self.token, self.cancelled)
        except (NeedsInstall, TryAgain) as exc:
            if last:
                self.finish("failed", str(exc))
                return False
            if isinstance(exc, NeedsInstall) and not self.cancelled.is_set():
                self.public = {**self.public, "status": "needs_install", "user_code": "", "error": str(exc)}
            return True
        except GitHubError as exc:
            self.finish("failed", str(exc))
            return False
        self.finish("completed")
        return False

    def run(self) -> None:
        while not self.sleep(self.interval):
            if not self.poll_once():
                return
        self.finish("canceled")

    def cancel(self) -> None:
        self.cancelled.set()
