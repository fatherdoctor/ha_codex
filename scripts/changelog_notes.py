"""Check the change notes in changelog.d/ and join them into the changelog entry of a release.

Each change that an owner sees adds one small file, changelog.d/<issue number>.md, so two open pull requests never
edit the same lines of codex-cli-worker/CHANGELOG.md. The rule for the text is in changelog.d/README.md.

Commands:

  changelog_notes.py check
      Print one line for each problem in the notes. Changes nothing.

  changelog_notes.py join <version>
      Put the bold first sentence of each note as one list line at the end of the entry "## <version> (unreleased)",
      in the order of the issue numbers, then delete the note files; their full text stays in the Git history. Every
      older entry leaves the changelog, also when there is no note: Home Assistant shows the file whole, so it holds
      one version and a link to the earlier ones. The entry must be the first one in the file. The
      changelog is replaced in one step before any note is deleted, and a sentence that is in the entry already is not
      written again, so a run that was stopped can simply be repeated.

  changelog_notes.py released <version>
      The last check of a release: print one line when a note file is still there and the changelog has the heading
      "## <version>" without "(unreleased)". Changes nothing.

Exit 0 when all is well (also when there is nothing to join), 1 when a note has a problem, "join" does not find that
heading first in the changelog or "released" finds a note left behind (nothing is changed), 2 for a usage error or a file that cannot be
read or written. Only the standard library is used.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import sys
from itertools import takewhile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = "codex-cli-worker/CHANGELOG.md"
# The last line of the changelog. fork_release.py and build_hacs_release.py hold the same line.
EARLIER_LINE = "[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)"
NOTES_DIR = "changelog.d"
RULE_FILE = "README.md"
NOTE_NAME = re.compile(r"(?P<issue>[1-9][0-9]*)(?:-(?P<word>[A-Za-z0-9]+))?\.md")
MAX_CHARACTERS = 1200
LIST_MARK = re.compile(r"(?:[-*+]|[0-9]+\.)(?:\s|$)")
# The end mark stands inside the bold text, so a bold name at the start of a plain sentence does not count.
BOLD_SENTENCE = re.compile(r"\*\*(?!\s)(?:(?!\*\*).)+[.!?]\*\*(?!\S)")


class NotesError(Exception):
    """The notes cannot be joined; each argument is one line that says why."""


def note_paths(root: Path) -> list[Path]:
    """Everything in the notes folder except its README, in the order of the issue numbers."""

    def order(path: Path) -> tuple[int, str, str]:
        match = NOTE_NAME.fullmatch(path.name)
        return (int(match["issue"]), match["word"] or "", path.name) if match else (0, "", path.name)

    return sorted((path for path in (root / NOTES_DIR).iterdir() if path.name != RULE_FILE), key=order)


def note_lines(data: bytes) -> list[str]:
    """The lines of a note without the space around it; raises UnicodeDecodeError when it is not UTF-8."""
    return [line.rstrip() for line in data.decode("utf-8-sig").strip().splitlines()]


def bold_sentence(lines: list[str]) -> str | None:
    """The bold sentence that the note starts with, on one line, or None; it may be wrapped in the note."""
    paragraph = " ".join(line.strip() for line in takewhile(bool, lines))
    match = BOLD_SENTENCE.match(paragraph)
    return match[0] if match else None


def note_problems(path: Path) -> list[str]:
    """What is wrong with one note, one text for each problem."""
    problems = []
    if NOTE_NAME.fullmatch(path.name) is None:
        problems.append("the name must be <issue number>.md or <issue number>-<word>.md")
    if not stat.S_ISREG(path.lstat().st_mode):
        return [*problems, "not a regular file"]
    try:
        lines = note_lines(path.read_bytes())
    except UnicodeDecodeError:
        return [*problems, "not UTF-8 text"]
    if not lines:
        problems.append("empty")
    elif LIST_MARK.match(lines[0]):
        problems.append("the first line starts with a list mark; join adds its own")
    elif bold_sentence(lines) is None:
        problems.append("the note must start with a bold sentence, such as **The page shows the date.**")
    if any(line.startswith("#") for line in lines):
        problems.append("a line starts with #; a note has no heading")
    length = len("\n".join(lines))
    if length > MAX_CHARACTERS:
        problems.append(f"{length} characters; the limit is {MAX_CHARACTERS}")
    return problems


def check(paths: list[Path]) -> list[str]:
    """One line for each problem in the notes."""
    return [f"{NOTES_DIR}: {path.name!a}: {problem}" for path in paths for problem in note_problems(path)]


def has_item(entry: list[str], item: str) -> bool:
    """True when the entry holds exactly this item, not only a longer item that begins with the same line."""
    for index, line in enumerate(entry):
        if line == item:
            following = next((later for later in entry[index + 1 :] if later), "")
            if not following.startswith(" "):
                return True
    return False


def only_entry(changelog: str, version: str, items: list[str]) -> str:
    """The changelog with the unreleased entry alone, the missing items at its end, and the link to earlier versions."""
    lines = changelog.splitlines(keepends=True)
    heading = f"## {version} (unreleased)"
    headings = [index for index, line in enumerate(lines) if line.startswith("## ")]
    start = next((index for index in headings if lines[index].rstrip() == heading), None)
    if start is None:
        raise NotesError(f'{CHANGELOG} has no heading "{heading}"')
    if start != headings[0]:
        # The entries above would be lost, and they can be newer.
        raise NotesError(f'{CHANGELOG}: "{heading}" must be the first entry; the others leave the file')
    end = next((index for index in headings if index > start), len(lines))
    kept = [line for line in lines[:end] if line.strip() != EARLIER_LINE]
    while not kept[-1].strip():
        kept.pop()

    entry = [line.rstrip() for line in kept[start + 1 :]]
    added: list[str] = []
    for item in items:
        if not has_item(entry, item):
            entry += ["", item]
            added += ["", item]

    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    before = "".join(kept)
    if not before.endswith("\n"):
        before += newline
    return before + "".join(line + newline for line in [*added, "", EARLIER_LINE])


def replace_file(path: Path, data: bytes) -> None:
    """Write a temporary file beside path and rename it, so a stop leaves the old file or the new one, whole."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        shutil.copymode(path, temporary)
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def join(root: Path, version: str) -> int:
    """Put the bold sentence of each note into the entry of version, drop the older entries, delete the notes.

    Returns how many notes there were.
    """
    paths = note_paths(root)
    problems = check(paths)
    if problems:
        raise NotesError(*problems)
    changelog = root / CHANGELOG
    old = changelog.read_bytes()
    items = [f"- {bold_sentence(note_lines(path.read_bytes()))}" for path in paths]
    new = only_entry(old.decode("utf-8"), version, items).encode("utf-8")
    if new != old:
        replace_file(changelog, new)
    for path in paths:
        path.unlink()
    return len(paths)


def released(root: Path, version: str) -> None:
    """Raise when the entry of version is released and a note file is still there."""
    paths = note_paths(root)
    if not paths:
        return
    # The same released heading as build_hacs_release.py takes: the version alone, or with " - <date>".
    heading = re.compile(rf"## {re.escape(version)}(?:\s+-\s+.*)?")
    lines = (root / CHANGELOG).read_text(encoding="utf-8").splitlines()
    if any(heading.fullmatch(line.rstrip()) and "(unreleased)" not in line for line in lines):
        names = ", ".join(f"{path.name!a}" for path in paths)
        raise NotesError(f"{NOTES_DIR}: {version} is released, but these notes are still there: {names}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="the repository folder (default: this one)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check the notes, change nothing")
    commands.add_parser("join", help="move the notes into the changelog").add_argument("version")
    commands.add_parser("released", help="fail when a released entry left notes behind").add_argument("version")
    args = parser.parse_args(argv)
    try:
        if args.command == "join":
            count = join(args.root, args.version)
            print(f"joined {count} note(s) into {args.version}" if count else "nothing to join")
            return 0
        if args.command == "released":
            released(args.root, args.version)
            return 0
        paths = note_paths(args.root)
        problems = check(paths)
        if problems:
            raise NotesError(*problems)
        print(f"changelog_notes: ok ({len(paths)} note(s))")
        return 0
    except NotesError as error:
        for line in error.args:
            print(line)
        return 1
    except (OSError, UnicodeDecodeError) as error:
        print(f"changelog_notes: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
