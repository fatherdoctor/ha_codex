"""Codex's memory folder: /homeassistant/.codex/memory, and the one-time move of the notes from its two old places.

The memory is in Home Assistant's configuration folder because the backup holds that folder; /media is not in it.
Codex's sandbox keeps a folder named .codex read-only inside a writable folder, so the memory folder must be a
writable root of its own (root()). Codex's settings beside it in .codex stay read-only.

Versions before 0.6 kept the notes in memory/ under the configuration folder or under Codex's working folder. move_old()
copies them, checks each copy, renames the old folder and leaves a link in its place, so old instructions still work.
It deletes nothing. A stop at any point is completed by the next start.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import NamedTuple

OLD_NAME = "memory"
INDEX_NAME = "MEMORY.md"
MOVED_NAME = "memory.moved-0.6"


class Move(NamedTuple):
    """One old folder that was moved: where it is kept now, and the notes that have two versions."""

    old: Path
    kept: Path
    doubles: tuple[str, ...]


def home(config_root: Path) -> Path:
    """Return the memory folder's path."""
    return config_root / ".codex" / OLD_NAME


def is_real_folder(path: Path) -> bool:
    """Return True for a folder that is not a link."""
    return path.is_dir() and not path.is_symlink()


def root(config_root: Path) -> list[str]:
    """Return the memory folder as an extra writable root, or [] when it is not a real folder now.

    Codex cannot start any command when a writable root is missing, so this looks at each turn.
    """
    folder = home(config_root)
    return [str(folder)] if is_real_folder(folder.parent) and is_real_folder(folder) else []


def prepare(config_root: Path) -> bool:
    """Make the memory folder when it is missing; return False, with a log line, when a link or a file is in its place."""
    folder = home(config_root)
    for path, mode in ((folder.parent, 0o755), (folder, 0o700)):
        if not os.path.lexists(path):
            path.mkdir()
            path.chmod(mode)
        elif not is_real_folder(path):
            print(f"Codex's memory folder is not used: {path} is a link or not a folder.", flush=True)
            return False
    return True


def move_old(config_root: Path, workdir: Path | None) -> list[Move]:
    """Move the notes from the old places to the memory folder and link the old names to it; return what was moved.

    workdir is Codex's working folder, or None when it is not used. A failure leaves that old folder as it was.
    """
    target = home(config_root)
    places = [(config_root / OLD_NAME, "config", Path(".codex") / OLD_NAME)]
    if workdir is not None:
        places.append((workdir / OLD_NAME, "media", target))
    moves = []
    for old, label, link in places:
        try:
            # In the configuration folder, memory/ without an index is the owner's own folder.
            if is_real_folder(old) and (label == "media" or (old / INDEX_NAME).is_file()):
                doubles = copy_notes(old, target, label)
                kept = free_name(old.with_name(MOVED_NAME))
                old.rename(kept)
                moves.append(Move(old, kept, doubles))
                print(f"Codex's memory moved from {old} to {target}; the old folder is kept as {kept}.", flush=True)
            if not os.path.lexists(old) and (label == "media" or os.path.lexists(old.with_name(MOVED_NAME))):
                old.symlink_to(link, target_is_directory=True)
        except OSError as error:
            print(f"Codex's memory in {old} was not moved completely; the next start tries again: {error}", flush=True)
    return moves


def copy_notes(old: Path, target: Path, label: str) -> tuple[str, ...]:
    """Copy each regular file of old into target, then compare every copy; return the names that have two versions."""
    copies, doubles = [], []
    for folder, subfolders, names in os.walk(old, onerror=raise_error):
        for name in sorted([*subfolders, *names]):
            source = Path(folder) / name
            kind = source.lstat().st_mode
            if stat.S_ISDIR(kind):
                continue
            if not stat.S_ISREG(kind):
                print(f"Codex's memory: {source} is a link or a special file and is not copied.", flush=True)
                continue
            relative = source.relative_to(old)
            make_folders(target, relative.parent)
            wanted = target / relative
            copy = place_for(wanted, source, label)
            if not os.path.lexists(copy):
                write_copy(source, copy)
            copies.append((source, copy))
            if copy != wanted:
                doubles.append(copy.relative_to(target).as_posix())
    for source, copy in copies:
        if not same_bytes(source, copy):
            raise OSError(f"the copy {copy} is not equal to {source}")
    return tuple(doubles)


def raise_error(error: OSError) -> None:
    """Stop the walk at a folder that cannot be read, so that its notes are never left behind unseen."""
    raise error


def make_folders(target: Path, relative: Path) -> None:
    """Make the subfolders of a note below target, and refuse a link in the way."""
    folder = target
    for part in relative.parts:
        folder = folder / part
        folder.mkdir(exist_ok=True)
        if folder.is_symlink():
            raise OSError(f"{folder} is a link")


def place_for(wanted: Path, source: Path, label: str) -> Path:
    """Return the path for a copy: the note's own name, or a name with the old place in it when that name has other text."""
    number = 1
    place = wanted
    while os.path.lexists(place) and not same_bytes(source, place):
        ending = f".from-{label}" + (f"-{number}" if number > 1 else "")
        place = wanted.with_name(wanted.stem + ending + wanted.suffix)
        number += 1
    return place


def free_name(path: Path) -> Path:
    """Return path, or path with the first free number when that name is taken."""
    number, free = 2, path
    while os.path.lexists(free):
        free = path.with_name(f"{path.name}-{number}")
        number += 1
    return free


def same_bytes(source: Path, copy: Path) -> bool:
    """Return whether copy is a regular file with the content of source."""
    return stat.S_ISREG(copy.lstat().st_mode) and source.read_bytes() == copy.read_bytes()


def write_copy(source: Path, copy: Path) -> None:
    """Write a copy under a temporary name and rename it, so that a stop never leaves half a note under its name."""
    temporary = copy.with_name(f".{copy.name}.moving")
    temporary.unlink(missing_ok=True)
    try:
        shutil.copy2(source, temporary, follow_symlinks=False)
        temporary.rename(copy)
    finally:
        temporary.unlink(missing_ok=True)


def notice(moves: list[Move], config_root: Path) -> str:
    """Return the text for the owner after a move."""
    lines = [f"Codex now keeps its memory in {home(config_root)}, which is part of Home Assistant's backup.", ""]
    lines += [f"- {move.old}: its notes were copied. The old folder is kept as {move.kept}; you can delete it." for move in moves]
    doubles = sorted({name for move in moves for name in move.doubles})
    if doubles:
        lines += ["", "These notes had two versions, and both are kept. Ask Codex to join them:",
                  *(f"- {name}" for name in doubles)]
    return "\n".join(lines)
