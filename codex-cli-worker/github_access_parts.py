"""The GitHub sign-in's constants and limits, the reading of a stored state, the page's routes and the task lookup.

github_access.py holds the connection decisions (GitHubService), the state and the socket Codex asks; this module
holds the names and limits those decisions read, the reading of a stored state that needs no request, the routes of
the add-on page and the lookup of the running chat. github_access.py imports every name below, so each of them can
still be imported from github_access. GitHubService in register's signature is that module's class, read as a string,
so this module never imports it back.
"""
from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Callable

import github_local
from github_inspect import NO_REPO_SCOPE, token_type
from github_signin import GitHubError, parse_time, utc_now

# The Client ID of the public GitHub App "Codex for Home Assistant". It is public by design (GitHub's device
# sign-in needs nothing else); the add-on option `github_client_id` overrides it for an owner's own App.
# "Codex for Home Assistant", registered under fatherdoctor; no client secret or private key exists.
GITHUB_CLIENT_ID = "Iv23liyct2Akj5MXK0eF"
GITHUB_CHECK_SECONDS = 3600
NEAR_EXPIRY_DAYS = 7
FAILURES_BEFORE_FAILED = 3
APP_REVOKE_URL = "https://github.com/settings/apps/authorizations"
TOKEN_REVOKE_URL = "https://github.com/settings/tokens"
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
TOKEN_RE = re.compile(r"^(?:github_pat_[A-Za-z0-9_]{20,255}|ghp_[A-Za-z0-9]{36,255})$")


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


def load_guard(path: str):
    """The push guard as a module, from its own path: in the image it is not in the folder of the worker's modules."""
    try:
        spec = importlib.util.spec_from_file_location("bundled_push_guard", path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
    except Exception as exc:
        raise GitHubError("The text could not be checked; nothing was sent.") from exc
    return guard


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
