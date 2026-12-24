"""Where the pictures that Codex makes are stored below its working folder.

The layout is <working folder>/files/<YYYY-MM-DD>/<chat id>/<attachment id><suffix>, with the date of the worker's day.
A picture stored there is served by the worker and stays when its chat is deleted.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

FILES_NAME = "files"


def files_root(workdir: Path) -> Path:
    """Return the files folder of a working folder; the path in a picture's record starts from it."""
    return workdir / FILES_NAME


def make_chat_folder(workdir: Path, chat_id: str) -> Path:
    """Make today's folder for one chat's pictures and return it; raise OSError when it cannot be made."""
    folder = files_root(workdir) / f"{datetime.now():%Y-%m-%d}" / chat_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder
