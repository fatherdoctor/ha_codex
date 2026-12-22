"""The add-on's GitHub sign-in: the stored credential, the device sign-in, the access check and git for Codex.

The worker holds the credential in /data/github (0700, files 0600). Codex never reads it: the folder is masked
in every sandbox (codex-bwrap), and Codex reaches GitHub only through the `github_git` tool, which asks the
worker over a local socket. The worker runs git itself with an askpass helper, so the token is never in an
argument list, an environment, a remote URL or a log. Every push runs the bundled push guard first.

Nothing here runs a model. Only state names and HTTP status codes are logged, never a response body.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from app_paths import CONFIG_ROOT
import github_local
import github_options
from github_options import PERMISSION_LEVELS

# The Client ID of the public GitHub App "Codex for Home Assistant". It is public by design (GitHub's device
# sign-in needs nothing else); the add-on option `github_client_id` overrides it for an owner's own App.
# "Codex for Home Assistant", registered under fatherdoctor; no client secret or private key exists.
GITHUB_CLIENT_ID = "Iv23liyct2Akj5MXK0eF"
GITHUB_CHECK_SECONDS = 3600
NEAR_EXPIRY_DAYS = 7
FAILURES_BEFORE_FAILED = 3
# The least the App needs; more is allowed and never reported as a problem.
MINIMUM_PERMISSIONS = {"contents": "write", "metadata": "read"}
API = "https://api.github.com"
DEVICE_CODE_URL = "https://github.com/login/device/code"
ACCESS_TOKEN_URL = "https://github.com/login/oauth/access_token"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
APP_REVOKE_URL = "https://github.com/settings/apps/authorizations"
TOKEN_REVOKE_URL = "https://github.com/settings/tokens"
# GitHub's own pages start here. An App installation's Configure page (its html_url) is where the owner adds
# repositories; the page links to it only when GitHub gave an address on github.com.
GITHUB_WEB = "https://github.com/"
HTTP_TIMEOUT = 10
# An approved sign-in that cannot be stored yet is tried again until its code expires, and at least this long.
APPROVAL_HOLD_SECONDS = 120
GIT_TIMEOUT_SECONDS = 300
GIT_STALL_SECONDS = 60
REPLY_LIMIT = 8000
GUARD_PATH = "/usr/share/ha_codex/push_guard.py"
ASKPASS_PATH = "/usr/local/bin/codex-github-askpass"
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
CA_DIR = "/etc/ssl/certs"
# The operations that read from GitHub's API (github_api.py): the owner's switch each needs, and what it takes.
READS = {
    "pr_list": ("pull_requests", {"repository"}), "pr_view": ("pull_requests", {"repository", "number"}),
    "issue_list": ("issues", {"repository"}), "issue_view": ("issues", {"repository", "number"}),
    "checks": ("actions_read", {"repository", "ref"}),
}
# The operations that write a text on GitHub, in the same form; pr_open also takes draft.
WRITES = {
    "pr_open": ("pull_requests", {"repository", "head", "base", "title", "body"}),
    "pr_comment": ("pull_requests", {"repository", "number", "body"}),
    "issue_open": ("issues", {"repository", "title", "body"}),
    "issue_comment": ("issues", {"repository", "number", "body"}),
}
OPERATIONS = ("repos", "fetch", "pull", "push", "clone", "link", *READS, *WRITES)
# All that a Read only chat can use. A new operation is refused there until it is added here.
READ_ONLY_OPERATIONS = ("repos", "fetch", *READS)
BAD_STATES = ("near_expiry", "expired", "revoked", "access_changed", "failed")
STATE_WORDS = {
    "ok": "working", "near_expiry": "expires within 7 days", "expired": "expired",
    "revoked": "refused by GitHub (revoked)", "access_changed": "has no repository that it can read and write",
    "failed": "cannot be checked", "disconnected": "not connected",
}
# States in which git may still work: each repository is then judged on its own.
USABLE_STATES = ("ok", "near_expiry", "access_changed")
# A sign-in in one of these states may still work: a check that failed says nothing about the sign-in itself.
KEPT_STATES = (*USABLE_STATES, "failed")
# What a repository's line says. NOT_TESTED: the account may push, and GitHub does not say whether the token may.
READ_AND_WRITE, READ_ONLY, NOT_TESTED = "Read and write", "Read only", "Not tested"
NO_REPO_SCOPE = "no repo scope"
# A token's repositories are listed up to this number (ten pages of 100).
REPOSITORY_LIMIT = 1000
# GitHub's refusal of the push itself; a rejected branch or workflow file does not match.
PUSH_REFUSED_RE = re.compile(r"Write access to repository not granted|Permission to \S+ denied"
                             r"|requested URL returned error: 403")

# F4: names Codex passes are checked before they reach git.
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
FOLDER_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")
CLASSIC_PREFIX = "ghp_"
TOKEN_RE = re.compile(r"^(?:github_pat_[A-Za-z0-9_]{20,255}|ghp_[A-Za-z0-9]{36,255})$")

# F1: the only repository settings a credentialed git command runs with. Anything else (a hook path, a filter,
# fsmonitor, a credential helper, a push URL, an include, a URL rewrite, a proxy) refuses the operation.
ALLOWED_CONFIG_KEYS = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks", "remote.origin.url", "remote.origin.fetch", "user.name",
    "user.email", "pull.ff", "pull.rebase",
})
BRANCH_CONFIG_RE = re.compile(r"^branch\.[^\n]+\.(?:remote|merge)$")
# Set for every git child through the environment, so the guard's own git calls get them too. They win over the
# repository's settings, so a setting planted after the check still cannot run a hook, a monitor or a helper.
CONFIG_OVERRIDES = (
    ("core.hooksPath", "/dev/null"),
    ("core.fsmonitor", "false"),
    ("credential.helper", ""),
    ("credential.useHttpPath", "false"),
    ("core.sshCommand", "false"),
    ("protocol.allow", "never"),
    ("protocol.https.allow", "always"),
    ("http.sslVerify", "true"),
    ("submodule.recurse", "false"),
    ("fetch.recurseSubmodules", "false"),
    ("push.recurseSubmodules", "no"),
    ("core.pager", "cat"),
    ("remote.origin.proxy", ""),
    # SG1: a transport setting planted in the task's .git/config after the check. The trust anchor is the one that
    # matters: GIT_SSL_CAINFO and GIT_SSL_CAPATH (env) are applied after every config form, http.<url>.* included,
    # so a planted CA file or folder is never trusted and a redirected connection cannot pass as github.com.
    ("http.sslCAInfo", ""),
    ("http.sslCAPath", ""),
    ("http.proxy", ""),
    ("http.extraHeader", ""),  # an empty value resets the list
    ("http.cookieFile", ""),
    ("http.saveCookies", "false"),
    # Resets a planted list on newer git only (git 2.43 keeps it); the CA pin above is what is relied on.
    ("http.curloptResolve", ""),
)
GUARD_ADVICE_RE = re.compile(r"^push_guard: \d+ finding\(s\); push refused\..*$", re.M)
# The same least lengths as TOKEN_RE, so every token the worker accepts is also one it removes from a text.
GITHUB_TOKEN_RE = re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,}")

# Scans exactly what the guard's --push route will read (its own hook_lines/pushed_ranges/changes), in a child
# process with the worker's git environment, and counts added lines that carry an allow mark (F3).
ALLOW_SCAN = r"""
import sys
sys.path.insert(0, sys.argv[1])
import push_guard as guard
repo, remote, spec = sys.argv[2], sys.argv[3], sys.argv[4]
lines, _ = guard.hook_lines(repo, remote, [spec])
ranges, _, _ = guard.pushed_ranges(repo, remote, lines)
hits = 0
for rng in ranges:
    for _path, _n, line in guard.changes(repo, rng):
        if isinstance(line, str) and "guard: allow" in line:
            hits += 1
print(hits)
"""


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


def valid_branch(value: Any) -> str:
    """A plain branch name: no leading +, :, - or dot, no .., no refspec or option."""
    if (not isinstance(value, str) or not BRANCH_RE.fullmatch(value) or ".." in value or "//" in value
            or value.endswith(("/", ".", ".lock")) or "/." in value or "@{" in value):
        raise GitHubError("Use a plain branch name (letters, digits, dot, dash, underscore and slash).")
    proc = subprocess.run(["git", "check-ref-format", "--branch", value], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=10, env=_plain_env())
    if proc.returncode != 0 or proc.stdout.strip() != value:
        raise GitHubError("Use a plain branch name (letters, digits, dot, dash, underscore and slash).")
    return value


def valid_folder(value: Any) -> str:
    if not isinstance(value, str) or not FOLDER_RE.fullmatch(value) or ".." in value or value.startswith("-"):
        raise GitHubError("Use one folder name: letters, digits, dot, dash and underscore; no slash, no .., "
                          "and no leading dot.")
    return value


def redact_token(text: str, token: str | None = None) -> str:
    if token:
        text = text.replace(token, "[redacted]")
    return GITHUB_TOKEN_RE.sub("[redacted]", text)


def _plain_env() -> dict[str, str]:
    """No worker secret and no user git configuration; only what git needs to run."""
    return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/nonexistent", "LANG": "C.UTF-8",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0"}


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


def _paged(http, url, token, key=None, pages=REPOSITORY_LIMIT // 100) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        response = http.get(url, token, params={"per_page": 100, "page": page})
        if response.status_code == 401:
            raise Revoked("GitHub refused the stored sign-in.")
        if response.status_code != 200:
            raise GitHubError(f"GitHub answered HTTP {response.status_code}.")
        body = _json(response)
        chunk = body.get(key) if key and isinstance(body, dict) else body
        if not isinstance(chunk, list):
            raise GitHubError("GitHub sent an answer the add-on cannot read.")
        items.extend(item for item in chunk if isinstance(item, dict))
        if len(chunk) < 100:
            break
    return items


def _repo_entry(item: dict[str, Any]) -> dict[str, Any] | None:
    name = item.get("full_name")
    if not isinstance(name, str) or not REPOSITORY_RE.fullmatch(name):
        return None
    permissions = item.get("permissions") if isinstance(item.get("permissions"), dict) else {}
    # An archived repository takes no push from anybody.
    push = bool(permissions.get("push")) and not item.get("archived")
    return {"full_name": name, "private": bool(item.get("private")), "push": push,
            "access": READ_AND_WRITE if push else READ_ONLY}


def token_type(credential: dict[str, Any] | None) -> str | None:
    """"classic" or "fine_grained" for a pasted token, None for the App's sign-in."""
    if not credential or credential.get("kind") != "token":
        return None
    return "classic" if str(credential.get("token") or "").startswith(CLASSIC_PREFIX) else "fine_grained"


def _token_entry(item: dict[str, Any], scopes: set[str] | None) -> dict[str, Any] | None:
    """One repository of a pasted token. scopes: a classic token's scopes; None for a fine-grained token.

    `permissions.push` describes the signed-in user. A classic token's scopes say what the token adds to that. For a
    fine-grained token nothing in GitHub's documents says it without a write: no response header names its
    permissions, and the answer of `info/refs?service=git-receive-pack` to a token that may only read is not
    documented. So a repository the user may push to is "Not tested" until the first push decides (record_push).
    """
    entry = _repo_entry(item)
    if not entry or not entry["push"]:
        return entry
    if scopes is None:
        entry["access"] = NOT_TESTED
    elif "repo" not in scopes and ("public_repo" not in scopes or entry["private"]):
        entry.update(push=False, access=READ_ONLY)
    return entry


def same_account(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Whether two states are of one GitHub account, by its id: a login can be renamed and taken by someone else."""
    ids = [(state.get("account") or {}).get("id") for state in (first, second)]
    return ids[0] is not None and ids[0] == ids[1]


def with_pushes(repositories: list[dict[str, Any]], pushes: dict[str, str]) -> list[dict[str, Any]]:
    """The entries with what a push has shown. A refused one stays usable: it still pulls, and a push tests it again."""
    result = []
    for repo in repositories:
        verdict = pushes.get(repo["full_name"].lower())
        if verdict and (repo.get("push") or repo.get("refused")):
            allowed = verdict == "write"
            repo = {**repo, "push": allowed, "refused": not allowed, "access": READ_AND_WRITE if allowed else READ_ONLY}
        result.append(repo)
    return result


def access_word(repo: dict[str, Any], kind: str | None) -> str:
    """The stored word; an entry from before 0.6 has none, and says about a token only what the user may do."""
    if repo.get("access") in (READ_AND_WRITE, READ_ONLY, NOT_TESTED):
        return repo["access"]
    if not repo.get("push"):
        return READ_ONLY
    return NOT_TESTED if kind == "token" else READ_AND_WRITE


def configure_url(installation: dict[str, Any]) -> str:
    """The installation's Configure page on github.com, where its owner picks the repositories; "" if none."""
    url = installation.get("html_url")
    return url if isinstance(url, str) and url.startswith(GITHUB_WEB) and len(url) <= 300 else ""


def add_repositories_url(state: dict[str, Any]) -> str:
    """The first stored installation's Configure page, for the page's Add repositories link; "" if none."""
    for installation in state.get("installations") or []:
        if isinstance(installation, dict) and configure_url({"html_url": installation.get("configure_url")}):
            return installation["configure_url"]
    return ""


def _inspect_token(http, token: str, live: dict[str, Any], scopes: set[str] | None, token_repository: str | None,
                   watched: list[str]) -> dict[str, Any]:
    """List the token inventory, keeping individually checked repositories beyond the page limit.

    live["unread"] names the ones GitHub gave no verdict on (a 5xx or 429): only a 403 or 404 says that the token
    does not reach a repository.
    """
    unread: dict[str, int] = {}

    def read(name: str) -> tuple[Any, dict[str, Any] | None]:
        response = http.get(f"{API}/repos/{name}", token)
        if response.status_code == 401:
            raise Revoked("GitHub refused the stored sign-in.")
        if response.status_code != 200:
            if response.status_code not in (403, 404):
                unread[name] = response.status_code
            return response, None
        return response, _token_entry(_json(response) or {}, scopes) or {
            "full_name": name, "private": True, "push": False, "access": READ_ONLY}

    found: dict[str, dict[str, Any]] = {}
    problem = None
    if token_repository:
        repository = valid_repository(token_repository)
        response, entry = read(repository)
        live["expires_at"] = live["expires_at"] or iso(
            parse_time(response.headers.get("GitHub-Authentication-Token-Expiration", "")))
        if entry:
            found[entry["full_name"].lower()] = entry
        else:
            problem = f"the token cannot read {repository} (HTTP {response.status_code})"
    items = _paged(http, API + "/user/repos", token)
    for item in items:
        entry = _token_entry(item, scopes)
        if entry:
            found[entry["full_name"].lower()] = entry
    live["repositories_capped"] = len(items) >= REPOSITORY_LIMIT
    if live["repositories_capped"]:
        for name in watched:
            if name.lower() not in found:
                entry = read(name)[1]
                if entry:
                    found[entry["full_name"].lower()] = entry
    live["repositories"] = sorted(found.values(), key=lambda r: r["full_name"].lower())
    live["unread"] = {name: code for name, code in unread.items() if name.lower() not in found}
    if not any(entry["push"] for entry in found.values()):
        live["permission_problem"] = NO_REPO_SCOPE if scopes is not None and "repo" not in scopes else problem
    return live


def inspect_access(http, token: str, kind: str, token_repository: str | None = None,
                   watched: list[str] | None = None) -> dict[str, Any]:
    """Read what the credential reaches now. Raises Revoked on a 401, Unreachable on a network error.

    F2: repository `permissions` describe the signed-in user, not the credential, so `admin` is never used.
    Each repository gets its own entry with what works there. permission_problem is set only when none is
    writable. More permissions or more repositories are never a problem.
    """
    try:
        response = http.get(API + "/user", token)
        if response.status_code == 401:
            raise Revoked("GitHub refused the stored sign-in.")
        if response.status_code != 200:
            raise GitHubError(f"GitHub answered HTTP {response.status_code} for the account.")
        user = _json(response) or {}
        live: dict[str, Any] = {"account": {"login": str(user.get("login") or ""), "id": user.get("id")},
                                "expires_at": None, "permission_problem": None, "permissions": None,
                                "repositories": [], "repositories_capped": False}
        if kind == "app":
            installations = _paged(http, API + "/user/installations", token, key="installations")
            live["installations"] = []
            permissions: dict[str, str] = {}
            repositories: dict[str, dict[str, Any]] = {}
            for installation in installations:
                inst_id = installation.get("id")
                if not isinstance(inst_id, int):
                    continue
                inst_permissions = installation.get("permissions") if isinstance(installation.get("permissions"), dict) else {}
                live["installations"].append({"id": inst_id, "account": str((installation.get("account") or {}).get("login") or ""),
                                              "permissions": dict(inst_permissions),
                                              "configure_url": configure_url(installation)})
                for name, level in inst_permissions.items():
                    # The highest level any installation grants, so a narrower second installation hides nothing.
                    if PERMISSION_LEVELS.get(str(level), 0) >= PERMISSION_LEVELS.get(permissions.get(str(name)), 0):
                        permissions[str(name)] = str(level)
                # A repository belongs to one installation, so that installation alone says whether the App can
                # push to it; the highest level above would pass one whose installation kept Contents read.
                can_write = permission_problem(inst_permissions) is None
                items = _paged(http, f"{API}/user/installations/{inst_id}/repositories", token, key="repositories")
                live["repositories_capped"] = live["repositories_capped"] or len(items) >= REPOSITORY_LIMIT
                for item in items:
                    entry = _repo_entry(item)
                    if entry:
                        entry["installation"] = inst_id  # whose permissions count for the owner's options
                        if not can_write:
                            entry.update(push=False, access=READ_ONLY)
                        repositories[entry["full_name"].lower()] = entry
            live["permissions"] = permissions or None
            live["repositories"] = sorted(repositories.values(), key=lambda r: r["full_name"].lower())
            live["permission_problem"] = permission_problem(permissions if installations else None)
            return live
        live["expires_at"] = iso(parse_time(response.headers.get("GitHub-Authentication-Token-Expiration", "")))
        # GitHub documents X-OAuth-Scopes as the scopes a token has; only a classic token has scopes.
        scopes = {part.strip() for part in response.headers.get("X-OAuth-Scopes", "").split(",") if part.strip()} \
            if token.startswith(CLASSIC_PREFIX) else None
        return _inspect_token(http, token, live, scopes, token_repository, watched or [])
    except (Revoked, GitHubError):
        raise
    except Exception as exc:  # requests' connection and timeout errors, without their text
        raise Unreachable("GitHub could not be reached.") from exc


def permission_problem(permissions: dict[str, str] | None) -> str | None:
    """The App's installations must hold at least Contents write and Metadata read; more is not a problem."""
    if permissions is None:
        return "the App is not installed on any repository"
    if PERMISSION_LEVELS.get(permissions.get("metadata"), 0) < PERMISSION_LEVELS[MINIMUM_PERMISSIONS["metadata"]]:
        return "no Metadata read"
    contents = PERMISSION_LEVELS.get(permissions.get("contents"), 0)
    if contents < PERMISSION_LEVELS[MINIMUM_PERMISSIONS["contents"]]:
        return "read only" if contents else "no Contents access"
    return None


def stored_repositories(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [repo for repo in state.get("repositories") or []
            if isinstance(repo, dict) and isinstance(repo.get("full_name"), str)]


def writable_names(repositories: list[dict[str, Any]]) -> set[str]:
    """Lower-case names of the repositories a push may go to, the not tested ones included."""
    return {repo["full_name"].lower() for repo in repositories if repo.get("push")}


def lost_names(repositories: list[dict[str, Any]], watched: list[str]) -> list[str]:
    """The watched repositories that are still reached and no longer writable."""
    reached = {repo["full_name"].lower() for repo in repositories}
    return [name for name in watched if name.lower() in reached - writable_names(repositories)]


def picked_repositories(state: dict[str, Any]) -> list[str]:
    """The repositories the owner lets Codex use. A connection from before the pick existed has no list of its
    own: there, every repository it was connected with is one."""
    names = state.get("picked")
    if not isinstance(names, list):
        names = (state.get("expected") or {}).get("repositories") or []
    return [name for name in names if isinstance(name, str)]


def watched_repositories(state: dict[str, Any]) -> list[str]:
    """The repositories whose loss the page shows: the ones git works with, and the ones the owner picked."""
    names = {name.lower(): name for name in picked_repositories(state)}
    names.update({name.lower(): name for name in working_repositories(state)})
    return list(names.values())


def usable_repositories(state: dict[str, Any]) -> list[str]:
    """Picked and writable, or picked and refused at its last push (it still pulls, and the next push tests it)."""
    picked = {name.lower() for name in picked_repositories(state)}
    return [repo["full_name"] for repo in stored_repositories(state)
            if repo["full_name"].lower() in picked and (repo.get("push") or repo.get("refused"))]


def can_accept(state: dict[str, Any]) -> bool:
    """Whether Accept has something to do: a new repository to pick, or a lost one to stop watching."""
    current = (state.get("last_check") or {}).get("state")
    repositories = stored_repositories(state)
    return bool(current in USABLE_STATES and writable_names(repositories) and not state.get("permission_problem") and (
        current == "access_changed" or state.get("extra") or state.get("missing")
        or lost_names(repositories, watched_repositories(state))))


def next_step(state: dict[str, Any], credential: dict[str, Any] | None) -> str:
    """The one step that corrects a sign-in with no writable repository; "" in every other state."""
    if not credential or (state.get("last_check") or {}).get("state") != "access_changed":
        return ""
    repositories = stored_repositories(state)
    kind = token_type(credential)
    if kind is None:
        if not state.get("installations"):
            return "Install the GitHub App on a repository that you can write to."
        return "On GitHub, give the App Contents read and write on a repository that you can write to."
    if kind == "classic":
        if state.get("permission_problem") == NO_REPO_SCOPE:
            return "On GitHub, add the repo scope to this token."
        return "On GitHub, get write access to a repository for this account."
    step = "On GitHub, give this token Contents read and write on a repository that you can write to."
    return step + (" The next push tests it again." if any(repo.get("refused") for repo in repositories) else "")


def working_repositories(state: dict[str, Any]) -> list[str]:
    """The repositories the add-on works with: the one named with a token, and each one git used through the add-on."""
    names = [state["token_repository"]] if isinstance(state.get("token_repository"), str) else []
    for name in state.get("working") or []:
        if isinstance(name, str) and name.lower() not in {item.lower() for item in names}:
            names.append(name)
    return names


def judge(live: dict[str, Any], expected: dict[str, Any], working: list[str],
          now: datetime | None = None, watched: list[str] | None = None) -> dict[str, Any]:
    """Judge the sign-in across the inventory and track losses on watched repositories."""
    now = now or utc_now()
    watched = working if watched is None else watched
    live_repos = {repo["full_name"].lower(): repo for repo in live.get("repositories") or []}
    writable = writable_names(list(live_repos.values()))
    expected_names = {name.lower() for name in expected.get("repositories") or []}
    missing = sorted(name for name in watched if name.lower() not in live_repos)
    extra = sorted(repo["full_name"] for key, repo in live_repos.items() if key not in expected_names)
    expires = parse_time(live.get("expires_at"))
    problem = live.get("permission_problem")
    if writable:
        problem = None
    elif not problem:
        problem = "read only" if live_repos else "no repository is reached"
    loss = "read only" if lost_names(list(live_repos.values()), watched) else "repositories removed" if missing else ""
    if expires and expires <= now:
        state, reason = "expired", "the sign-in has expired"
    elif problem:
        state, reason = "access_changed", problem
    elif expires and expires - now <= timedelta(days=NEAR_EXPIRY_DAYS):
        state, reason = "near_expiry", "the sign-in expires within 7 days"
    else:
        state, reason = "ok", loss
    return {"state": state, "reason": reason, "missing": missing, "extra": extra, "problem": problem}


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


class GitRunner:
    """Run git for the agent with the stored credential, only in a checked repository under CONFIG_ROOT."""

    def __init__(self, token_reader: Callable[[], str | None], connected: Callable[[], list[str]],
                 config_root: Path = CONFIG_ROOT, askpass: str = ASKPASS_PATH, guard: str = GUARD_PATH,
                 protected: tuple[str, ...] = (".storage", ".git/hooks"), python: str = sys.executable,
                 share_root: Path = Path("/share"), protected_share: tuple[str, ...] = ("HomeAssistant",),
                 used: Callable[[str], Any] = lambda _name: None,
                 pushed: Callable[[str, bool], Any] = lambda _name, _accepted: None):
        self.token_reader = token_reader
        self.connected = connected
        self.pushed = pushed  # told whether GitHub took or refused a push to a repository
        self.used = used  # told each repository git works with here, so the check and the page know them
        self.config_root = Path(config_root)
        self.share_root = Path(share_root)
        self.protected_share = protected_share
        self.askpass = askpass
        self.guard = guard
        self.protected = protected
        self.python = python

    def env(self, credentialed: bool = True) -> dict[str, str]:
        env = _plain_env()
        env["GIT_HTTP_LOW_SPEED_LIMIT"] = "1000"
        env["GIT_HTTP_LOW_SPEED_TIME"] = str(GIT_STALL_SECONDS)
        if os.path.exists(CA_BUNDLE):
            env["GIT_SSL_CAINFO"] = CA_BUNDLE
        if os.path.isdir(CA_DIR):
            env["GIT_SSL_CAPATH"] = CA_DIR
        if credentialed:
            env["GIT_ASKPASS"] = self.askpass
            env["SSH_ASKPASS"] = self.askpass
        env["GIT_CONFIG_COUNT"] = str(len(CONFIG_OVERRIDES))
        for index, (key, value) in enumerate(CONFIG_OVERRIDES):
            env[f"GIT_CONFIG_KEY_{index}"] = key
            env[f"GIT_CONFIG_VALUE_{index}"] = value
        return env

    def _git(self, repo: Path, *args: str, credentialed: bool = False, timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *args], env=self.env(credentialed), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)

    def roots(self) -> list[tuple[Path, tuple[str, ...]]]:
        """The two places git work may happen, each resolved, with its protected folders."""
        return [(self.share_root.resolve(), self.protected_share), (self.config_root.resolve(), self.protected)]

    def inside(self, resolved: Path) -> Path:
        """Refuse a resolved path outside /share and CONFIG_ROOT, or in a protected folder; return its root."""
        for root, protected in self.roots():
            if resolved == root or root in resolved.parents:
                relative = resolved.relative_to(root).as_posix() if resolved != root else ""
                if any(relative == item or relative.startswith(item + "/") for item in protected):
                    raise GitHubError("That folder is protected.")
                return root
        raise GitHubError("The repository must be under /share or /homeassistant.")

    def repository_path(self, value: Any) -> Path:
        """A work tree under /share or CONFIG_ROOT (links resolved first) with a real .git folder, not protected.

        A relative path is refused, not read against a base: Codex starts in its working folder (/media/.agents/codex),
        so "." read against CONFIG_ROOT could name the configuration repository instead of the one Codex means.
        """
        if not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value:
            raise GitHubError("Give the path of a git work tree under /share or /homeassistant.")
        if not value.startswith("/"):
            raise GitHubError("Give the full path of the work tree, starting with /, for example /share/house_repo.")
        resolved = Path(os.path.realpath(value))
        self.inside(resolved)
        dot_git = resolved / ".git"
        if dot_git.is_symlink() or not dot_git.is_dir():
            raise GitHubError("That folder is not a git work tree with its own .git folder.")
        proc = self._git(resolved, "rev-parse", "--show-toplevel")
        if proc.returncode != 0 or Path(proc.stdout.strip()).resolve() != resolved:
            raise GitHubError("That folder is not the top of a git work tree.")
        return resolved

    def check_config(self, repo: Path) -> None:
        """F1: refuse a repository whose settings could run a command, redirect a push or hand out the token."""
        env = _plain_env()
        proc = subprocess.run(["git", "-C", str(repo), "config", "--list", "--show-scope", "--includes", "-z"],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        if proc.returncode not in (0, 1):
            raise GitHubError("The repository's git settings could not be read.")
        refused: list[str] = []
        urls = 0
        fields = proc.stdout.split("\x00")
        if fields and fields[-1] == "":
            fields.pop()
        if len(fields) % 2:
            raise GitHubError("The repository's git settings could not be read.")
        # -z with --show-scope: "<scope>\0<key>\n<value>\0" per setting (no "\n<value>" for a bare key).
        for scope, entry in zip(fields[0::2], fields[1::2]):
            key, _, value = entry.partition("\n")
            lowered = key.lower()
            bad = False
            if scope not in ("local", "worktree") or lowered.startswith(("include.", "includeif.")) \
                    or lowered.endswith(".pushurl"):
                bad = True
            elif lowered in ALLOWED_CONFIG_KEYS or BRANCH_CONFIG_RE.fullmatch(lowered):
                if lowered in ("pull.rebase", "core.bare") and value.strip().lower() not in ("false", "0", "no", "off"):
                    bad = True
                if lowered == "remote.origin.url":
                    urls += 1
            else:
                bad = True
            if bad and key not in refused:
                refused.append(key)
        if urls > 1:
            refused.append("remote.origin.url")
        if refused:
            names = ", ".join(sorted(set(refused))[:12])
            raise GitHubError("This repository has git settings the add-on does not use with your GitHub sign-in: "
                              + names + ". Use a fresh copy instead: Clone on the add-on page, Settings, GitHub.")

    def origin_repository(self, repo: Path) -> str:
        """F1: the effective fetch and push URLs (rewrites applied) must both be a connected GitHub repository."""
        connected = {name.lower(): name for name in self.connected()}
        found = None
        for args in (("remote", "get-url", "origin"), ("remote", "get-url", "--push", "origin")):
            proc = self._git(repo, *args)
            urls = [line for line in proc.stdout.splitlines() if line.strip()]
            if proc.returncode != 0 or len(urls) != 1:
                raise GitHubError("The repository needs one origin remote at https://github.com/<owner>/<repository>. "
                                  "Set it with Link on the add-on page, Settings, GitHub.")
            match = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?", urls[0].strip())
            if not match or match.group(1).lower() not in connected:
                raise GitHubError("The origin remote is not one of the connected GitHub repositories. The owner chooses "
                                  "one with Clone or Link on the add-on page, Settings, GitHub.")
            name = connected[match.group(1).lower()]
            if found and found != name:
                raise GitHubError("The origin remote is not one of the connected GitHub repositories.")
            found = name
        return found or ""

    def prepare(self, path: Any) -> tuple[Path, str]:
        repo = self.repository_path(path)
        self.check_config(repo)
        name = self.origin_repository(repo)
        self.used(name)
        return repo, name

    def current_branch(self, repo: Path) -> str:
        proc = self._git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        if proc.returncode != 0:
            raise GitHubError("The repository has no branch checked out; name the branch.")
        return valid_branch(proc.stdout.strip())

    def _credentialed(self, repo: Path, *args: str) -> tuple[int, str]:
        token = self.token_reader()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        try:
            proc = self._git(repo, *args, credentialed=True, timeout=GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return 124, "git took too long and was stopped."
        return proc.returncode, redact_token((proc.stdout or "") + (proc.stderr or ""), token) + self.recheck(repo)

    def recheck(self, repo: Path) -> str:
        """The settings are read again after the run: a change made while git ran is reported, never silent."""
        try:
            self.check_config(repo)
        except GitHubError:
            return ("\nWarning: this repository's git settings changed while git ran; the add-on refuses it from "
                    "now on until they are removed.")
        return ""

    def connected_name(self, repository: Any) -> str:
        name = valid_repository(repository)
        connected = {item.lower(): item for item in self.connected()}
        if name.lower() not in connected:
            raise GitHubError("That repository is not one of the connected GitHub repositories. If it was added on "
                              "GitHub, accept it under Settings > GitHub first. When the sign-in opens several, the "
                              "owner chooses one there with Clone or Link.")
        return connected[name.lower()]

    def clone_target(self, name: str, folder: Any) -> Path:
        """/share/<folder>: one folder name (the repository name when none is given), never one that exists."""
        if folder is None or folder == "":
            folder = name.split("/", 1)[1]
        target = Path(os.path.realpath(self.share_root)) / valid_folder(folder)
        self.inside(target)
        if os.path.lexists(target):
            raise GitHubError("That folder already exists; choose a new folder name.")
        return target

    def clone(self, repository: Any, folder: Any = None) -> dict[str, Any]:
        """Clone a connected repository into a new folder /share/<folder>. No credential is written into it."""
        name = self.connected_name(repository)
        target = self.clone_target(name, folder)
        token = self.token_reader()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        try:
            # --template= gives the new repository no hook files; the overrides cover the rest.
            proc = subprocess.run(["git", "-C", str(target.parent), "clone", "--template=", "--origin", "origin",
                                   "--no-recurse-submodules", "--", f"https://github.com/{name}.git", target.name],
                                  env=self.env(True), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return reply(False, "git clone took too long and was stopped.")
        text = redact_token((proc.stdout or "") + (proc.stderr or ""), token)
        if proc.returncode != 0:
            return reply(False, "git clone failed.\n" + text)
        self.prepare(str(target))
        return {**reply(True, f"Cloned {name} into {target}.\n" + text), "path": str(target)}

    def link(self, repository: Any, path: Any) -> dict[str, Any]:
        """Point an existing work tree's origin at a connected repository. Only the plain https URL is set: no
        user name, no token and no credential helper are written into the repository."""
        name = self.connected_name(repository)
        repo = self.repository_path(path)
        self.check_config(repo)
        url = f"https://github.com/{name}.git"
        has_origin = self._git(repo, "remote", "get-url", "origin").returncode == 0
        proc = self._git(repo, "remote", "set-url" if has_origin else "add", "origin", url)
        if proc.returncode != 0:
            return reply(False, "The origin remote could not be set.")
        self.check_config(repo)
        self.used(self.origin_repository(repo))
        return {**reply(True, f"{repo} now uses {name} as origin."), "path": str(repo)}

    def fetch(self, path: Any) -> dict[str, Any]:
        repo, _ = self.prepare(path)
        code, text = self._credentialed(repo, "fetch", "--no-recurse-submodules", "--prune", "origin")
        return reply(code == 0, text or ("Fetched." if code == 0 else "git fetch failed."))

    def pull(self, path: Any, branch: Any = None) -> dict[str, Any]:
        """A credentialed fetch of the branch only. The worker never checks out or merges: a work-tree update runs
        filters and other repository settings as the worker, so the agent fast-forwards in its own sandbox."""
        repo, _ = self.prepare(path)
        name = valid_branch(branch) if branch is not None else self.current_branch(repo)
        code, text = self._credentialed(repo, "fetch", "--no-recurse-submodules", "origin",
                                        f"+refs/heads/{name}:refs/remotes/origin/{name}")
        if code != 0:
            return reply(False, text or "git fetch failed.")
        return reply(True, (text + "\n" if text else "") + f"Fetched origin/{name}. The worker does not update the "
                     f"work tree; run `git merge --ff-only origin/{name}` in your own shell to fast-forward.")

    def push(self, path: Any, branch: Any = None) -> dict[str, Any]:
        """Guard, then push: the commit is pinned by id, an added allow mark refuses, then the guard's --push route."""
        repo, repository = self.prepare(path)
        name = valid_branch(branch) if branch is not None else self.current_branch(repo)
        proc = self._git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}^{{commit}}")
        sha = proc.stdout.strip()
        if proc.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise GitHubError("That branch does not exist in this repository.")
        spec = f"{sha}:refs/heads/{name}"
        token = self.token_reader()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        try:
            scan = subprocess.run([self.python, "-I", "-c", ALLOW_SCAN, os.path.dirname(self.guard), str(repo),
                                   "origin", spec], env=self.env(True), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return reply(False, "The push check took too long and was stopped; nothing was pushed.")
        if scan.returncode != 0 or not scan.stdout.strip().isdigit():
            return reply(False, "The push could not be checked; nothing was pushed.\n"
                         + redact_token(scan.stderr[-2000:], token) + self.recheck(repo))
        if int(scan.stdout.strip()):
            return reply(False, "An allow mark needs the owner; this push is refused. Nothing was pushed.")
        try:
            guard = subprocess.run([self.python, "-I", self.guard, "--repo", str(repo), "--push", "origin", spec],
                                   env=self.env(True), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   timeout=GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return reply(False, "The push took too long and was stopped.")
        text = redact_token((guard.stdout or "") + (guard.stderr or ""), token) + self.recheck(repo)
        text = GUARD_ADVICE_RE.sub("push_guard: push refused. Remove what it found and commit again.", text)
        if guard.returncode == 1:
            return reply(False, "The push guard refused this push; nothing was pushed.\n" + text)
        if guard.returncode != 0:
            # "clean" comes just before the push, so a 403 of the guard's own read before it does not count.
            if "push_guard: clean" in text and PUSH_REFUSED_RE.search(text):
                self.pushed(repository, False)
            return reply(False, "The push did not complete.\n" + text)
        if "Everything up-to-date" not in text:  # nothing was written then, so nothing is shown
            self.pushed(repository, True)
        return reply(True, f"Pushed {sha[:12]} to {name}.\n" + text)


def reply(ok: bool, text: str) -> dict[str, Any]:
    return {"ok": bool(ok), "text": redact_token(str(text))[:REPLY_LIMIT]}


def load_guard(path: str):
    """The push guard as a module, from its own path: in the image it is not in the folder of the worker's modules."""
    try:
        spec = importlib.util.spec_from_file_location("bundled_push_guard", path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
    except Exception as exc:
        raise GitHubError("The text could not be checked; nothing was sent.") from exc
    return guard


class GitHubService:
    """The sign-in's state, the routes' actions, the hourly check and the socket the github_git tool uses."""

    def __init__(self, root: Path | Callable[[], Path], *, client_id: Callable[[], str] = lambda: "", http=None,
                 fire_event: Callable[[str, dict], Any] = lambda *_: None,
                 notify: Callable[[str, str], Any] = lambda *_: None,
                 find_task: Callable[[Any], str | None] = lambda _cap: None,
                 may_write: Callable[[str], bool] = lambda _task_id: True,
                 runner: GitRunner | None = None, log: Callable[[str], Any] | None = None):
        self.store = Store(root)
        self.client_id = client_id
        self.http = http or Http()
        self.fire_event = fire_event
        self.notify = notify
        self.find_task = find_task
        self.may_write = may_write  # False while the chat's running turn is Read only
        self.log = log or (lambda text: print(text, flush=True))
        self.lock = threading.RLock()
        self.git_lock = threading.Lock()
        self.flow: DeviceFlow | None = None
        self.flow_thread: threading.Thread | None = None
        self.last_test: dict[str, Any] | None = None
        self.failures = 0
        self.next_check = 0.0
        self.runner = runner or GitRunner(self.store.read_token, self.connected_repositories, used=self.remember_working,
                                          pushed=self.record_push)

    # -- state ---------------------------------------------------------------------------------------------
    def connected_repositories(self) -> list[str]:
        """The repositories git may use now, each judged on its own: the owner picked it and it takes a push.
        One added on GitHub since is usable only after Accept."""
        state = self.store.read_state()
        if not self.store.read_credential() or state.get("last_check", {}).get("state") not in USABLE_STATES:
            return []
        return usable_repositories(state)

    def can_work(self) -> bool:
        """Whether git may run at all; with access_changed, only while a repository is still usable."""
        state = self.current_state()
        return state in ("ok", "near_expiry") or (state == "access_changed" and bool(self.connected_repositories()))

    def pick(self, repository: Any) -> None:
        """The owner chose this repository with Clone or Link on the page, so Codex may use it from now on. A
        repository added on GitHub since the sign-in is not picked here: it needs Accept."""
        name = valid_repository(repository).lower()
        with self.store.lock:
            state = self.store.read_state()
            picked = picked_repositories(state)
            known = {item.lower() for item in (state.get("expected") or {}).get("repositories") or []
                     if isinstance(item, str)}
            if (not self.store.read_credential() or name in {item.lower() for item in picked}
                    or name not in known & writable_names(stored_repositories(state))):
                return
            state["picked"] = [*picked, next(repo["full_name"] for repo in stored_repositories(state)
                                             if repo["full_name"].lower() == name)]
            self.store.write_state(state)

    def _judge_stored(self, state: dict[str, Any]) -> None:
        """Judge the stored repositories again, with no request, after a pick or a push changed what they say."""
        result = judge({**state, "permission_problem": None}, state.get("expected") or {}, working_repositories(state),
                       watched=watched_repositories(state))
        state.update(permission_problem=result["problem"], missing=result["missing"], extra=result["extra"],
                     last_check={"at": iso(utc_now()), "state": result["state"], "reason": result["reason"]})

    def record_push(self, name: str, accepted: bool) -> None:
        """GitHub took or refused a push: for a fine-grained token this is what says whether it may write."""
        verdict = "write" if accepted else "read"
        with self.store.lock:
            state = self.store.read_state()
            previous = (state.get("last_check") or {}).get("state")
            pushes = state.get("pushes") or {}
            if (token_type(self.store.read_credential()) != "fine_grained" or previous not in USABLE_STATES
                    or pushes.get(name.lower()) == verdict):
                return
            state["pushes"] = {**pushes, name.lower(): verdict}
            state["repositories"] = with_pushes(stored_repositories(state), state["pushes"])
            self._judge_stored(state)
            self.store.write_state(state)
        self._announce(previous, state)

    def remember_working(self, name: str) -> None:
        """Add a repository git used through the add-on to the ones the check watches and the page shows."""
        with self.store.lock:
            state = self.store.read_state()
            if not self.store.read_credential() or name.lower() in {w.lower() for w in working_repositories(state)}:
                return
            state["working"] = [*(state.get("working") or []), name]
            self.store.write_state(state)

    def client_id_value(self) -> tuple[str, str]:
        option = (self.client_id() or "").strip()
        return (option, "option") if option else (GITHUB_CLIENT_ID, "built_in")

    def current_state(self) -> str:
        if not self.store.read_credential():
            flow = self.flow.public if self.flow else {}
            return "connecting" if flow.get("status") == "waiting_for_user" else "disconnected"
        return str(self.store.read_state().get("last_check", {}).get("state") or "ok")

    def status(self) -> dict[str, Any]:
        """The page contract: never a token, never a device code, never an email."""
        state = self.store.read_state() if self.store.read_credential() else {}
        credential = self.store.read_credential() or {}
        last = state.get("last_check") if isinstance(state.get("last_check"), dict) else None
        flow = dict(self.flow.public) if self.flow else {"status": "idle", "user_code": "", "verification_uri": "",
                                                         "expires_at": None, "error": ""}
        if self.flow and flow.get("status") == "waiting_for_user":
            # Seconds the code still works, by the worker's clock, so the page's countdown does not depend
            # on the phone's clock.
            flow["expires_in"] = max(0, int(self.flow.deadline - time.monotonic()))
        working = {name.lower() for name in working_repositories(state)}
        repositories = stored_repositories(state)
        return {
            "state": self.current_state(),
            "kind": credential.get("kind"),
            "account": {"login": state["account"]["login"]} if isinstance(state.get("account"), dict)
            and state["account"].get("login") else None,
            "client_id_source": self.client_id_value()[1],
            "token_type": token_type(credential),
            # push: a push may be tried. access: the word to show, which also says when that is not tested.
            "repositories": [{"full_name": r["full_name"], "private": bool(r.get("private")), "push": bool(r.get("push")),
                              "access": access_word(r, credential.get("kind"))} for r in repositories],
            "repository_count": len(repositories),
            "repositories_capped": bool(state.get("repositories_capped")),
            "expected_repositories": list((state.get("expected") or {}).get("repositories") or []),
            "usable_repositories": self.connected_repositories(),
            # The repositories in use on this box, which the page lists first.
            "working": [r["full_name"] for r in repositories if r["full_name"].lower() in working],
            "can_accept": can_accept(state),
            "next_step": next_step(state, credential),
            "missing": list(state.get("missing") or []),
            "extra": list(state.get("extra") or []),
            "permissions": state.get("permissions"),
            "permission_problem": state.get("permission_problem"),
            "options": github_options.describe(state, credential.get("kind"), picked_repositories(state)),
            "expires_at": state.get("expires_at"),
            "connected_at": state.get("connected_at"),
            "last_check": {"at": last.get("at"), "state": last.get("state"), "reason": last.get("reason")} if last else None,
            "last_test": dict(self.last_test) if self.last_test else None,
            "revoke_url": TOKEN_REVOKE_URL if credential.get("kind") == "token" else APP_REVOKE_URL,
            "add_repositories_url": add_repositories_url(state) if credential.get("kind") == "app" else "",
            "flow": flow,
        }

    def prompt_note(self) -> str:
        if not self.can_work():
            return ""
        return ("To clone, link, fetch, pull or push a GitHub repository use the github_git tool; git has no network and no "
                "credential in your shell.\n\n")

    # -- the owner's options -------------------------------------------------------------------------------
    def set_option(self, option: Any, on: Any) -> dict[str, Any]:
        """Turn one extra power on or off. Only the page's route calls this; the tool's socket has no such operation."""
        if not isinstance(option, str) or option not in github_options.OPTIONS or not isinstance(on, bool):
            raise GitHubError("Give one option (" + ", ".join(github_options.OPTIONS) + ") and on as true or false.")
        with self.store.lock:
            if not self.store.read_credential():
                raise GitHubError("GitHub is not connected.")
            state = self.store.read_state()
            state["options"] = {**github_options.switches(state), option: on}
            self.store.write_state(state)
        self.log(f"GitHub option {option}: {'on' if on else 'off'}.")
        return self.status()

    def require(self, option: str, repository: str | None = None) -> None:
        """Refuse an option that is off or not granted, before any request goes to GitHub.

        repository: the one the work is for, whose installation then decides; the picked ones when it is not named.
        """
        with self.store.lock:
            credential = self.store.read_credential()
            state = self.store.read_state() if credential else {}
        names = [repository] if repository else picked_repositories(state)
        refusal = github_options.refusal(option, state, (credential or {}).get("kind"), names)
        if refusal:
            raise GitHubError(refusal)

    # -- connecting ----------------------------------------------------------------------------------------
    def _stored_works(self) -> bool:
        """Whether the stored sign-in can write to a repository, by its last check."""
        return self.current_state() in KEPT_STATES and bool(writable_names(stored_repositories(self.store.read_state())))

    def _save_connection(self, kind: str, token: str, live: dict[str, Any], token_repository: str | None,
                         cancelled: threading.Event | None = None) -> None:
        """Store the sign-in, also one that can write nowhere (its state and next_step then say so), except when
        it would replace one that works, or when `cancelled` is set.

        Codex may use the repository named with the token, the ones it could use before, or the only writable
        one. With several, the owner picks: Clone and Link on the page do it (pick).
        """
        names = [repo["full_name"] for repo in live.get("repositories") or []]
        writable = writable_names(live.get("repositories") or [])
        if not writable and self._stored_works():
            self.check()  # the stored one may have died since the last check; no lock is held while GitHub answers
        if token_repository:
            token_repository = next((name for name in names if name.lower() == token_repository.lower()),
                                    token_repository)
        with self.store.lock:
            # A new sign-in keeps the repositories git already works with here, when it can write to them. The list
            # still shows the others with their own word; they do not make a sign-in that works look broken.
            before = self.store.read_state() if self.store.read_credential() else {}
            kept = [name for name in before.get("working") or [] if isinstance(name, str) and name.lower() in writable]
        if token_repository:
            picked = [token_repository]
        else:
            picked = [name for name in picked_repositories(before) if name.lower() in writable]
            if not picked and len(writable) == 1:
                picked = [name for name in names if name.lower() in writable]
        working = working_repositories({"token_repository": token_repository, "working": kept})
        result = judge(live, {"repositories": names}, working)
        now = iso(utc_now())
        state = {
            "account": live.get("account"), "client_id": self.client_id_value()[0] if kind == "app" else "",
            "installations": live.get("installations") or [], "repositories": live.get("repositories") or [],
            "permissions": live.get("permissions"), "permission_problem": result["problem"],
            "repositories_capped": bool(live.get("repositories_capped")),
            "token_repository": token_repository, "working": kept, "picked": picked, "pushes": {},
            "connected_at": now, "expires_at": live.get("expires_at"),
            "missing": result["missing"], "extra": result["extra"],
            "last_check": {"at": now, "state": result["state"], "reason": result["reason"]},
            "expected": {"repositories": names, "permissions": live.get("permissions")},
        }
        # Cancel, Connect and Disconnect hold self.lock, so none of them can come between this test and the write.
        with self.lock, self.store.lock:
            if cancelled is not None and cancelled.is_set():
                raise GitHubError("The sign-in was canceled.")
            # Read again: a check can end while the new sign-in is judged. A working sign-in stays, also one that a
            # previous version marked access_changed and one whose last check could not reach GitHub.
            credential = self.store.read_credential()
            stored = self.store.read_state() if credential else {}
            if not writable and self._stored_works():
                raise GitHubError("The new sign-in has no repository that it can read and write, so the add-on keeps "
                                  "the one it has. " + next_step(state, {"kind": kind, "token": token})
                                  + " To use the new one anyway, disconnect first with Sign out (Disconnect).")
            if same_account(stored, state):  # another account starts with every option off
                state["options"] = github_options.switches(stored)
            previous = stored.get("last_check", {}).get("state") if credential else "disconnected"
            self.store.write_credential(kind, token, live.get("expires_at"))
            try:
                self.store.write_state(state)
            except Exception:
                self.store.restore_credential(credential)  # a stored sign-in stays when a new one fails
                raise
            self.failures = 0
            if kind == "token" and self.flow and (self.flow.public.get("status") != "waiting_for_user" or self.flow.token):
                # The result of an earlier App sign-in no longer describes the connection, so the page stops showing
                # it; one that GitHub approved already must not replace this token later.
                self.flow.cancel()
                self.flow = None
        self.next_check = time.monotonic() + GITHUB_CHECK_SECONDS
        self._announce(previous or "disconnected", state)

    def _complete_app(self, token: str, cancelled: threading.Event | None = None) -> None:
        """Check and store an approved App sign-in. NeedsInstall and TryAgain may work later; any other error is final."""
        try:
            live = inspect_access(self.http, token, "app")
        except Revoked:
            raise GitHubError("GitHub refused the new sign-in.") from None
        except GitHubError as exc:
            raise TryAgain("The new sign-in could not be checked: " + str(exc)) from None
        if not live.get("repositories"):
            raise NeedsInstall("The GitHub App is not installed on any repository you can reach. Install it on "
                               "the repositories of your choice.")
        self._save_connection("app", token, live, None, cancelled)
        self.log("GitHub sign-in connected (app).")

    def connect(self) -> dict[str, Any]:
        with self.lock:
            if self.flow and self.flow.public.get("status") == "waiting_for_user":
                return self.status()
            client_id = self.client_id_value()[0]
            flow = DeviceFlow(self.http, client_id, self._complete_app)
            flow.start()
            if self.flow:  # one that waits for the App's installation; it stays when GitHub gave no new code
                self.flow.cancel()
            self.flow = flow
            self.flow_thread = threading.Thread(target=flow.run, daemon=True, name="github-device-flow")
            self.flow_thread.start()
        return self.status()

    def cancel(self) -> dict[str, Any]:
        with self.lock:
            if self.flow and self.flow.public.get("status") in ("waiting_for_user", "needs_install"):
                self.flow.cancel()
                self.flow.finish("canceled")
        return self.status()

    def paste_token(self, token: Any, repository: Any = None) -> dict[str, Any]:
        """List the repositories a classic or fine-grained token opens and optionally choose one by name."""
        repository = None if repository is None or repository == "" else valid_repository(repository)
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token.strip()):
            raise GitHubError("Paste a personal access token (it starts with github_pat_ or ghp_).")
        token = token.strip()
        try:
            live = inspect_access(self.http, token, "token", repository)
        except Revoked:
            raise GitHubError("GitHub refused this token.") from None
        except GitHubError as exc:
            raise GitHubError(str(exc)) from None
        for name, code in live["unread"].items():
            raise GitHubError(f"GitHub could not answer for {name} (HTTP {code}). Try again later.")
        self._save_connection("token", token, live, repository)
        self.log("GitHub sign-in connected (token).")
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        with self.lock:
            if self.flow:
                self.flow.cancel()
                self.flow = None
            previous = self.current_state()
            self.store.clear()
            self.last_test = None
            self.failures = 0
        if previous not in ("disconnected", "connecting"):
            self._fire(previous, {"last_check": {"state": "disconnected", "reason": "disconnected on the page"}})
        self.log("GitHub sign-in disconnected.")
        return self.status()

    def accept(self) -> dict[str, Any]:
        """F10: take the live repository set as the new baseline, only when the minimum access is there.

        Added repositories become usable; a removed or read-only repository is no longer watched.
        """
        with self.store.lock:
            state = self.store.read_state()
            repositories = stored_repositories(state)
            if self.store.read_credential() and not can_accept(state) and (
                    (state.get("last_check") or {}).get("state") == "access_changed" or state.get("extra")):
                raise GitHubError("The access is less than Contents read and write; change it on GitHub instead.")
            if not self.store.read_credential() or not can_accept(state):
                raise GitHubError("There is no access change to accept.")
            writable = writable_names(repositories)
            state["working"] = [name for name in state.get("working") or [] if name.lower() in writable]
            state["picked"] = [name for name in dict.fromkeys([*picked_repositories(state), *(state.get("extra") or [])])
                               if name.lower() in writable]
            if str(state.get("token_repository") or "").lower() not in writable:
                state["token_repository"] = None
            # A refused repository that is let go is "Not tested" again, so the owner can choose it again later.
            state["pushes"] = {name: verdict for name, verdict in (state.get("pushes") or {}).items() if name in writable}
            state["expected"] = {"repositories": [repo["full_name"] for repo in repositories],
                                 "permissions": state.get("permissions")}
            self.store.write_state(state)
        return self.check()

    # -- checking ------------------------------------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        """The monitoring check: at start, hourly and on a POST to /github/check. One event and one notice per change."""
        credential = self.store.read_credential()
        self.next_check = time.monotonic() + GITHUB_CHECK_SECONDS
        if not credential:
            return self.status()
        state = self.store.read_state()
        now = utc_now()
        live: dict[str, Any] = {}
        result = None
        unreachable = False
        try:
            live = inspect_access(self.http, credential["token"], credential["kind"], state.get("token_repository"),
                                  watched_repositories(state))
        except Revoked:
            result = {"state": "revoked", "reason": "GitHub refused the stored sign-in", "missing": [], "extra": []}
        except Unreachable:
            unreachable = True
        except GitHubError as exc:
            result = {"state": "failed", "reason": str(exc)[:200], "missing": [], "extra": []}
        with self.lock, self.store.lock:
            if self.store.read_credential() != credential:  # a Disconnect or a new sign-in during the check wins
                return self.status()
            self.failures = self.failures + 1 if unreachable else 0
            if self.failures >= FAILURES_BEFORE_FAILED:
                result = {"state": "failed", "reason": "GitHub could not be reached three times in a row",
                          "missing": [], "extra": []}
            # Read again: a repository git used, the owner picked or a push tested while GitHub answered stays.
            state = self.store.read_state()
            previous = str(state.get("last_check", {}).get("state") or "ok")
            if live:
                if credential.get("expires_at") and not live.get("expires_at"):
                    live["expires_at"] = credential["expires_at"]
                if live.get("unread"):  # GitHub gave no verdict on these, so what was known about them stays
                    unread = {name.lower() for name in live["unread"]}
                    live["repositories"] = sorted(
                        [*live["repositories"], *(repo for repo in stored_repositories(state)
                                                  if repo["full_name"].lower() in unread)],
                        key=lambda repo: repo["full_name"].lower())
                if token_type(credential) == "fine_grained":
                    live["repositories"] = with_pushes(live["repositories"], state.get("pushes") or {})
                if state.get("token_repository") and not isinstance(state.get("picked"), list):
                    # Older named connections hid the rest of the inventory. Keep their selection as the list expands.
                    state["picked"] = picked_repositories(state)
                    state["expected"] = {**(state.get("expected") or {}), "repositories": [
                        repo["full_name"] for repo in live["repositories"]
                    ]}
                result = judge(live, state.get("expected") or {}, working_repositories(state), now,
                               watched_repositories(state))
                for key in ("account", "installations", "repositories", "repositories_capped", "permissions", "expires_at"):
                    state[key] = live.get(key)
                state["permission_problem"] = result["problem"]
            if result is None:  # not reached, and not yet often enough to count
                state["last_check"] = {**(state.get("last_check") or {}), "at": iso(now), "reason": "unreachable"}
                self.store.write_state(state)
                return self.status()
            state.update(missing=result["missing"], extra=result["extra"],
                         last_check={"at": iso(now), "state": result["state"], "reason": result["reason"]})
            self.store.write_state(state)
        self.log(f"GitHub access check: {result['state']}.")
        self._announce(previous, state)
        return self.status()

    def _announce(self, previous: str, state: dict[str, Any]) -> None:
        current = state.get("last_check", {}).get("state")
        if current == previous:
            return
        self._fire(previous, state)
        if current in BAD_STATES:
            when = state.get("last_check", {}).get("at") or ""
            self.notify("GitHub sign-in", f"GitHub sign-in on the Codex add-on: {STATE_WORDS.get(current, current)} "
                        f"since {when}. Open the Codex page > Settings > Accounts and connections > GitHub.")

    def _fire(self, previous: str, state: dict[str, Any]) -> None:
        last = state.get("last_check") or {}
        account = state.get("account") if isinstance(state.get("account"), dict) else {}
        try:
            self.fire_event("codex_cli_github_access", {
                "state": last.get("state"), "previous_state": previous, "reason": last.get("reason") or "",
                "account": account.get("login") or "", "missing": list(state.get("missing") or []),
                "extra": list(state.get("extra") or []), "permission_problem": state.get("permission_problem"),
                "expires_at": state.get("expires_at"), "addon": "codex_cli_worker", "source": "worker"})
        except Exception:
            self.log("Could not fire the GitHub access event.")

    def read_test(self) -> dict[str, Any]:
        """GET /repos/{owner}/{repo} for each repository the owner picked, 10 seconds in all."""
        credential = self.store.read_credential()
        if not credential:
            raise GitHubError("GitHub is not connected.")
        state = self.store.read_state()
        picked = {name.lower() for name in picked_repositories(state)}
        names = [repo["full_name"] for repo in stored_repositories(state) if repo["full_name"].lower() in picked]
        started, good, failure = time.monotonic(), 0, ""
        for name in names:
            if time.monotonic() - started > 10:
                failure = failure or "the test ran out of time"
                break
            try:
                response = self.http.get(f"{API}/repos/{name}", credential["token"])
            except Exception:
                failure = failure or f"GitHub could not be reached for {name}"
                continue
            if response.status_code == 200:
                good += 1
            else:
                failure = failure or f"GitHub did not return {name} (HTTP {response.status_code})"
        ok = bool(names) and not failure
        text = (f"Read OK: {good} repositor{'y' if good == 1 else 'ies'}." if ok
                else "Read failed: " + (failure or "no repository is chosen") + ". Look at the repositories listed on the card to see "
                "which ones the sign-in reaches, or try again later.")
        self.last_test = {"at": iso(utc_now()), "ok": ok, "text": text}
        return self.status()

    def tick(self) -> None:
        if time.monotonic() >= self.next_check and self.store.read_credential():
            self.check()

    def loop(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        self.next_check = 0.0
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                self.log("GitHub access check failed to run.")
            stop.wait(60)

    # -- the github_git tool -------------------------------------------------------------------------------
    def dispatch(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) != {"operation", "arguments", "thread_id"}:
            raise GitHubError("A GitHub request needs exactly operation, arguments and thread_id.")
        task_id = self.find_task(payload["thread_id"])
        if not task_id:
            raise GitHubError("This exchange has ended.")
        operation, args = payload["operation"], payload["arguments"]
        if operation not in OPERATIONS:
            raise GitHubError("The operations are " + ", ".join(OPERATIONS) + ".")
        if operation not in READ_ONLY_OPERATIONS and not self.may_write(task_id):
            return reply(False, "This chat is Read only. Switch it to Ask for approval to do this.")
        api = {name: takes for name, (_, takes) in {**READS, **WRITES}.items()}
        allowed = {"repos": set(), "fetch": {"path"}, "pull": {"path", "branch"}, "push": {"path", "branch"},
                   "clone": {"repository", "folder"}, "link": {"repository", "path"}, **api,
                   "pr_open": {*api["pr_open"], "draft"}}[operation]
        required = {"repos": set(), "clone": {"repository"}, "link": {"repository", "path"},
                    **api}.get(operation, {"path"})
        if not isinstance(args, dict) or set(args) - allowed or required - set(args):
            raise GitHubError(f"{operation} takes " + (", ".join(sorted(allowed)) or "no arguments") + ".")
        if not self.can_work():
            return reply(False, "GitHub is not connected on this box; the owner connects it on the add-on page.")
        if operation == "repos":
            status, usable = self.status(), {name.lower() for name in self.connected_repositories()}
            return reply(True, json.dumps({"account": (status["account"] or {}).get("login"), "repositories": [
                repo for repo in status["repositories"] if repo["full_name"].lower() in usable]}))
        if operation in api:
            return self.ask_api(operation, args)
        if operation in ("clone", "link"):
            return self.local(operation, args)
        if not self.git_lock.acquire(blocking=False):
            return reply(False, "Another GitHub operation is running; try again when it ends.")
        try:
            if operation == "fetch":
                return self.runner.fetch(args["path"])
            if operation == "pull":
                return self.runner.pull(args["path"], args.get("branch"))
            return self.runner.push(args["path"], args.get("branch"))
        finally:
            self.git_lock.release()

    def ask_api(self, operation: str, args: dict[str, Any]) -> dict[str, Any]:
        """One operation of GitHub's API. It takes no git_lock, so it never waits for a push, and it changes no state
        here."""
        import github_api  # here, because github_api imports this module

        name = self.runner.connected_name(args["repository"])  # sends nothing; the switch depends on the repository
        self.require({**READS, **WRITES}[operation][0], name)
        token = self.store.read_token()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        values = {key: value for key, value in args.items() if key != "repository"}
        if operation in WRITES:
            guard = load_guard(self.runner.guard)
            return reply(True, github_api.WRITERS[operation](self.http, token, name, guard, **values))
        return reply(True, github_api.READERS[operation](self.http, token, name, **values))

    def local(self, operation: str, args: dict[str, Any], owner: bool = False) -> dict[str, Any]:
        """clone or link, for the tool and for the page. owner: an administrator asks on the page, which also
        picks the repository; the tool can use only a repository that is already picked."""
        if owner:
            self.pick(args.get("repository"))
        if not self.can_work():
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        if not self.git_lock.acquire(blocking=False):
            return reply(False, "Another GitHub operation is running; try again when it ends.")
        try:
            if operation == "clone":
                return self.runner.clone(args.get("repository"), args.get("folder"))
            return self.runner.link(args.get("repository"), args.get("path"))
        finally:
            self.git_lock.release()

    def answer(self, raw: bytes) -> dict[str, Any]:
        if len(raw) > 65536:
            return {"ok": False, "text": "The request is larger than 64 KiB."}
        try:
            payload = json.loads(raw)
        except ValueError:
            return {"ok": False, "text": "The request is not valid JSON."}
        try:
            return self.dispatch(payload)
        except GitHubError as exc:
            return reply(False, str(exc))
        except Exception:
            return {"ok": False, "text": "The GitHub request failed."}

    def serve(self, path: Path):
        service = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(GIT_TIMEOUT_SECONDS * 2 + 30)
                result = service.answer(self.rfile.readline(65537))
                try:
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass

        Path(path).unlink(missing_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True, name="github-socket").start()
        return server


@dataclass
class WorkerPage:
    """What the page routes use of the worker: its Flask app, its sign-in checks, and two reads.

    require_auth and require_ingress wrap a route with those two checks. ingress_admin returns the Home Assistant
    administrator who asks, or None and the refusal. login_qr_svg draws a sign-in link as a QR code, and
    active_task_id returns the chat that runs now, if any.
    """

    app: Any
    require_auth: Callable[[Callable[..., Any]], Callable[..., Any]]
    require_ingress: Callable[[Callable[..., Any]], Callable[..., Any]]
    ingress_admin: Callable[..., tuple[dict[str, str] | None, str]]
    login_qr_svg: Callable[[str], bytes]
    active_task_id: Callable[[], str | None]


def register(page: WorkerPage, service: GitHubService) -> GitHubService:
    """The page routes (section 2.5 of the design). Reads need the worker token or Ingress; every change also
    needs Ingress and a Home Assistant administrator."""
    from flask import Response, jsonify, request

    app = page.app

    @app.after_request
    def no_cached_github(response):
        if request.path.startswith("/github"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def body() -> dict[str, Any]:
        if request.content_length is not None and request.content_length > 16384:
            raise GitHubError("Use a JSON request no larger than 16 KiB.")
        value = request.get_json(silent=True)
        return value if isinstance(value, dict) else {}

    def admin(func):
        @page.require_auth
        @page.require_ingress
        @wraps(func)
        def run(*args, **kwargs):
            person, refusal = page.ingress_admin("manage GitHub")
            if person is None:
                return jsonify(ok=False, error=refusal), 403
            try:
                return func(*args, **kwargs)
            except GitHubError as exc:
                return jsonify(ok=False, error=str(exc), github=service.status()), 400
            except Exception:
                return jsonify(ok=False, error="The GitHub request failed.", github=service.status()), 503
        return run

    @app.get("/github")
    @page.require_auth
    def github_status():
        return jsonify(ok=True, github=service.status())

    @app.get("/github/qr.svg")
    @page.require_auth
    def github_qr():
        """The QR code of GitHub's sign-in page while a device sign-in waits; 404 otherwise."""
        flow = service.status()["flow"]
        url = str(flow.get("verification_uri") or "")
        if flow.get("status") != "waiting_for_user" or not url.startswith("https://github.com/"):
            return jsonify(ok=False, error="no GitHub sign-in is waiting"), 404
        response = Response(page.login_qr_svg(url), mimetype="image/svg+xml")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/github/connect", endpoint="github_connect")
    @admin
    def github_connect():
        return jsonify(ok=True, github=service.connect())

    @app.post("/github/cancel", endpoint="github_cancel")
    @admin
    def github_cancel():
        return jsonify(ok=True, github=service.cancel())

    @app.post("/github/token", endpoint="github_token")
    @admin
    def github_token():
        value = body()
        return jsonify(ok=True, github=service.paste_token(value.get("token"), value.get("repository")))

    @app.post("/github/test", endpoint="github_test")
    @admin
    def github_test():
        return jsonify(ok=True, github=service.read_test())

    @app.post("/github/check", endpoint="github_check")
    @admin
    def github_check():
        return jsonify(ok=True, github=service.check())

    @app.post("/github/accept", endpoint="github_accept")
    @admin
    def github_accept():
        return jsonify(ok=True, github=service.accept())

    @app.post("/github/options", endpoint="github_options")
    @admin
    def github_option():
        value = body()
        return jsonify(ok=True, github=service.set_option(value.get("option"), value.get("on")))

    def local_route(operation, keys):
        value = body()
        result = service.local(operation, {key: value.get(key) for key in keys}, owner=True)
        return jsonify(ok=result["ok"], text=result["text"], path=result.get("path"),
                       github=service.status()), 200 if result["ok"] else 400

    @app.get("/github/repos/local", endpoint="github_repos_local")
    @admin
    def github_repos_local():
        """The work trees Link can use, for the page's menu; it needs no sign-in, so it reads no token."""
        runner = service.runner
        listing = github_local.list_local(runner.roots(), service.connected_repositories(), runner.env(False))
        return jsonify(ok=True, **listing)

    @app.post("/github/repos/clone", endpoint="github_repos_clone")
    @admin
    def github_repos_clone():
        return local_route("clone", ("repository", "folder"))

    @app.post("/github/repos/link", endpoint="github_repos_link")
    @admin
    def github_repos_link():
        return local_route("link", ("repository", "path"))

    @app.post("/github/disconnect", endpoint="github_disconnect")
    @admin
    def github_disconnect():
        if page.active_task_id():
            return jsonify(ok=False, error="Wait for the running task to end, then disconnect.",
                           github=service.status()), 409
        return jsonify(ok=True, github=service.disconnect())

    return service


def find_task_by_thread(ha_data, thread_id: Any) -> str | None:
    """The chat whose running exchange the thread id names, the same check the scheduling tools use."""
    return ha_data.exchange_for(thread_id)[0]
