"""The checked git operations: clone, link, fetch, pull and push, only in a repository that passed every check.

GitRunner runs git with the askpass helper, so the token is never in an argument list, an environment, a remote URL or
a reply. Before git gets the sign-in it checks the folder, the repository's settings and its origin; pull only fetches,
and push sends only the commit that the bundled push guard checked. Fetch, pull and push run in a bare folder of the
worker (github_transfer.py): git settings of a repository are no longer read during a transfer. A clone is made and
checked in a folder of the worker too, and only the finished folder moves to /share. github_access.py holds the
sign-in's state, decides who may ask, and imports what its callers use from here by name; this module imports nothing
from it.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

from app_paths import CONFIG_ROOT
from github_signin import GitHubError, valid_repository
from github_transfer import FETCH_TARGET, FOLDER_PREFIX, transfer_folder

GIT_TIMEOUT_SECONDS = 300
GIT_STALL_SECONDS = 60
# All of a push, its check included. With the last look at the settings (30 s) it ends before the default stall limit
# (task_stall_seconds, 600), which counts a quiet tool call as silence, and before the tool's own limit in server.py.
PUSH_SECONDS = 540
REPLY_LIMIT = 8000
GUARD_PATH = "/usr/share/ha_codex/push_guard.py"
ASKPASS_PATH = "/usr/local/bin/codex-github-askpass"
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
CA_DIR = "/etc/ssl/certs"
# Where the chat page has Clone, Link and Accept, as the refusals name it.
GITHUB_CARD = "Settings > Accounts and connections > GitHub"
FOLDER_EXISTS = "That folder already exists; choose a new folder name."
COPY_PREFIX = ".codex-clone-"  # an unfinished copy in /share; valid_folder() takes no name with a leading dot
# GitHub's refusal of the push itself; a rejected branch or workflow file does not match.
PUSH_REFUSED_RE = re.compile(r"Write access to repository not granted|Permission to \S+ denied"
                             r"|requested URL returned error: 403")

# F4: names Codex passes are checked before they reach git.
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
FOLDER_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")

# F1: the only repository settings a credentialed git command runs with. Anything else (a hook path, a filter,
# fsmonitor, a credential helper, a push URL, an include, a URL rewrite, a proxy) refuses the operation.
ALLOWED_CONFIG_KEYS = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks", "remote.origin.url", "remote.origin.fetch", "user.name",
    "user.email", "pull.ff", "pull.rebase",
})
BRANCH_CONFIG_RE = re.compile(r"^branch\.[^\n]+\.(?:remote|merge)$")
ALLOWED_PROTOCOLS = "https"  # GIT_ALLOW_PROTOCOL: the only protocols git may use
# Set for every git child through the environment, so the guard's own git calls get them too.
CONFIG_OVERRIDES = (
    ("core.hooksPath", "/dev/null"),
    ("core.fsmonitor", "false"),
    ("credential.helper", ""),
    ("credential.useHttpPath", "false"),
    ("core.sshCommand", "false"),
    ("core.alternateRefsCommand", "true"),  # the command `true`: it names no ref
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
# The same least lengths as TOKEN_RE in github_access.py, so every token the worker accepts is also one it removes
# from a text.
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


def fetch_target_allowed(rule: str) -> bool:
    """Whether a fetch rule writes only below FETCH_TARGET. A rule without a target writes no ref."""
    _, colon, target = rule.strip().rpartition(":")
    return not colon or not target or target.startswith(FETCH_TARGET)


def run_group(args: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess:
    """Run a command in its own session. When it does not end in time, everything it started is killed with it."""
    with subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def copy_into(source: Path, folder: int) -> None:
    """Copy what is in source into the open, new folder. Every name must be new there, and no link is followed."""
    with os.scandir(source) as entries:
        for entry in entries:
            if entry.is_symlink():
                os.symlink(os.readlink(entry.path), entry.name, dir_fd=folder)
                continue
            mode = entry.stat(follow_symlinks=False).st_mode & 0o777
            if entry.is_dir(follow_symlinks=False):
                os.mkdir(entry.name, mode, dir_fd=folder)
                inner = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
                try:
                    copy_into(Path(entry.path), inner)
                finally:
                    os.close(inner)
            else:
                made = os.open(entry.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=folder)
                with os.fdopen(made, "wb") as dest, open(entry.path, "rb") as content:
                    shutil.copyfileobj(content, dest)


def rename_new(source: Path, target: Path) -> None:
    """Rename a folder to a target on the same mount that must not exist. The target appears complete or not at all."""
    try:
        os.mkdir(target)  # makes it or refuses, in one step
    except FileExistsError:
        raise GitHubError(FOLDER_EXISTS) from None
    try:
        os.rename(source, target)  # takes the place of the empty folder, and of nothing else
    except BaseException as exc:
        with suppress(OSError):
            os.rmdir(target)  # only while it is empty: what is in it is not from here
        if isinstance(exc, OSError) and exc.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
            raise GitHubError(FOLDER_EXISTS) from None
        raise


def move_new(source: Path, target: Path) -> None:
    """Move a finished folder to a target that must not exist. Across mounts it is first copied to a new folder beside
    the target, and that copy is renamed when it is complete; after a failure only that copy is removed."""
    try:
        try:
            rename_new(source, target)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
        beside = Path(tempfile.mkdtemp(prefix=COPY_PREFIX, dir=target.parent))
        try:
            folder = os.open(beside, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                copy_into(source, folder)
                os.fchmod(folder, source.stat().st_mode & 0o777)  # mkdtemp opens it for the worker only
            finally:
                os.close(folder)
            rename_new(beside, target)
        except BaseException:
            shutil.rmtree(beside, ignore_errors=True)
            raise
    except OSError:
        raise GitHubError("The finished clone could not be written to its new folder.") from None


def _plain_env() -> dict[str, str]:
    """No worker secret and no user git configuration; only what git needs to run."""
    return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/nonexistent", "LANG": "C.UTF-8",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0"}


class GitRunner:
    """Run git for the agent with the stored credential, only in a checked repository under CONFIG_ROOT."""

    def __init__(self, token_reader: Callable[[], str | None], connected: Callable[[], list[str]],
                 config_root: Path = CONFIG_ROOT, askpass: str = ASKPASS_PATH, guard: str = GUARD_PATH,
                 protected: tuple[str, ...] = (".storage", ".git/hooks"), python: str = sys.executable,
                 share_root: Path = Path("/share"), protected_share: tuple[str, ...] = ("HomeAssistant",),
                 used: Callable[[str], Any] = lambda _name: None,
                 pushed: Callable[[str, bool], Any] = lambda _name, _accepted: None,
                 scratch: Callable[[], Path | None] = lambda: None):
        self.token_reader = token_reader
        self.scratch = scratch  # where the bare folder of a transfer is made; None: the system's temporary folder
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
        env["GIT_ALLOW_PROTOCOL"] = ALLOWED_PROTOCOLS
        # M1: a replacement object (refs/replace/*) is never read, by the scan, the guard or the push itself: git reads
        # and sends the commit as it is. The guard runs as a child of these environments, so its git calls get it too.
        env["GIT_NO_REPLACE_OBJECTS"] = "1"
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

    def _git(self, repo: Path, *args: str) -> subprocess.CompletedProcess:
        """A local git step in the repository, without the sign-in; what uses the network runs in transfer()."""
        return subprocess.run(["git", "-C", str(repo), *args], env=self.env(False), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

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
        return self.work_tree(resolved)

    def work_tree(self, resolved: Path) -> Path:
        """The resolved path, when it is the top of a work tree with a real .git folder."""
        dot_git = resolved / ".git"
        if dot_git.is_symlink() or not dot_git.is_dir():
            raise GitHubError("That folder is not a git work tree with its own .git folder.")
        proc = self._git(resolved, "rev-parse", "--show-toplevel")
        if proc.returncode != 0 or Path(proc.stdout.strip()).resolve() != resolved:
            raise GitHubError("That folder is not the top of a git work tree.")
        return resolved

    def check_config(self, repo: Path) -> None:
        """F1: refuse a repository whose settings could run a command, redirect a push or hand out the token, or whose
        fetch rules write outside FETCH_TARGET."""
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
                if lowered == "remote.origin.fetch" and not fetch_target_allowed(value):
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
                              + names + f". Use a fresh copy instead: Clone on the add-on page, {GITHUB_CARD}.")

    def origin_repository(self, repo: Path) -> str:
        """F1: the effective fetch and push URLs (rewrites applied) must both be a connected GitHub repository."""
        connected = {name.lower(): name for name in self.connected()}
        found = None
        for args in (("remote", "get-url", "origin"), ("remote", "get-url", "--push", "origin")):
            proc = self._git(repo, *args)
            urls = [line for line in proc.stdout.splitlines() if line.strip()]
            if proc.returncode != 0 or len(urls) != 1:
                raise GitHubError("The repository needs one origin remote at https://github.com/<owner>/<repository>. "
                                  f"Set it with Link on the add-on page, {GITHUB_CARD}.")
            match = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?", urls[0].strip())
            if not match or match.group(1).lower() not in connected:
                raise GitHubError("The origin remote is not one of the connected GitHub repositories. The owner chooses "
                                  f"one with Clone or Link on the add-on page, {GITHUB_CARD}.")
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

    def fetch_rules(self, repo: Path) -> list[str]:
        """The repository's fetch rules, judged again on the values that the transfer gets."""
        proc = self._git(repo, "config", "--local", "-z", "--get-all", "remote.origin.fetch")
        if proc.returncode not in (0, 1):  # 1: there is none
            raise GitHubError("The repository's git settings could not be read.")
        rules = [rule.strip() for rule in proc.stdout.split("\x00") if rule.strip()]
        if not all(fetch_target_allowed(rule) for rule in rules):
            raise GitHubError("The repository has a fetch rule that the add-on does not use: remote.origin.fetch.")
        return rules

    def transfer(self, repo: Path, name: str):
        """The bare folder from which git talks to GitHub for this repository (github_transfer.py)."""
        return transfer_folder(repo, f"https://github.com/{name}.git", self.fetch_rules(repo), self.env(False),
                               self.scratch())

    def _credentialed(self, repo: Path, name: str, *args: str) -> tuple[int, str]:
        token = self.token_reader()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        with self.transfer(repo, name) as folder:
            try:
                proc = subprocess.run(["git", *args], cwd=folder.path, env=folder.env(self.env(True)),
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                      timeout=GIT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                return 124, "git took too long and was stopped."
            problem = folder.save()  # also after an error: git keeps the branches that it did fetch
        text = redact_token((proc.stdout or "") + (proc.stderr or "") + problem, token) + self.recheck(repo)
        return proc.returncode or int(bool(problem)), text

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
                              f"GitHub, accept it under {GITHUB_CARD} first. When the sign-in opens several, the "
                              "owner chooses one there with Clone or Link.")
        return connected[name.lower()]

    def clone_target(self, name: str, folder: Any) -> Path:
        """/share/<folder>: one folder name (the repository name when none is given), never one that exists."""
        if folder is None or folder == "":
            folder = name.split("/", 1)[1]
        target = Path(os.path.realpath(self.share_root)) / valid_folder(folder)
        self.inside(target)
        if os.path.lexists(target):
            raise GitHubError(FOLDER_EXISTS)
        return target

    def clone(self, repository: Any, folder: Any = None) -> dict[str, Any]:
        """Clone a connected repository into a new folder /share/<folder>. No credential is written into it. Git runs
        and the checks are made in a folder of the worker; the finished clone moves to /share after that, so no setting
        of the target is read."""
        name = self.connected_name(repository)
        target = self.clone_target(name, folder)
        token = self.token_reader()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        parent = self.scratch()
        # One git operation runs at a time, so what a stopped worker left is removed first, as for a transfer.
        for left in parent.glob(FOLDER_PREFIX + "*") if parent else ():
            shutil.rmtree(left, ignore_errors=True)
        with tempfile.TemporaryDirectory(prefix=FOLDER_PREFIX, dir=parent, ignore_cleanup_errors=True) as made:
            hidden = Path(os.path.realpath(made))
            try:
                # --template= gives the new repository no hook files; the overrides cover the rest. In a group of its
                # own: after a stop no part of git still writes into the folder that is removed.
                proc = run_group(["git", "-C", str(hidden), "clone", "--template=", "--origin", "origin",
                                  "--no-recurse-submodules", "--", f"https://github.com/{name}.git", target.name],
                                 self.env(True), GIT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                return reply(False, "git clone took too long and was stopped.")
            text = redact_token((proc.stdout or "") + (proc.stderr or ""), token)
            if proc.returncode != 0:
                return reply(False, "git clone failed.\n" + text)
            finished = self.work_tree(hidden / target.name)
            self.check_config(finished)
            origin = self.origin_repository(finished)
            move_new(finished, target)
        self.used(origin)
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
        repo, repository = self.prepare(path)
        code, text = self._credentialed(repo, repository, "fetch", "--no-recurse-submodules", "--prune", "origin")
        return reply(code == 0, text or ("Fetched." if code == 0 else "git fetch failed."))

    def pull(self, path: Any, branch: Any = None) -> dict[str, Any]:
        """A credentialed fetch of the branch only. The worker never checks out or merges: a work-tree update runs
        filters and other repository settings as the worker, so the agent fast-forwards in its own sandbox."""
        repo, repository = self.prepare(path)
        name = valid_branch(branch) if branch is not None else self.current_branch(repo)
        code, text = self._credentialed(repo, repository, "fetch", "--no-recurse-submodules", "origin",
                                        f"+refs/heads/{name}:refs/remotes/origin/{name}")
        if code != 0:
            return reply(False, text or "git fetch failed.")
        return reply(True, (text + "\n" if text else "") + f"Fetched origin/{name}. The worker does not update the "
                     f"work tree; run `git merge --ff-only origin/{name}` in your own shell to fast-forward.")

    def push(self, path: Any, branch: Any = None) -> dict[str, Any]:
        """Guard, then push: the commit is pinned by id, an added allow mark refuses, then the guard's --push route.
        The check and the push share PUSH_SECONDS, counted from here."""
        deadline = time.monotonic() + PUSH_SECONDS

        def time_left() -> float:
            return max(1, min(GIT_TIMEOUT_SECONDS, deadline - time.monotonic()))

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
        # The scan, the guard and its push run in the bare folder: the same commits, with the remote branches as they were
        # when it was made.
        with self.transfer(repo, repository) as folder:
            env = folder.env(self.env(True))
            try:
                scan = run_group([self.python, "-I", "-c", ALLOW_SCAN, os.path.dirname(self.guard), str(folder.path),
                                  "origin", spec], env, time_left())
            except subprocess.TimeoutExpired:
                return reply(False, "The push check took too long and was stopped; nothing was pushed.")
            if scan.returncode != 0 or not scan.stdout.strip().isdigit():
                return reply(False, "The push could not be checked; nothing was pushed.\n"
                             + redact_token(scan.stderr[-2000:], token) + self.recheck(repo))
            if int(scan.stdout.strip()):
                return reply(False, "An allow mark needs the owner; this push is refused. Nothing was pushed.")
            try:
                guard = run_group([self.python, "-I", self.guard, "--repo", str(folder.path), "--push", "origin", spec],
                                  env, time_left())
            except subprocess.TimeoutExpired:
                # The guard and its git push are gone, but GitHub may have taken the commit before that.
                return reply(False, "The push took too long and was stopped. The result is not known: GitHub may have "
                             f"the commit or not. Fetch, then see whether origin/{name} is at {sha[:12]} before you "
                             "push again.")
            # GitHub has the commit then, so a remote branch that could not be written is only told.
            problem = folder.save() if guard.returncode == 0 else ""
        text = redact_token((guard.stdout or "") + (guard.stderr or "") + problem, token) + self.recheck(repo)
        text = GUARD_ADVICE_RE.sub("push_guard: push refused. The check reads every commit that was not pushed yet, so a "
                                   "new commit that removes what it found does not help. Take it out of the commits "
                                   "that were not pushed yet, then push again.", text)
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
