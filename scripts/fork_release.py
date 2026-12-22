"""Tag a release only after its trial, and roll back by releasing the last good code under a new version.

Commands (run from a clone of fatherdoctor/ha_codex):

  fork_release.py check-tag <version>
      Show whether <version> may be tagged, and which commit the tag would point at. Changes nothing.

  fork_release.py tag <version> [--push]
      Create the annotated tag v<version>. A stable release needs a trial record,
      release/canary-passes/v<version>.json on HEAD: the beta app ran for at least two days and every check
      passed. The record names the exact commit to release; the tag goes on that commit. A record of the old lab
      test (release/lab-passes/) counts only for a version that is already tagged, as the target of a rollback.
      A rollback release (see below) needs no new trial: its record names the version it restores, this script
      proves the code is that version's code, and the tag goes on the commit that added the record.
      --push sends the tag to origin, which starts the release workflow when it is enabled.
      A beta version (0.2.0-beta.1) is tagged from a checkout of the beta branch. Its trial record needs green
      CI only ("checks": {"ci": "pass"}), and it must be newer than every tag, stable or beta. A stable version
      must be newer than every stable tag.

  fork_release.py rollback <good-version> [--to <new-version>] [--accept-stored-data]
      Prepare a roll-forward rollback in the working tree: the app (codex-cli-worker/) and the integration
      (custom_components/) as they were at tag v<good-version>, under the next version number, with a changelog
      entry and a rollback record. Home Assistant offers it as an ordinary update, so nobody at the house has to
      do anything. Review, commit, open a pull request and merge it; then run `tag` on main.

Docs: docs/updates-and-rollback.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER_CONFIG = "codex-cli-worker/config.yaml"
MANIFEST = "custom_components/codex_cli/manifest.json"
CHANGELOG = "codex-cli-worker/CHANGELOG.md"
CODE_PATHS = ("codex-cli-worker", "custom_components")
# Trial records of new releases.
CANARY_DIR = "release/canary-passes"
# Records of the old lab test (valid for versions already tagged), and the records of rollbacks.
RECORD_DIR = "release/lab-passes"
RECORD_KINDS = {CANARY_DIR: ("canary",), RECORD_DIR: ("lab-pass", "rollback")}
TRIAL_DAYS = 2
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
    """[(version, lines)] in file order, newest first by convention."""
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        heading = re.match(r"^## (\S+)", line)
        if heading:
            sections.append((heading.group(1), []))
        elif sections:
            sections[-1][1].append(line)
    return sections


def check_release_files(version: str, rev: str, root: Path = ROOT) -> None:
    """The app, the integration and the changelog all say <version> at <rev>."""
    config, manifest = versions_at(rev, root)
    if config != version or manifest != version:
        raise ReleaseError(
            f"at {rev[:12]} the app says {config} and the integration says {manifest}, not {version}"
        )
    text = show(rev, CHANGELOG, root)
    for heading, lines in changelog_sections(text):
        if heading == version:
            if re.search(rf"^## {re.escape(version)} \(unreleased\)\s*$", text, re.MULTILINE):
                raise ReleaseError(
                    f"{CHANGELOG} still marks {version} as (unreleased) at {rev[:12]}; "
                    "remove the mark, merge, and name that commit in the trial record"
                )
            if not "\n".join(lines).strip():
                raise ReleaseError(f"{CHANGELOG} has a heading for {version} but no notes")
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
    """The one record of <version>: a trial record, or else a lab or rollback record."""
    found = []
    for folder in (CANARY_DIR, RECORD_DIR):
        path = f"{folder}/v{version}.json"
        try:
            found.append((folder, path, show(rev, path, root)))
        except ReleaseError:
            continue
    if not found:
        raise ReleaseError(
            f"no trial record {CANARY_DIR}/v{version}.json on {rev}: a stable release needs its two-day trial first, "
            "a beta needs green CI"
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
    # Old lab records may leave the kind out; a trial record always names it.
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


def record_date(record: Record, field: str) -> date:
    value = record.raw.get(field)
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ReleaseError(
            f"the trial record {record.path} needs {field} as a date like 2026-12-01, got {value!r}"
        ) from None


def check_trial(record: Record) -> None:
    """The trial record shows what its version needs: green CI for a beta, the two-day trial for a stable version."""
    checks = record.raw.get("checks")
    if not isinstance(checks, dict) or not checks:
        raise ReleaseError(f"the trial record {record.path} lists no checks")
    failed = [name for name, result in checks.items() if result != "pass"]
    if failed:
        raise ReleaseError(f"the trial record {record.path} has checks that are not 'pass': {', '.join(failed)}")
    if is_beta(record.version):
        if "ci" not in checks:
            raise ReleaseError(f"the trial record {record.path} of a beta needs the check \"ci\"")
        return
    beta = record.raw.get("beta_version")
    if not isinstance(beta, str) or not is_beta(beta):
        raise ReleaseError(f"the trial record {record.path} needs the beta_version that was tried, got {beta!r}")
    days = (record_date(record, "ended_on") - record_date(record, "started_on")).days
    if days < TRIAL_DAYS:
        raise ReleaseError(
            f"the trial record {record.path} covers {days} day(s) from started_on to ended_on; "
            f"a stable release needs at least {TRIAL_DAYS}"
        )


def read_restorable_record(good: str, root: Path = ROOT, rev: str = "HEAD") -> Record:
    """The record of a version that a rollback may restore: a trial, or a pass of the old lab test."""
    check_version_text(good)
    record = read_record(good, root, rev)
    if record.kind == "rollback" or record.result != "pass":
        raise ReleaseError(f"{good} has no passed trial record of its own; roll back only to a build that passed")
    if record.kind == "canary":
        check_trial(record)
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


def plan_tag(version: str, root: Path = ROOT, base: str = "HEAD") -> tuple[str, str]:
    """Return (commit to tag, why it may be tagged), or raise ReleaseError."""
    check_version_text(version, allow_beta=True)
    tag = f"v{version}"
    if tag_exists(tag, root):
        raise ReleaseError(f"{tag} already exists; a release is never re-tagged (release the next version)")
    record = read_record(version, root, base)
    if record.kind == "lab-pass":
        # The tag does not exist (checked above), so this is a new release, not the target of a rollback.
        raise ReleaseError(
            f"{version} has only a lab record; a new release needs a trial record, {CANARY_DIR}/v{version}.json"
        )
    if record.result != "pass":
        raise ReleaseError(f"the trial record for {version} says result {record.result!r}, not 'pass'")
    if record.kind == "canary":
        check_trial(record)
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
        return commit, f"trial record {record.path}"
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


def stored_data_changes(changelog: str, good: str) -> list[str]:
    """Versions newer than <good> whose notes say the stored data changed."""
    found = []
    for heading, lines in changelog_sections(changelog):
        if heading == good:
            break
        if any(STORED_DATA_MARK in line for line in lines):
            found.append(heading)
    return found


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
    changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    risky = stored_data_changes(changelog, good)
    if risky and not accept_stored_data:
        raise ReleaseError(
            f"releases {', '.join(risky)} changed stored data that {good} may not read; "
            "check that by hand, then pass --accept-stored-data"
        )

    git("restore", f"--source={good_tag}", "--staged", "--worktree", "--", *CODE_PATHS, root=root)
    (root / CHANGELOG).write_text(changelog, encoding="utf-8")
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
    first = changelog.find("\n## ")
    head, rest = (changelog[: first + 1], changelog[first + 1 :]) if first >= 0 else (changelog + "\n", "")
    (root / CHANGELOG).write_text(head + entry + rest, encoding="utf-8")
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
    tag = sub.add_parser("tag", help="tag a version that has its trial record, or a verified rollback")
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
