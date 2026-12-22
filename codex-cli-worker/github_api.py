"""What Codex reads on GitHub through the worker: pull requests, issues and the results of checks.

Each function takes the HTTP wrapper (github_access.Http), the sign-in's token and a connected repository, and returns
JSON text shorter than REPLY_LIMIT. This module holds no state and no sign-in: github_access.py checks the repository
and the owner's switch before it calls one.

Everything that GitHub sent is in the field `text_from_github`, because other people can write it: titles, texts,
comments, and also the names of branches, files, labels and workflows. Lists are newest first, and `missing` says how
many older entries were left out.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from github_access import API, REPLY_LIMIT, GitHubError, Revoked, Unreachable, _json, valid_branch

LIST_LIMIT = 30
COMMENT_LIMIT = 20
FILE_PAGE = 100
# GitHub lists issues and pull requests together, so more than one page may be needed to find LIST_LIMIT issues.
ISSUE_PAGE = 100
ISSUE_PAGES = 5
# The most room each part of an answer takes, so that one long text never fills it. Together, with one comment, they
# stay below REPLY_LIMIT.
BODY_ROOM = 2500
FILES_ROOM = 2000
COMMENT_ROOM = 1200
TITLE_ROOM = 300
LIST_TITLE_ROOM = 150
NAME_ROOM = 200
LABEL_ROOM = 60
LABELS = 5
CUT = " [cut]"
COMMIT_RE = re.compile(r"[0-9a-fA-F]{7,40}")
FULL_COMMIT_RE = re.compile(r"[0-9a-f]{40}")


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _size(encoded: str) -> int:
    """The length that counts against REPLY_LIMIT. The worker's socket sends ASCII and takes 64 KiB, and there an emoji
    is 12 characters; the second number keeps an answer full of them below that too."""
    return max(len(encoded), len(json.dumps(encoded)) // 8)


def _clip(value: Any, room: int) -> str:
    """The start of a text that takes at most `room` in the answer, marked when it was cut."""
    text = value if isinstance(value, str) else ""
    if _size(_encode(text)) <= room:
        return text
    text = text[:room]
    while (size := _size(_encode(text + CUT))) > room:
        text = text[:len(text) * room // size]
    return text + CUT


def _get(http, token: str, url: str, permission: str, params: dict[str, Any] | None = None) -> Any:
    try:
        response = http.get(url, token, params=params)
    except Exception as exc:  # requests' connection and timeout errors, without their text
        raise Unreachable("GitHub could not be reached. Try again later.") from exc
    code = response.status_code
    if code == 401:
        raise Revoked("GitHub refused the stored sign-in.")
    if code in (403, 404):
        raise GitHubError(f"GitHub refused this. The sign-in may lack the permission {permission} (read), or what you "
                          f"asked for does not exist (HTTP {code}).")
    if code == 422:
        raise GitHubError("GitHub does not know what you asked for (HTTP 422). Look at the name or the number.")
    if code != 200:
        raise GitHubError(f"GitHub answered HTTP {code}.")
    return _json(response)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GitHubError("GitHub sent an answer the add-on cannot read.")
    return value


def _items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise GitHubError("GitHub sent an answer the add-on cannot read.")
    return [item for item in value if isinstance(item, dict)]


def _count(value: Any) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _part(item: dict[str, Any], key: str) -> dict[str, Any]:
    """An object inside an answer; GitHub sends null for a deleted account or fork."""
    value = item.get(key)
    return value if isinstance(value, dict) else {}


def _author(item: dict[str, Any]) -> str:
    return _clip(_part(item, "user").get("login"), NAME_ROOM)


def _labels(item: dict[str, Any]) -> list[str]:
    labels = item.get("labels")
    return [_clip(label.get("name"), LABEL_ROOM) for label in (labels if isinstance(labels, list) else [])[:LABELS]
            if isinstance(label, dict)]


def _number(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise GitHubError("Give number as a whole number above 0.")
    return value


def _answer(facts: dict[str, Any], content: Any, entries: list[Any], known: int) -> str:
    """The JSON text. entries: the list inside content whose oldest entries, at its end, go first when it is too long.
    known: how many entries there are on GitHub, so that `missing` also counts the ones that were not read."""
    while True:
        text = _encode({**facts, "missing": max(known - len(entries), 0), "text_from_github": content})
        if _size(text) < REPLY_LIMIT or not entries:
            return text
        entries.pop()


def _newest_comments(http, token: str, issue_url: str, permission: str, count: int) -> list[dict[str, Any]]:
    """GitHub lists the comments of one issue oldest first and cannot sort them, so the last pages are read."""
    found: list[dict[str, Any]] = []
    last = (count + COMMENT_LIMIT - 1) // COMMENT_LIMIT
    for page in range(last, max(last - 2, 0), -1):
        found = _items(_get(http, token, issue_url + "/comments", permission,
                            {"per_page": COMMENT_LIMIT, "page": page})) + found
        if len(found) >= COMMENT_LIMIT:
            break
    return [{"author": _author(item), "at": item.get("created_at"), "text": _clip(item.get("body"), COMMENT_ROOM)}
            for item in reversed(found[-COMMENT_LIMIT:])]


def pr_list(http, token: str, repository: str) -> str:
    found = _items(_get(http, token, f"{API}/repos/{repository}/pulls", "Pull requests",
                        {"state": "open", "sort": "created", "direction": "desc", "per_page": LIST_LIMIT}))
    entries = [{"number": item.get("number"), "title": _clip(item.get("title"), LIST_TITLE_ROOM),
                "author": _author(item), "draft": bool(item.get("draft")),
                "branch": _clip(_part(item, "head").get("ref"), NAME_ROOM), "updated_at": item.get("updated_at")}
               for item in found]
    return _answer({"repository": repository, "more_on_github": len(found) >= LIST_LIMIT}, entries, entries,
                   len(entries))


def pr_view(http, token: str, repository: str, number: Any) -> str:
    number, permission = _number(number), "Pull requests"
    url = f"{API}/repos/{repository}/pulls/{number}"
    pull = _object(_get(http, token, url, permission))
    files: list[dict[str, Any]] = []
    room = FILES_ROOM
    for item in _items(_get(http, token, url + "/files", permission, {"per_page": FILE_PAGE})):
        entry = {"name": _clip(item.get("filename"), NAME_ROOM), "status": item.get("status"),
                 "additions": _count(item.get("additions")), "deletions": _count(item.get("deletions"))}
        room -= _size(_encode(entry)) + 2  # the comma and the space between two entries
        if room < 0:
            break
        files.append(entry)
    count = _count(pull.get("comments"))
    comments = _newest_comments(http, token, f"{API}/repos/{repository}/issues/{number}", permission, count)
    content = {
        "title": _clip(pull.get("title"), TITLE_ROOM), "state": "merged" if pull.get("merged") else pull.get("state"),
        "draft": bool(pull.get("draft")), "author": _author(pull), "updated_at": pull.get("updated_at"),
        "branch": _clip(_part(pull, "head").get("ref"), NAME_ROOM), "commit": _part(pull, "head").get("sha"),
        "into": _clip(_part(pull, "base").get("ref"), NAME_ROOM), "additions": _count(pull.get("additions")),
        "deletions": _count(pull.get("deletions")), "text": _clip(pull.get("body"), BODY_ROOM), "files": files,
        "comments": comments,
    }
    facts = {"repository": repository, "number": number,
             "files_missing": max(_count(pull.get("changed_files")) - len(files), 0),
             # The comments on lines of code are another list on GitHub; their number says that they exist.
             "review_comments_not_read": _count(pull.get("review_comments"))}
    return _answer(facts, content, comments, max(count, len(comments)))


def issue_list(http, token: str, repository: str) -> str:
    found: list[dict[str, Any]] = []
    more = True
    for page in range(1, ISSUE_PAGES + 1):
        items = _items(_get(http, token, f"{API}/repos/{repository}/issues", "Issues",
                            {"state": "open", "sort": "created", "direction": "desc", "per_page": ISSUE_PAGE,
                             "page": page}))
        found.extend(item for item in items if "pull_request" not in item)
        more = len(found) > LIST_LIMIT or len(items) >= ISSUE_PAGE
        if len(found) >= LIST_LIMIT or not more:
            break
    entries = [{"number": item.get("number"), "title": _clip(item.get("title"), LIST_TITLE_ROOM),
                "author": _author(item), "labels": _labels(item), "comments": _count(item.get("comments")),
                "updated_at": item.get("updated_at")} for item in found[:LIST_LIMIT]]
    return _answer({"repository": repository, "more_on_github": more}, entries, entries, len(entries))


def issue_view(http, token: str, repository: str, number: Any) -> str:
    number, permission = _number(number), "Issues"
    url = f"{API}/repos/{repository}/issues/{number}"
    issue = _object(_get(http, token, url, permission))
    if "pull_request" in issue:  # GitHub answers for both; a pull request has its own switch
        raise GitHubError("That number is a pull request. Use pr_view.")
    count = _count(issue.get("comments"))
    comments = _newest_comments(http, token, url, permission, count)
    content = {"title": _clip(issue.get("title"), TITLE_ROOM), "state": issue.get("state"), "author": _author(issue),
               "labels": _labels(issue), "updated_at": issue.get("updated_at"),
               "text": _clip(issue.get("body"), BODY_ROOM), "comments": comments}
    return _answer({"repository": repository, "number": number}, content, comments, max(count, len(comments)))


def checks(http, token: str, repository: str, ref: Any) -> str:
    """The Actions runs of one commit. GitHub finds runs by the full commit id only, so that is read first."""
    if isinstance(ref, str) and COMMIT_RE.fullmatch(ref):
        name = ref.lower()
    else:
        name = "heads/" + valid_branch(ref)
    commit = _object(_get(http, token, f"{API}/repos/{repository}/commits/{name}", "Contents",
                          {"per_page": 1})).get("sha")  # per_page limits the commit's files, which are not used
    if not isinstance(commit, str) or not FULL_COMMIT_RE.fullmatch(commit):
        raise GitHubError("GitHub sent an answer the add-on cannot read.")
    body = _object(_get(http, token, f"{API}/repos/{repository}/actions/runs", "Actions",
                        {"head_sha": commit, "per_page": LIST_LIMIT}))
    entries = [{"name": _clip(item.get("name"), NAME_ROOM), "state": item.get("status"),
                "result": item.get("conclusion"), "link": item.get("html_url")}
               for item in _items(body.get("workflow_runs"))]
    return _answer({"repository": repository, "ref": ref, "commit": commit}, entries, entries,
                   max(_count(body.get("total_count")), len(entries)))


READERS: dict[str, Callable[..., str]] = {
    "pr_list": pr_list, "pr_view": pr_view, "issue_list": issue_list, "issue_view": issue_view, "checks": checks,
}
