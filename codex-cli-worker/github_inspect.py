"""What a GitHub sign-in reaches now: the account, its repositories, and what works in each of them.

inspect_access asks GitHub's API and returns plain data. github_access.py calls it, decides what the answer means for
the connection, and keeps the state. This module stores nothing and logs nothing, and an error it raises never quotes
a token or a response body.
"""
from __future__ import annotations

from typing import Any

from github_options import PERMISSION_LEVELS
from github_signin import (REPOSITORY_RE, GitHubError, Revoked, Unreachable, _json, iso, parse_time,
                           valid_repository)

# The least the App needs; more is allowed and never reported as a problem.
MINIMUM_PERMISSIONS = {"contents": "write", "metadata": "read"}
API = "https://api.github.com"
# GitHub's own pages start here. An App installation's Configure page (its html_url) is where the owner adds
# repositories; the page links to it only when GitHub gave an address on github.com.
GITHUB_WEB = "https://github.com/"
# What a repository's line says. NOT_TESTED: the account may push, and GitHub does not say whether the token may.
READ_AND_WRITE, READ_ONLY, NOT_TESTED = "Read and write", "Read only", "Not tested"
NO_REPO_SCOPE = "no repo scope"
# A token's repositories are listed up to this number (ten pages of 100).
REPOSITORY_LIMIT = 1000
CLASSIC_PREFIX = "ghp_"


def _passing(response) -> bool:
    """Whether GitHub only could not answer now: a 429, a 5xx, or a 403 that is a rate limit and not a refusal.

    GitHub marks a rate-limit 403 with no requests remaining, a Retry-After header, or a message that names the limit.
    """
    code = response.status_code
    if code != 403:
        return code == 429 or 500 <= code <= 599
    if response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get("Retry-After"):
        return True
    body = _json(response)
    return isinstance(body, dict) and "rate limit" in str(body.get("message") or "").lower()


def _require_ok(response, what: str = "the repositories of this sign-in") -> None:
    """Raise Revoked on a 401, Unreachable on an answer that says nothing about the sign-in, GitHubError on others."""
    code = response.status_code
    if code == 401:
        raise Revoked("GitHub refused the stored sign-in.")
    if code != 200:
        if _passing(response):
            raise Unreachable(f"GitHub cannot answer now (HTTP {code}). Try again later.")
        raise GitHubError(f"GitHub refused to show {what} (HTTP {code}).")


def _paged(http, url, token, key=None, pages=REPOSITORY_LIMIT // 100) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        response = http.get(url, token, params={"per_page": 100, "page": page})
        _require_ok(response)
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

    live["unread"] names the ones GitHub gave no verdict on (a 5xx, a 429 or a rate-limit 403): only another 403 or
    a 404 says that the token does not reach a repository.
    """
    unread: dict[str, int] = {}

    def read(name: str) -> tuple[Any, dict[str, Any] | None]:
        response = http.get(f"{API}/repos/{name}", token)
        if response.status_code == 401:
            raise Revoked("GitHub refused the stored sign-in.")
        if response.status_code != 200:
            if response.status_code not in (403, 404) or _passing(response):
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
        elif repository in unread:
            problem = f"GitHub cannot answer now for {repository} (HTTP {response.status_code}). Try again later."
        else:  # a 404 is also GitHub's answer for a repository that the token may not see
            problem = (f"This token cannot open {repository}, or there is no repository with this name "
                       f"(HTTP {response.status_code}).") if response.status_code == 404 else (
                       f"GitHub refused to open {repository} for this token (HTTP {response.status_code}).")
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
    """Read what the credential reaches now. Raises Revoked on a 401, Unreachable on a network error or an answer
    that says only that GitHub cannot answer now (_passing).

    F2: repository `permissions` describe the signed-in user, not the credential, so `admin` is never used.
    Each repository gets its own entry with what works there. permission_problem is set only when none is
    writable. More permissions or more repositories are never a problem.
    """
    try:
        response = http.get(API + "/user", token)
        _require_ok(response, "the account")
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
