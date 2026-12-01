"""One changelog file per change under changelog.d/, joined into CHANGELOG.md by the release pull request.

Open pull requests that all edit the same `(unreleased)` lines of the changelog conflict with each other at each
merge. Each change therefore adds its own small Markdown file under `changelog.d/`, and the release pull request
joins them. Rules: changelog.d/README.md and CONTRIBUTING.md, "Releases".

Usage:

  changelog_d.py check --base <rev> --head <rev> --title <pull request title> [--labels <names>]
  changelog_d.py join <version> [--dry-run]

`check` (the Changelog file workflow runs it on each pull request) fails a pull request that changes the app, the
integration or a release script under `scripts/` and adds no file under changelog.d/. The release pull request and a
pull request labeled `no changelog` pass.

Cutoff for direct edits: an edit to CHANGELOG.md takes the place of a file under changelog.d/ only when the pull
request's branch starts before changelog.d/ existed, that is, when its merge base with the base branch has no
`changelog.d/README.md`. Such a pull request was opened under the old rule. A branch that starts later needs a file. `join` puts every file's text, in file-name order, at the end of the `## <version> (unreleased)`
entry of the changelog (it makes the heading when there is none) and deletes the files.

Exit 0 when the rule is kept or the join is done, 1 when the rule is broken, 2 when git or a file cannot be read.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from check_version_bump import release_version
from fork_release import CHANGELOG, CODE_PATHS, ROOT, ReleaseError, git

FOLDER = "changelog.d"
README = "README.md"
SKIP_LABEL = "no changelog"
TESTS = "codex-cli-worker/tests/"
TITLE = "# Changelog"
# The paths whose change needs a note: what an owner runs, and the scripts that make and undo a release.
CHECKED_PATHS = (*CODE_PATHS, "scripts")


class ChangelogRuleError(Exception):
    """The pull request changes code and adds no changelog file, or a changelog file is empty."""


@dataclass(frozen=True)
class Change:
    """One file the pull request changed: its git status letter (A, M, D, R...) and its path at the head."""

    status: str
    path: str


def merge_base(base: str, head: str, root: Path) -> str:
    found = git("merge-base", base, head, root=root).strip()
    if not found:
        raise ReleaseError(f"no merge base between {base} and {head}; fetch more history")
    return found


def changes(start: str, head: str, root: Path) -> list[Change]:
    out = git("diff", "--name-status", "--no-renames", start, head, root=root)
    return [Change(line.split("\t")[0], line.split("\t")[-1]) for line in out.splitlines() if line.strip()]


def is_fragment(path: str) -> bool:
    folder, _, name = path.rpartition("/")
    return folder == FOLDER and name.endswith(".md") and name != README


def is_code(path: str) -> bool:
    """A file that needs a note: under the app, the integration or the release scripts, not a test, not Markdown."""
    in_code = path.startswith(tuple(p + "/" for p in CHECKED_PATHS))
    return in_code and not path.startswith(TESTS) and not path.endswith(".md")


def before_notes(start: str, root: Path) -> bool:
    """True when the branch starts before changelog.d/ existed: the docstring's cutoff for direct edits."""
    return not git("ls-tree", "--name-only", start, "--", f"{FOLDER}/{README}", root=root).strip()


def check(base: str, head: str, title: str, labels: list[str], root: Path = ROOT) -> str:
    """Return a one-line reason the pull request keeps the rule; raise ChangelogRuleError when it breaks it."""
    if release_version(title) is not None:
        return "ok: the release pull request joins the changelog files"
    start = merge_base(base, head, root)
    changed = changes(start, head, root)
    added = [c.path for c in changed if c.status == "A" and is_fragment(c.path)]
    for path in added:
        if not git("show", f"{head}:{path}", root=root).strip():
            raise ChangelogRuleError(f"{path} is empty; write the note for owners in it, or remove it")
    if added:
        return f"ok: adds {', '.join(added)}"
    code = [c.path for c in changed if is_code(c.path)]
    if not code:
        return "ok: no app, integration or release script code changed"
    if SKIP_LABEL in (label.strip().lower() for label in labels):
        return f"ok: labeled '{SKIP_LABEL}'"
    edits_changelog = any(c.path == CHANGELOG for c in changed)
    if edits_changelog and before_notes(start, root):
        return (f"ok: edits {CHANGELOG} directly on a branch that starts before {FOLDER}/ existed; next time add "
                f"one file under {FOLDER}/ instead, so open pull requests do not conflict")
    direct = f" An edit to {CHANGELOG} does not count; move the note into that file." if edits_changelog else ""
    raise ChangelogRuleError(
        f"this pull request changes {code[0]} and adds no file under {FOLDER}/. Add one Markdown file there with "
        f"the note for owners (see {FOLDER}/{README}), or label the pull request '{SKIP_LABEL}' when owners see "
        f"no change.{direct}"
    )


def fragments(root: Path) -> list[Path]:
    folder = root / FOLDER
    return sorted(p for p in folder.glob("*.md") if p.name != README) if folder.is_dir() else []


def joined(changelog: str, version: str, notes: list[str]) -> str:
    """The changelog with the notes at the end of the `## <version> (unreleased)` entry, made when missing."""
    heading = f"## {version} (unreleased)"
    lines = changelog.splitlines()
    if heading not in lines:
        if not lines or lines[0] != TITLE:
            raise ReleaseError(f"{CHANGELOG} does not start with '{TITLE}'")
        lines[1:1] = ["", heading]
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = "\n".join(lines[start:end]).strip()
    entry = "\n\n".join(([body] if body else []) + notes)
    tail = ["", *lines[end:]] if end < len(lines) else []
    return "\n".join([*lines[:start], "", *entry.splitlines(), *tail]) + "\n"


def join(version: str, root: Path = ROOT, dry_run: bool = False) -> str:
    files = fragments(root)
    if not files:
        return f"nothing to join: {FOLDER}/ has no notes"
    notes = [p.read_text(encoding="utf-8").strip() for p in files]
    empty = [p.name for p, note in zip(files, notes) if not note]
    if empty:
        raise ChangelogRuleError(f"empty changelog files: {', '.join(empty)}")
    path = root / CHANGELOG
    text = joined(path.read_text(encoding="utf-8"), version, notes)
    if dry_run:
        return text
    path.write_text(text, encoding="utf-8")
    for p in files:
        p.unlink()
    return f"joined {len(files)} files into {CHANGELOG} under {version} (unreleased)"


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check_cmd = sub.add_parser("check", help="fail a pull request that changes code and adds no changelog file")
    check_cmd.add_argument("--base", required=True, help="the base revision (the pull request's base commit)")
    check_cmd.add_argument("--head", required=True, help="the head revision (the pull request's head commit)")
    check_cmd.add_argument("--title", required=True, help="the pull request title")
    check_cmd.add_argument("--labels", default="", help="the pull request's labels, one per line or comma separated")
    join_cmd = sub.add_parser("join", help="move every changelog file into the changelog (the release pull request)")
    join_cmd.add_argument("version", help="the version being released, for example 0.6.0")
    join_cmd.add_argument("--dry-run", action="store_true", help="print the new changelog and change nothing")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            print(check(args.base, args.head, args.title, re.split(r"[,\n]", args.labels), root))
        else:
            print(join(args.version, root, args.dry_run), end="" if args.dry_run else "\n")
    except ChangelogRuleError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except (ReleaseError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
