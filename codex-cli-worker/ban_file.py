"""Take one address out of Home Assistant's block list (ip_bans.yaml), and change nothing else.

Home Assistant loads no block at all, for any address, from a file that does not parse. So the rule is: any doubt,
no write. The entry is cut out of the text line by line, so the rest stays byte for byte, and the new text must load
as the old list without that one address.

What is left: Home Assistant can append a block in the instant between the last check and the replace. That block is
then missing in the file and is lost at the restart; the copy in the backup folder holds the file from before it.
"""
from __future__ import annotations

import contextlib
import ipaddress
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import yaml

REMOVED, ABSENT, REFUSED = "removed", "absent", "refused"

# The reasons of a refusal.
BAD_ADDRESS = "not one plain IPv4 or IPv6 address"
BAD_FILE = "not a readable regular file of at most 1 MB"
BAD_YAML = "not valid YAML in UTF-8, before or after the edit"
OTHER_FORM = "not in the simple form that Home Assistant writes"
NOT_EXACT = "the edit would not remove exactly this address"
NOT_WRITTEN = "the copy or the new file could not be written"
CHANGING = "the file kept changing"

MAX_BYTES = 1024 * 1024
TRIES = 3
COPIES = 5
COPY_PREFIX = "ban_file-"
OTHER_FORM_TOKENS = (yaml.FlowMappingStartToken, yaml.FlowSequenceStartToken, yaml.AnchorToken, yaml.AliasToken)


class Result(NamedTuple):
    answer: str  # REMOVED, ABSENT or REFUSED
    text: str | None = None  # the new text, with REMOVED
    reason: str | None = None  # one of the reasons above, with REFUSED


def refused(reason):
    return Result(REFUSED, reason=reason)


def plain_address(address):
    """Return the address as Home Assistant writes it, or None when it is not one plain address."""
    if not isinstance(address, str) or "%" in address:  # "%" starts an IPv6 zone, which can hold any text
        return None
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return None


def cut(text, own):
    """Return text without each top-level block of own; comments and blank lines after a block stay."""
    own_line = re.compile(rf"(['\"]?){re.escape(own)}\1 *:(?:\s|$)")
    lines = text.splitlines(keepends=True)
    kept = []
    at = 0
    while at < len(lines):
        line = lines[at]
        at += 1
        if not own_line.match(line):
            kept.append(line)
            continue
        for index in range(at, len(lines)):
            content = lines[index].strip()
            if not content or content.startswith("#"):
                continue
            if not lines[index].startswith(" "):
                break
            at = index + 1
    return "".join(kept)


def remove_own_ban(text, address):
    """Return a Result for text without the entry of address. A bad text is refused; it never raises."""
    own = plain_address(address)
    if own is None:
        return refused(BAD_ADDRESS)
    try:
        if "\t" in text or any(isinstance(token, OTHER_FORM_TOKENS) for token in yaml.scan(text)):
            return refused(OTHER_FORM)
        before = yaml.safe_load(text)
        if before is None:
            return Result(ABSENT)
        if not isinstance(before, dict):
            return refused(OTHER_FORM)
        if own not in before:
            return Result(ABSENT)
        new = cut(text, own)
        if not new.strip(" \r\n"):
            new = ""
        after = yaml.safe_load(new)
        del before[own]
        if ({} if after is None else after) != before:
            return refused(NOT_EXACT)
    except Exception:  # PyYAML also raises ValueError (a bad date) and RecursionError (deep nesting)
        return refused(BAD_YAML)
    return Result(REMOVED, text=new)


def read_file(path):
    """Return the bytes of path and its state from before the read, or None when it is not a file to edit."""
    try:
        # O_NONBLOCK: the open of a pipe must not wait for a writer.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode) or state.st_size > MAX_BYTES:
                return None
            with open(descriptor, "rb", closefd=False) as source:
                data = source.read(MAX_BYTES + 1)
        finally:
            os.close(descriptor)
    except OSError:
        return None
    return (data, state) if len(data) <= MAX_BYTES else None


def stamp(state):
    return state.st_size, state.st_mtime_ns, state.st_ctime_ns


def save(target, data):
    target.write(data)
    target.flush()
    os.fsync(target.fileno())


def replace_file(path, data, state, new, backup_dir, before_replace):
    """Copy data into backup_dir and put new in place of path. Return False when path changed since the read."""
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    copy = backup_dir / f"{COPY_PREFIX}{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.yaml"
    descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    written = [copy]
    try:
        with open(descriptor, "wb") as target:
            os.fchmod(target.fileno(), 0o600)
            save(target, data)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
        written.append(temporary)
        with open(descriptor, "wb") as target:
            os.fchown(target.fileno(), state.st_uid, state.st_gid)
            os.fchmod(target.fileno(), stat.S_IMODE(state.st_mode))
            save(target, new)
        if before_replace is not None:
            before_replace()
        if stamp(os.lstat(path)) != stamp(state):
            return False
        os.replace(temporary, path)
        written.clear()
    finally:
        # Without a replace, neither file has a use, and a copy would push out an older one.
        for name in written:
            with contextlib.suppress(OSError):
                os.unlink(name)
    with contextlib.suppress(OSError):  # The edit is done; an old copy that stays is no failure of it.
        # The new copy is left out of the sort: after a clock that went back, its name is not the newest.
        older = sorted(name for name in backup_dir.glob(f"{COPY_PREFIX}*.yaml") if name != copy)
        for name in older[:-(COPIES - 1)]:
            name.unlink()
    return True


def remove_from_file(path, address, backup_dir, before_replace=None):
    """Remove the entry of address from the file at path, after a copy into backup_dir. Return a Result.

    before_replace is for tests: it is called just before the last check of the file.
    """
    if plain_address(address) is None:
        return refused(BAD_ADDRESS)
    path, backup_dir = Path(path), Path(backup_dir)
    for _ in range(TRIES):
        found = read_file(path)
        if found is None:
            return refused(BAD_FILE)
        data, state = found
        # A byte that is not UTF-8 becomes a character that YAML does not allow, so the text is refused.
        result = remove_own_ban(data.decode("utf-8", "surrogateescape"), address)
        if result.answer != REMOVED:
            return result
        try:
            if replace_file(path, data, state, result.text.encode("utf-8"), backup_dir, before_replace):
                return result
        except OSError:
            return refused(NOT_WRITTEN)
    return refused(CHANGING)
