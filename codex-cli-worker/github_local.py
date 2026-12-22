"""The git work trees on this box that the GitHub Link form can offer: the configuration folder and the folders
directly under /share and the configuration folder.

The list is read for the owner's page only. It reads each folder's own git settings file with `git config`, which
runs no hook and no fsmonitor, and it returns the origin as a host and an owner/repository pair, never as the URL:
a URL can hold a user name or a token (https://user:token@github.com/...), and that text must not reach the page.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable

# A folder with more entries than this is not read past the limit, so one large folder cannot slow the page.
MAX_ENTRIES = 500
# The page shows a short menu; more repositories than this are left out, and `more` says so.
MAX_RESULTS = 100

# The origin forms git accepts for GitHub-like hosts: https or ssh URLs, and the scp form user@host:owner/repo.
# The user-info part is matched and dropped, never kept.
_URL_RE = re.compile(r"(?:https?|ssh|git)://(?:[^@/]*@)?(?P<host>[A-Za-z0-9.-]+)(?::\d+)?/(?P<path>[^?#]+)")
_SCP_RE = re.compile(r"(?:[^@/:]+@)?(?P<host>[A-Za-z0-9.-]+):(?P<path>[^/][^?#]*)")
_REPO_RE = re.compile(r"(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+?)(?:\.git)?/?")


@dataclass(frozen=True)
class LocalRepository:
    """One work tree for the page: no URL, no user name, no token."""

    name: str
    path: str
    origin_host: str | None
    origin_repository: str | None
    linked: bool


def parse_origin(url: str) -> tuple[str | None, str | None]:
    """The host and owner/repository of an origin URL, or (host, None) or (None, None) when it has no such form."""
    text = url.strip()
    match = _URL_RE.fullmatch(text) or (None if "://" in text else _SCP_RE.fullmatch(text))
    if not match:
        return None, None
    host = match.group("host").lower()
    repo = _REPO_RE.fullmatch(match.group("path"))
    return host, (f"{repo.group('owner')}/{repo.group('name')}" if repo else None)


def read_origin(folder: Path, env: dict[str, str]) -> str:
    """The folder's own origin URL from its local settings file, or "" when it has none or git cannot read it."""
    try:
        proc = subprocess.run(["git", "-C", str(folder), "config", "--local", "--no-includes", "--get-all",
                               "remote.origin.url"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    urls = [line for line in proc.stdout.splitlines() if line.strip()]
    # Two origin URLs make the origin unclear, and Link refuses such a folder anyway.
    return urls[0] if proc.returncode == 0 and len(urls) == 1 else ""


def is_work_tree(folder: Path) -> bool:
    """A real folder (not a link) with its own real .git folder, the same test Link applies."""
    dot_git = folder / ".git"
    return not folder.is_symlink() and folder.is_dir() and not dot_git.is_symlink() and dot_git.is_dir()


def candidates(root: Path, protected: Iterable[str]) -> list[Path]:
    """The root itself and the folders directly under it, in name order, without the protected ones."""
    blocked = {item.split("/")[0] for item in protected}
    try:
        entries = sorted(root.iterdir(), key=lambda entry: entry.name)[:MAX_ENTRIES]
    except OSError:
        return []
    return [root, *(entry for entry in entries if entry.name not in blocked)]


def list_local(roots: Iterable[tuple[Path, tuple[str, ...]]], connected: Iterable[str],
               env: dict[str, str], read: Callable[[Path, dict[str, str]], str] = read_origin) -> dict:
    """The work trees under each (root, protected folders) pair, as the page's JSON: repositories and more."""
    known = {name.lower(): name for name in connected}
    found: list[LocalRepository] = []
    for root, protected in roots:
        for folder in candidates(root, protected):
            if is_work_tree(folder):
                host, repository = parse_origin(read(folder, env))
                linked = host == "github.com" and repository is not None and repository.lower() in known
                found.append(LocalRepository(folder.name or folder.as_posix(), folder.as_posix(), host,
                                             known[repository.lower()] if linked else repository, linked))
    return {"repositories": [asdict(item) for item in found[:MAX_RESULTS]], "more": len(found) > MAX_RESULTS}
