"""Say when the Codex version pinned in the Dockerfile is more than 14 days behind OpenAI's stable releases.

The pin is `ARG CODEX_VERSION=<version>` in `codex-cli-worker/Dockerfile`. It is behind when a newer stable release
of openai/codex is more than 14 days old. Drafts, pre-releases and tags that are not `rust-v<n>.<n>.<n>` do not count.

Usage (the Codex pin workflow runs it each week):

  check_codex_pin.py --releases <file> [--dockerfile <file>] [--today YYYY-MM-DD]

The releases file is GitHub's release list as JSON (`tag_name`, `published_at`, `prerelease`, `draft`). This script
makes no request itself. Exit 0 when the pin is not behind, 1 when it is behind, 2 when the input cannot be read or
holds no stable release. Only the standard library is used.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "codex-cli-worker" / "Dockerfile"
MAX_AGE_DAYS = 14
PIN = re.compile(r"^ARG CODEX_VERSION=([0-9]+\.[0-9]+\.[0-9]+)[ \t]*$", re.MULTILINE)
STABLE_TAG = re.compile(r"rust-v([0-9]+\.[0-9]+\.[0-9]+)")

Version = tuple[int, ...]


class PinError(Exception):
    """The input cannot be read, so nothing can be said about the pin."""


def parse_version(text: str) -> Version:
    return tuple(int(part) for part in text.split("."))


def show(version: Version) -> str:
    return ".".join(str(part) for part in version)


def read_pin(path: Path) -> Version:
    """The pinned version in the Dockerfile."""
    try:
        match = PIN.search(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PinError(f"cannot read {path}: {error}") from error
    if match is None:
        raise PinError(f"{path} has no line 'ARG CODEX_VERSION=<n>.<n>.<n>'")
    return parse_version(match.group(1))


def read_stable_releases(path: Path) -> dict[Version, date]:
    """Each stable release in the list with its date. Never empty: a list without one raises PinError."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PinError(f"cannot read {path}: {error}") from error
    if not isinstance(entries, list):
        raise PinError(f"{path} is not a list of releases")
    stable = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("tag_name"), str):
            raise PinError(f"{path} holds an entry that is not a release")
        tag = STABLE_TAG.fullmatch(entry["tag_name"])
        if tag is None or entry.get("draft") or entry.get("prerelease"):
            continue
        try:
            published = datetime.fromisoformat(entry["published_at"].replace("Z", "+00:00")).date()
        except (KeyError, AttributeError, ValueError) as error:
            raise PinError(f"release {entry['tag_name']} has no readable published_at") from error
        stable[parse_version(tag.group(1))] = published
    if not stable:
        raise PinError(f"{path} holds no stable release")
    return stable


def check(pin: Version, stable: dict[Version, date], today: date) -> tuple[bool, str]:
    """Return whether the pin is behind, and one line that says so."""
    text = f"the pinned Codex is {show(pin)}, the newest stable release is {show(max(stable))}"
    newer = {version: published for version, published in stable.items() if version > pin}
    if not newer:
        return False, f"ok: {text}"
    oldest = min(newer, key=lambda version: (newer[version], version))
    behind = (today - newer[oldest]).days > MAX_AGE_DAYS
    text += f"; the oldest release newer than the pin is {show(oldest)} from {newer[oldest].isoformat()}"
    return behind, f"{'behind' if behind else 'ok'}: {text}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--releases", type=Path, required=True, help="GitHub's release list of openai/codex, as JSON")
    parser.add_argument("--dockerfile", type=Path, default=DOCKERFILE, help="the Dockerfile that holds the pin")
    parser.add_argument("--today", type=date.fromisoformat, default=None, help="the date to compare with (for tests)")
    args = parser.parse_args(argv)
    today = args.today or datetime.now(timezone.utc).date()
    try:
        behind, line = check(read_pin(args.dockerfile), read_stable_releases(args.releases), today)
    except PinError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(line)
    return 1 if behind else 0


if __name__ == "__main__":
    sys.exit(main())
