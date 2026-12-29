"""A bare folder of the worker, from which git talks to GitHub: git settings of a repository are no longer read during
a transfer.

The folder has its own settings file, a copy of the repository's branches, tags and remote branches, and nothing else.
Git reads and writes the objects in the repository itself (GIT_OBJECT_DIRECTORY). After the transfer, save() writes the
changed remote branches and the new tags into the repository with `git update-ref`, again with settings of the worker;
it never writes a local branch.
github_runner.py decides what is transferred and runs it.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from github_signin import GitHubError

# The only place a fetch rule may write. `fetch --prune` removes what the remote lacks wherever a rule writes, so a rule
# that writes into refs/heads/ would remove local branches.
FETCH_TARGET = "refs/remotes/origin/"
TAGS = "refs/tags/"
COPIED_REFS = ("refs/heads", "refs/tags", "refs/remotes")
LOCAL_SECONDS = 30
FOLDER_PREFIX = "transfer-"
OBJECT_ID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# What a fetch rule may not hold: git takes none of these in a ref name, and they would end the quoted value.
UNSAFE_RULE_RE = re.compile(r'[\x00-\x20\x7f"\\]')


def _git(args: list[str], env: dict[str, str], text: str | None = None) -> subprocess.CompletedProcess:
    """A local git step. A ref name can hold bytes that are not UTF-8, and they go back to git unchanged."""
    source = {"stdin": subprocess.DEVNULL} if text is None else {"input": text}
    return subprocess.run(["git", *args], env=env, capture_output=True, encoding="utf-8", errors="surrogateescape",
                          timeout=LOCAL_SECONDS, **source)


def _refs(where: list[str], env: dict[str, str]) -> dict[str, str]:
    """Each branch, tag and remote branch with its object id. A symbolic ref (origin/HEAD) is left out: as a plain copy
    `fetch --prune` would remove it."""
    proc = _git([*where, "for-each-ref", "--format=%(objectname) %(refname) %(symref)", *COPIED_REFS], env)
    if proc.returncode != 0:
        raise GitHubError("The repository's branches could not be read.")
    refs = {}
    for line in proc.stdout.split("\n"):
        if line:
            object_id, name, target = line.split(" ", 2)
            if not target:
                refs[name] = object_id
    return refs


def _shallow(repo: Path) -> list[str]:
    """The commits at which a shallow repository ends; without them git would look for parents that are not there."""
    try:
        # Never through a link, and never waiting on a pipe.
        fd = os.open(repo / ".git" / "shallow", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError:
        raise GitHubError("The repository's shallow file could not be read.") from None
    with os.fdopen(fd, encoding="ascii", errors="replace") as handle:
        lines = handle.read().split()
    if not all(OBJECT_ID_RE.fullmatch(line) for line in lines):
        raise GitHubError("The repository's shallow file could not be read.")
    return lines


def _origin_merges(repo: Path, env: dict[str, str]) -> list[str]:
    where = ["-C", str(repo)]
    head = _git([*where, "symbolic-ref", "--quiet", "HEAD"], env)
    if head.returncode or not head.stdout.startswith("refs/heads/"):
        return []
    branch = head.stdout.removeprefix("refs/heads/").removesuffix("\n")
    remote = _git([*where, "config", "--null", "--get", f"branch.{branch}.remote"], env)
    if remote.returncode or remote.stdout != "origin\0":
        return []
    merges = _git([*where, "config", "--null", "--get-all", f"branch.{branch}.merge"], env)
    return [ref for ref in merges.stdout.split("\0") if ref and not UNSAFE_RULE_RE.search(ref)]


def _settings(url: str, rules: list[str], merges: list[str]) -> str:
    """The settings file of the bare folder.

    No clean-up may run here: it would remove objects that only the repository knows to be in use (its index, its
    stash, its reflog), because this folder shares the objects and has only a part of the refs.
    """
    lines = ["[core]", "\trepositoryformatversion = 0", "\tbare = true", "[gc]", "\tauto = 0",
             "[maintenance]", "\tauto = false", '[remote "origin"]', f'\turl = "{url}"', "\tfollowRemoteHEAD = never"]
    lines.extend(f'\tfetch = "{rule}"' for rule in rules)
    if merges:
        lines.extend(('[branch "none"]', "\tremote = origin"))
        lines.extend(f'\tmerge = "{ref}"' for ref in merges)
    return "\n".join(lines) + "\n"


class TransferFolder:
    def __init__(self, path: Path, repo: Path, url: str, rules: list[str], local_env: dict[str, str]):
        self.path = path
        self.repo = repo
        self.local_env = local_env  # without the sign-in; for the steps that do not use the network
        if any(UNSAFE_RULE_RE.search(rule) for rule in rules):
            raise GitHubError("The repository has a fetch rule that git cannot use: remote.origin.fetch.")
        self.before = _refs(["-C", str(repo)], local_env)
        shallow = _shallow(repo)
        (path / "refs").mkdir()
        (path / "objects").mkdir()
        (path / "HEAD").write_text("ref: refs/heads/none\n", encoding="ascii")
        (path / "config").write_text(_settings(url, rules, _origin_merges(repo, local_env)),
                                     encoding="utf-8", errors="surrogateescape")
        (path / "packed-refs").write_text("".join(f"{object_id} {name}\n" for name, object_id in self.before.items()),
                                          encoding="utf-8", errors="surrogateescape")
        if shallow:
            (path / "shallow").write_text("\n".join(shallow) + "\n", encoding="ascii")

    def env(self, base: dict[str, str]) -> dict[str, str]:
        """The environment that makes git use this folder's settings and refs with the repository's objects."""
        return {**base, "GIT_DIR": str(self.path), "GIT_OBJECT_DIRECTORY": str(self.repo / ".git" / "objects")}

    def save_env(self) -> dict[str, str]:
        """The environment for writing the repository's own refs, also with the worker's settings: a second folder with
        links to the refs and their logs. Git follows such links, and the clean-up removes only the links."""
        folder, source = self.path / "save", self.repo / ".git"
        folder.mkdir()
        (folder / "HEAD").write_text("ref: refs/heads/none\n", encoding="ascii")
        (folder / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = true\n"
                                       "\tlogAllRefUpdates = true\n", encoding="ascii")
        (source / "logs").mkdir(exist_ok=True)  # git makes no folder through a link that leads nowhere
        for name in ("refs", "logs", "packed-refs"):
            (folder / name).symlink_to(source / name)
        return {**self.env(self.local_env), "GIT_DIR": str(folder)}

    def save_fetch_head(self) -> None:
        source = self.path / "FETCH_HEAD"
        if not source.exists():
            return
        directory = os.open(self.repo / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            lock = "FETCH_HEAD.lock"
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as dest, source.open("rb") as fetched:
                    shutil.copyfileobj(fetched, dest)
                os.replace(lock, "FETCH_HEAD", src_dir_fd=directory, dst_dir_fd=directory)
            except BaseException:
                os.unlink(lock, dir_fd=directory)
                raise
        finally:
            os.close(directory)

    def save(self) -> str:
        """Write what the transfer changed into the repository; return what went wrong, or ""."""
        try:
            return self._save()
        except subprocess.TimeoutExpired:
            return "The local git updates took too long and were stopped.\n"

    def _save(self) -> str:
        now = _refs([], self.env(self.local_env))
        # Removals first and on their own: git refuses to remove origin/a and to make origin/a/b in one step.
        steps = (
            [f"delete {name} {object_id}" for name, object_id in self.before.items()
             if name.startswith(FETCH_TARGET) and name not in now],
            [f"update {name} {object_id} {self.before.get(name, '0' * len(object_id))}"
             for name, object_id in now.items()
             if name.startswith(FETCH_TARGET) and self.before.get(name) != object_id],
            [f"create {name} {object_id}" for name, object_id in now.items()
             if name.startswith(TAGS) and name not in self.before],
        )
        problems = []
        try:
            env = self.save_env()
        except OSError:
            return "The fetched branches could not be written.\n"
        for commands in steps:
            if commands:
                # --no-deref: a symbolic ref with that name is replaced, and the branch it names is not written.
                proc = _git(["update-ref", "--no-deref", "-m", "fetch", "--stdin"], env, "\n".join(commands) + "\n")
                if proc.returncode != 0:
                    problems.append(proc.stderr.encode("utf-8", "replace").decode("utf-8").strip())
        if problems:
            return "The fetched branches could not all be written.\n" + "\n".join(problems)
        try:
            self.save_fetch_head()
        except OSError:
            return "FETCH_HEAD could not be written.\n"
        return ""


@contextmanager
def transfer_folder(repo: Path, url: str, rules: list[str], local_env: dict[str, str],
                    parent: Path | None = None) -> Iterator[TransferFolder]:
    """A new folder for one transfer, removed after it. parent: a folder that no sandbox sees; one transfer runs there
    at a time, so what a stopped worker left in it is removed first."""
    for left in parent.glob(FOLDER_PREFIX + "*") if parent else ():
        shutil.rmtree(left, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=FOLDER_PREFIX, dir=parent, ignore_cleanup_errors=True) as path:
        yield TransferFolder(Path(path), repo, url, rules, local_env)
