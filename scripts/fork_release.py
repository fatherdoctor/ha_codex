"""Tag a release only after its checks, and roll back by releasing the last good code under a new version.

Commands (run from a clone of fatherdoctor/ha_codex):

  fork_release.py check-tag <version>
      Show whether <version> may be tagged, and which commit the tag would point at. Changes nothing.

  fork_release.py tag <version> [--push]
      Create the annotated tag v<version>. A stable release needs a release record,
      release/canary-passes/v<version>.json on HEAD: green CI and a passed update test
      ("checks": {"ci": "pass", "update test": "pass"}). The record names the exact commit to release; the tag goes
      on that commit. The script also asks GitHub for the checks of that commit and refuses a red or missing one. The maintainer's checks on a real Home Assistant come after the release, so they are added
      to the record later ("after_update"), and a record that already holds them is refused. A record of the old lab
      test (release/lab-passes/) counts only for a version that is already tagged, as the target of a rollback.
      A rollback release (see below) needs no new checks: its record names the version it restores, this script
      proves the code is that version's code, and the tag goes on the commit that added the record.
      --push sends the tag to origin, which starts the release workflow when it is enabled.
      A beta version (0.2.0-beta.1) is tagged from a checkout of the beta branch. Its release record needs green
      CI only ("checks": {"ci": "pass"}), and it must be newer than every tag, stable or beta. A stable version
      must be newer than every stable tag.

  fork_release.py rollback <good-version> [--to <new-version>] [--accept-stored-data]
      Prepare a roll-forward rollback in the working tree: the app (codex-cli-worker/) and the integration
      (custom_components/) as they were at tag v<good-version>, under the next version number, with its own entry
      as the only one in the changelog, and a rollback record. Home Assistant offers it as an ordinary update, so
      nobody at the house has to do anything. Review, commit, open a pull request and merge it; then run `tag` on
      main. It stops when a version newer than the good one changed the stored data. The notes of each version are
      read from its own tag, so fetch all tags first: a tag that is missing or has no notes stops the rollback.

Docs: docs/updates-and-rollback.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER_CONFIG = "codex-cli-worker/config.yaml"
MANIFEST = "custom_components/codex_cli/manifest.json"
CHANGELOG = "codex-cli-worker/CHANGELOG.md"
CODE_PATHS = ("codex-cli-worker", "custom_components")
# Records of new releases.
CANARY_DIR = "release/canary-passes"
# Records of the old lab test (valid for versions already tagged), and the records of rollbacks.
RECORD_DIR = "release/lab-passes"
RECORD_KINDS = {CANARY_DIR: ("canary",), RECORD_DIR: ("lab-pass", "rollback")}
# What a release needs before its tag.
BETA_CHECKS = ("ci",)
STABLE_CHECKS = ("ci", "update test")
# GitHub's own results for the commit of a stable release. Each of these must be there and green; a name that ends in
# "(" stands for every job that begins so.
CHECK_RUNS_URL = "https://api.github.com/repos/fatherdoctor/ha_codex/commits/{commit}/check-runs?per_page=100&page={page}"
REQUIRED_CHECKS = ("worker-tests", "release-package", "validate-hacs", "hassfest", "apparmor-317",
                   "Browser and auth (", "Container (amd64)", "Container (aarch64)")
# The daily look at the upstream project runs on the same commit and says nothing about this code.
OTHER_CHECKS = ("watch",)
# What the maintainer checks on a real Home Assistant after the update to a stable release.
AFTER_UPDATE_CHECKS = (
    "sign in",
    "change the model",
    "change the mode",
    "a chat from before the update",
    "a schedule runs",
    "GitHub",
    "the sandbox starts",
    "one light on and off",
)
# A stable release comes from main. A beta may come from the beta branch, so only stable versions are checked.
MAIN_REF = "origin/main"
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:\.\d+)?")
# A beta has three numbers: Home Assistant cannot compare 0.1.81.3-beta.1 with 0.1.81.3, but it can compare
# 0.2.0-beta.1 with 0.2.0 (the beta comes first).
BETA_PATTERN = re.compile(r"(?P<base>\d+\.\d+\.\d+)-beta\.(?P<number>\d+)")
CONFIG_VERSION = re.compile(r'^version:\s*"?(?P<version>[^"\n]+?)"?\s*$', re.MULTILINE)
MANIFEST_VERSION = re.compile(r'^(?P<lead>\s*"version":\s*")(?P<version>[^"]+)(?P<trail>")', re.MULTILINE)
# A changelog bullet that starts this way marks a release whose stored data an older build may not read.
STORED_DATA_MARK = "Stored data:"
# The last line of the changelog, the same as in changelog_notes.py. It belongs to no version.
EARLIER_LINE = "[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)"


class ReleaseError(Exception):
    """A release rule was not met; the message says which."""


def git(*args: str, root: Path = ROOT, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=root, check=False, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout if result.returncode == 0 else ""


def show(rev: str, path: str, root: Path = ROOT) -> str:
    result = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise ReleaseError(f"{path} does not exist at {rev}")
    return result.stdout


def is_beta(version: str) -> bool:
    return BETA_PATTERN.fullmatch(version) is not None


def check_version_text(version: str, allow_beta: bool = False) -> None:
    if VERSION_PATTERN.fullmatch(version) is not None:
        return
    if allow_beta and is_beta(version):
        return
    expected = "0.1.81.2 or a beta such as 0.2.0-beta.1" if allow_beta else "0.1.81.2"
    raise ReleaseError(f"expected a version like {expected}, got {version!r}")


def version_key(version: str) -> tuple[tuple[int, ...], int, int]:
    """Sort key: the numbers, then a beta before the stable release of the same numbers."""
    beta = BETA_PATTERN.fullmatch(version)
    if beta is not None:
        return tuple(int(part) for part in beta.group("base").split(".")), 0, int(beta.group("number"))
    return tuple(int(part) for part in version.split(".")), 1, 0


def released_versions(root: Path = ROOT, include_beta: bool = False) -> list[str]:
    """The versions of the v* tags in this clone; beta tags only when asked."""
    versions = []
    for tag in git("tag", "--list", "v*", root=root).split():
        version = tag[1:]
        if VERSION_PATTERN.fullmatch(version) or (include_beta and is_beta(version)):
            versions.append(version)
    return versions


def next_version(current: str) -> str:
    """The fork's next build number: upstream's version plus one more fork build (0.1.81.1 -> 0.1.81.2)."""
    check_version_text(current)
    parts = current.split(".")
    if len(parts) == 3:
        return f"{current}.1"
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def versions_at(rev: str, root: Path = ROOT) -> tuple[str, str]:
    config = CONFIG_VERSION.search(show(rev, WORKER_CONFIG, root))
    manifest = json.loads(show(rev, MANIFEST, root)).get("version")
    if config is None or not manifest:
        raise ReleaseError(f"no version in {WORKER_CONFIG} or {MANIFEST} at {rev}")
    return config.group("version"), manifest


def changelog_sections(text: str) -> list[tuple[str, list[str]]]:
    """[(version, lines)] in file order. The file of today has one version; at an old tag it has more, newest first."""
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.strip() == EARLIER_LINE:
            continue
        heading = re.match(r"^## (\S+)", line)
        if heading:
            sections.append((heading.group(1), []))
        elif sections:
            sections[-1][1].append(line)
    return sections


def check_release_files(version: str, rev: str, root: Path = ROOT) -> None:
    """The app, the integration and the changelog all say <version> at <rev>, and the changelog has no other version."""
    config, manifest = versions_at(rev, root)
    if config != version or manifest != version:
        raise ReleaseError(
            f"at {rev[:12]} the app says {config} and the integration says {manifest}, not {version}"
        )
    text = show(rev, CHANGELOG, root)
    sections = changelog_sections(text)
    for heading, lines in sections:
        if heading == version:
            if re.search(rf"^## {re.escape(version)} \(unreleased\)\s*$", text, re.MULTILINE):
                raise ReleaseError(
                    f"{CHANGELOG} still marks {version} as (unreleased) at {rev[:12]}; "
                    "remove the mark, merge, and name that commit in the release record"
                )
            if not "\n".join(lines).strip():
                raise ReleaseError(f"{CHANGELOG} has a heading for {version} but no notes")
            if len(sections) > 1:
                # The release build refuses this too, but only after the tag is pushed.
                raise ReleaseError(f"{CHANGELOG} holds more than one version at {rev[:12]}; keep only {version}")
            return
    raise ReleaseError(f"{CHANGELOG} has no heading for {version} at {rev[:12]}")


@dataclass
class Record:
    version: str
    commit: str
    result: str
    kind: str
    rollback_of: str | None
    raw: dict
    path: str


def read_record(version: str, root: Path = ROOT, rev: str = "HEAD") -> Record:
    """The one record of <version>: a release record, or else a lab or rollback record."""
    found = []
    for folder in (CANARY_DIR, RECORD_DIR):
        path = f"{folder}/v{version}.json"
        try:
            found.append((folder, path, show(rev, path, root)))
        except ReleaseError:
            continue
    if not found:
        raise ReleaseError(
            f"no release record {CANARY_DIR}/v{version}.json on {rev}: a stable release needs green CI and a passed "
            "update test, a beta needs green CI"
        )
    if len(found) > 1:
        raise ReleaseError(f"two records for {version} on {rev}: {found[0][1]} and {found[1][1]}; keep only one")
    folder, path, text = found[0]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ReleaseError(f"{path} is not a JSON object")
    if data.get("version") != version:
        raise ReleaseError(f"{path} is for version {data.get('version')!r}, not {version}")
    # Old lab records may leave the kind out; a release record always names it.
    kind = data.get("kind", "lab-pass" if folder == RECORD_DIR else None)
    if kind not in RECORD_KINDS[folder]:
        raise ReleaseError(f"{path} has kind {kind!r}; expected {' or '.join(RECORD_KINDS[folder])}")
    return Record(
        version=version,
        commit=str(data.get("commit", "")),
        result=str(data.get("result", "")),
        kind=kind,
        rollback_of=data.get("rollback_of"),
        raw=data,
        path=path,
    )


def require_passes(where: str, checks: object, names: tuple[str, ...]) -> None:
    """Every named check is there, and every check that is there says pass."""
    if not isinstance(checks, dict) or not checks:
        raise ReleaseError(f"{where} lists no checks")
    failed = [name for name, result in checks.items() if result != "pass"]
    if failed:
        raise ReleaseError(f"{where} has checks that are not 'pass': {', '.join(failed)}")
    missing = [name for name in names if name not in checks]
    if missing:
        raise ReleaseError(f"{where} does not have the check: {', '.join(missing)}")


def check_before_tag(record: Record) -> None:
    """The record shows what its version needs before a tag."""
    require_passes(record.path, record.raw.get("checks"), BETA_CHECKS if is_beta(record.version) else STABLE_CHECKS)


def check_after_update(record: Record) -> None:
    """The record shows that the released version passed every check on the maintainer's Home Assistant."""
    after = record.raw.get("after_update")
    if not isinstance(after, dict):
        raise ReleaseError(
            f"{record.path} has no after_update: nobody recorded the checks of {record.version} on a real "
            "Home Assistant, so a rollback cannot rely on it"
        )
    try:
        date.fromisoformat(after.get("on"))
    except (TypeError, ValueError):
        raise ReleaseError(
            f"after_update in {record.path} needs \"on\" as a date like 2026-12-01, got {after.get('on')!r}"
        ) from None
    require_passes(f"after_update in {record.path}", after.get("checks"), AFTER_UPDATE_CHECKS)


def fetch_check_runs(commit: str) -> list[dict]:
    """Read every check run of a commit from GitHub. The repository is public, so no sign-in is needed."""
    runs: list[dict] = []
    for page in range(1, 11):
        request = urllib.request.Request(CHECK_RUNS_URL.format(commit=commit, page=page),
                                         headers={"Accept": "application/vnd.github+json", "User-Agent": "fork-release"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                batch = json.load(response)["check_runs"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ReleaseError(f"could not read the checks of {commit[:12]} from GitHub: {exc}") from None
        runs += batch
        if len(batch) < 100:
            return runs
    raise ReleaseError(f"{commit[:12]} has more than 1000 checks on GitHub; look at them by hand")


def require_green_checks(commit: str, fetch: Callable[[str], list[dict]] = fetch_check_runs) -> None:
    """GitHub shows every required check of the commit as passed, and no other check as failed.

    A job can run more than once on a commit. The newest run counts; a skipped one does not, because the daily run
    skips the jobs that ran at the push.
    """
    newest: dict[str, dict] = {}
    for item in fetch(commit):
        name = str(item.get("name"))
        if name in OTHER_CHECKS or item.get("conclusion") == "skipped":
            continue
        if name not in newest or str(item.get("started_at") or "") >= str(newest[name].get("started_at") or ""):
            newest[name] = item
    bad = [f"{name} ({item.get('conclusion') or item.get('status')})" for name, item in sorted(newest.items())
           if item.get("conclusion") != "success"]
    if bad:
        raise ReleaseError(f"GitHub does not show {commit[:12]} as green: {', '.join(bad)}")
    missing = [need for need in REQUIRED_CHECKS
               if not any(name.startswith(need) if need.endswith("(") else name == need for name in newest)]
    if missing:
        raise ReleaseError(f"GitHub has no result for {commit[:12]} from: {', '.join(missing)}")


def read_restorable_record(good: str, root: Path = ROOT, rev: str = "HEAD") -> Record:
    """The record of a version that a rollback may restore: it ran well on a real install, or passed the old lab test."""
    check_version_text(good)
    record = read_record(good, root, rev)
    if record.kind == "rollback" or record.result != "pass":
        raise ReleaseError(f"{good} has no passed record of its own; roll back only to a build that passed")
    if record.kind == "canary":
        check_before_tag(record)
        check_after_update(record)
    return record


def resolve_commit(rev: str, root: Path = ROOT) -> str:
    sha = git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", root=root, check=False).strip()
    if not sha:
        raise ReleaseError(f"{rev!r} is not a commit in this clone (fetch first?)")
    return sha


def is_ancestor(commit: str, of: str, root: Path = ROOT) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], cwd=root, check=False).returncode == 0


def tag_exists(tag: str, root: Path = ROOT) -> bool:
    return bool(git("tag", "--list", tag, root=root).strip())


def without_version(path: str, text: str) -> str:
    if path.endswith("config.yaml"):
        return CONFIG_VERSION.sub("version: <version>", text, count=1)
    if path.endswith("manifest.json"):
        return MANIFEST_VERSION.sub(r"\g<lead><version>\g<trail>", text, count=1)
    return text


def check_same_code(good_rev: str, new_rev: str, root: Path = ROOT) -> None:
    """Everything under the app and the integration is identical, apart from the version and the changelog."""
    changed = git("diff", "--name-only", good_rev, new_rev, "--", *CODE_PATHS, root=root).split()
    for path in changed:
        if path == CHANGELOG:
            continue
        if path in (WORKER_CONFIG, MANIFEST) and (
            without_version(path, show(good_rev, path, root)) == without_version(path, show(new_rev, path, root))
        ):
            continue
        raise ReleaseError(f"rollback differs from {good_rev} in {path}, not only in its version")


def plan_tag(version: str, root: Path = ROOT, base: str = "HEAD",
             check_ci: Callable[[str], None] = require_green_checks) -> tuple[str, str]:
    """Return (commit to tag, why it may be tagged), or raise ReleaseError.

    check_ci asks GitHub about the commit of a stable release. The workflows do not run on a push to the beta branch,
    and a rollback must stay possible while GitHub's checks do not run, so those two rely on their record.
    """
    check_version_text(version, allow_beta=True)
    tag = f"v{version}"
    if tag_exists(tag, root):
        raise ReleaseError(f"{tag} already exists; a release is never re-tagged (release the next version)")
    record = read_record(version, root, base)
    if record.kind == "lab-pass":
        # The tag does not exist (checked above), so this is a new release, not the target of a rollback.
        raise ReleaseError(
            f"{version} has only a lab record; a new release needs a release record, {CANARY_DIR}/v{version}.json"
        )
    if record.result != "pass":
        raise ReleaseError(f"the release record for {version} says result {record.result!r}, not 'pass'")
    if record.kind == "canary":
        check_before_tag(record)
        if "after_update" in record.raw:
            raise ReleaseError(
                f"{record.path} holds after_update, but {version} is not released yet, so nobody can have updated to it"
            )
    if record.kind == "rollback":
        # A rollback is tagged on the commit that added its record: the merged rollback itself.
        record.commit = git("log", "-1", "--format=%H", base, "--", record.path, root=root).strip()
    elif re.fullmatch(r"[0-9a-f]{40}", record.commit) is None:
        raise ReleaseError(f"the record for {version} must name the full 40-character commit it covers")
    commit = resolve_commit(record.commit, root)
    if not is_ancestor(commit, base, root):
        raise ReleaseError(f"{commit[:12]} is not on {base}: tag only merged commits")
    if not is_beta(version) and not is_ancestor(commit, MAIN_REF, root):
        raise ReleaseError(f"{commit[:12]} is not on {MAIN_REF}: a stable release comes from main (fetch first?)")
    check_release_files(version, commit, root)
    # A stable install sees only stable releases. A beta install sees the beta branch, which takes every stable
    # release too, so a beta must be newer than all of them.
    newest = max(released_versions(root, include_beta=is_beta(version)), key=version_key, default=None)
    if newest is not None and version_key(version) <= version_key(newest):
        raise ReleaseError(f"{version} is not newer than {newest}; Home Assistant would not offer it as an update")
    if record.kind == "rollback" and is_beta(version):
        raise ReleaseError("a rollback is a stable release; give it a stable version")
    if record.kind == "canary":
        if is_beta(version):
            return commit, f"release record {record.path}"
        check_ci(commit)
        return commit, f"release record {record.path}, and green checks on GitHub"
    good = record.rollback_of
    if not good:
        raise ReleaseError(f"rollback record for {version} does not say which version it restores")
    good_record = read_restorable_record(good, root, base)
    good_tag = f"v{good}"
    if not tag_exists(good_tag, root):
        raise ReleaseError(f"{good_tag} is not tagged here; fetch tags first")
    check_same_code(good_tag, commit, root)
    return commit, f"rollback: same app and integration code as {good_tag} (its record: {good_record.path})"


def cmd_check_tag(args: argparse.Namespace) -> int:
    commit, why = plan_tag(args.version)
    print(f"v{args.version} may be tagged on {commit}: {why}")
    return 0


def cmd_tag(args: argparse.Namespace) -> int:
    commit, why = plan_tag(args.version)
    tag = f"v{args.version}"
    git("tag", "-a", tag, commit, "-m", f"{tag}\n\n{why}")
    print(f"tagged {tag} on {commit}: {why}")
    if args.push:
        git("push", "origin", tag)
        print(f"pushed {tag}")
    else:
        print(f"not pushed; to publish: git push origin {tag}")
    return 0


def recorded_versions(root: Path = ROOT) -> list[str]:
    """The versions that have a record on HEAD, in either folder."""
    versions = []
    for folder in RECORD_KINDS:
        for path in git("ls-tree", "--name-only", "HEAD", f"{folder}/", root=root).split():
            version = Path(path).name.removeprefix("v").removesuffix(".json")
            if VERSION_PATTERN.fullmatch(version) or is_beta(version):
                versions.append(version)
    return versions


def stored_data_changes(good: str, root: Path = ROOT) -> list[str]:
    """Versions newer than <good>, betas too, whose notes say the stored data changed.

    The changelog holds one version, so the notes of each version are read at its own tag. A record names a version
    whose tag this clone may not have. The version on HEAD may have no tag yet, so its notes are read there too.
    Notes that cannot be read raise ReleaseError: they may hold the mark.
    """
    current, _ = versions_at("HEAD", root)
    known = {*released_versions(root, include_beta=True), *recorded_versions(root)}
    found = set()
    for version, rev in [*((version, f"refs/tags/v{version}") for version in known), (current, "HEAD")]:
        if version_key(version) <= version_key(good):
            continue
        if rev != "HEAD" and not tag_exists(f"v{version}", root):
            raise ReleaseError(f"v{version} has a record but is not tagged here, so its notes cannot be read; "
                               "fetch tags first")
        lines = dict(changelog_sections(show(rev, CHANGELOG, root))).get(version, [])
        if not "\n".join(lines).strip():
            raise ReleaseError(f"{CHANGELOG} at {rev} has no notes for {version}, so nobody can tell whether it "
                               "changed stored data")
        if any(STORED_DATA_MARK in line for line in lines):
            found.add(version)
    return sorted(found, key=version_key)


def rollback(good: str, new: str | None, accept_stored_data: bool, root: Path = ROOT) -> str:
    check_version_text(good)
    good_tag = f"v{good}"
    if not tag_exists(good_tag, root):
        raise ReleaseError(f"{good_tag} is not tagged here; fetch tags first")
    if git("status", "--porcelain", root=root).strip():
        raise ReleaseError("the working tree has changes; start the rollback from a clean checkout")
    read_restorable_record(good, root)
    current, _ = versions_at("HEAD", root)
    newest_tag = max(released_versions(root), key=version_key)
    new = new or next_version(max(current, newest_tag, key=version_key))
    check_version_text(new)
    if version_key(new) <= max(version_key(current), version_key(newest_tag)):
        raise ReleaseError(f"{new} must be newer than {current} and {newest_tag}")
    risky = stored_data_changes(good, root)
    if risky and not accept_stored_data:
        raise ReleaseError(
            f"releases {', '.join(risky)} changed stored data that {good} may not read; "
            "check that by hand, then pass --accept-stored-data"
        )

    git("restore", f"--source={good_tag}", "--staged", "--worktree", "--", *CODE_PATHS, root=root)
    config_path = root / WORKER_CONFIG
    config_path.write_text(CONFIG_VERSION.sub(f'version: "{new}"', config_path.read_text(encoding="utf-8"), count=1),
                           encoding="utf-8")
    manifest_path = root / MANIFEST
    manifest_path.write_text(
        MANIFEST_VERSION.sub(rf"\g<lead>{new}\g<trail>", manifest_path.read_text(encoding="utf-8"), count=1),
        encoding="utf-8",
    )
    entry = (
        f"## {new}\n\n"
        f"- Rollback: the app and the integration are exactly {good} again, released under a new number so "
        f"Home Assistant offers it as an ordinary update. Nothing needs to be done at the house; update as usual.\n\n"
    )
    (root / CHANGELOG).write_text(f"# Changelog\n\n{entry}{EARLIER_LINE}\n", encoding="utf-8")
    record_path = root / RECORD_DIR / f"v{new}.json"
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(
        json.dumps(
            {
                "version": new,
                "kind": "rollback",
                "rollback_of": good,
                "result": "pass",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    git("add", "--", *CODE_PATHS, RECORD_DIR, root=root)
    return new


def cmd_rollback(args: argparse.Namespace) -> int:
    new = rollback(args.good, args.to, args.accept_stored_data)
    print(f"prepared {new}: the code of v{args.good}, staged. Commit, open a pull request and merge it; then")
    print(f"on main: python3 scripts/fork_release.py tag {new} --push")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-tag", help="show whether a version may be tagged")
    check.add_argument("version")
    check.set_defaults(func=cmd_check_tag)
    tag = sub.add_parser("tag", help="tag a version that has its release record, or a verified rollback")
    tag.add_argument("version")
    tag.add_argument("--push", action="store_true", help="push the tag to origin")
    tag.set_defaults(func=cmd_tag)
    back = sub.add_parser("rollback", help="prepare the last good code under the next version")
    back.add_argument("good", help="the version to restore, for example 0.1.81.1")
    back.add_argument("--to", help="the new version number (default: the next fork build)")
    back.add_argument("--accept-stored-data", action="store_true",
                      help="go ahead although a newer release changed stored data")
    back.set_defaults(func=cmd_rollback)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ReleaseError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
