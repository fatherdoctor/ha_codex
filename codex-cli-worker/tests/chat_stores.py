"""A chat store for tests of the worker's tools, which take the store and not the whole worker."""
from __future__ import annotations

import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import task_store


def chat_store(tasks: dict[str, dict[str, Any]] | None = None, root: Path | None = None) -> task_store.TaskStore:
    """Return a TaskStore that holds the given chats.

    The store writes under root when a test updates a chat; a test that only reads chats needs no root, and an
    update without one fails rather than write somewhere unexpected.
    """
    def folder() -> Path:
        if root is None:
            raise AssertionError("this test's chat store has no folder to write to")
        return root

    store = task_store.TaskStore(
        root=lambda: folder() / "tasks", index_file=lambda: folder() / "index.json", now=lambda: "fixture",
        waits_on_owner=lambda task: False, wait_ended=lambda task_id: None,
    )
    store.tasks.update(tasks or {})
    return store


def fresh_data(server: Any, export_root: Path) -> Any:
    """Return a new data tool wired as the worker's own, with its exports under export_root."""
    from ha_data import HomeAssistantData

    own = server.ha_data
    return HomeAssistantData(server.store, export_root, ha_token=own.ha_token, api_token=own.api_token,
                             read_options=own.read_options, redact=own.redact, diagnostics=own.diagnostics)


@contextmanager
def own_runners(server: Any, running: Iterable[str] = ()) -> Iterator[None]:
    """Give a test its own running chats, in the one set that the worker and its chat store share.

    Replacing server.state.active_task_runners with a new set would leave the store reading the old one.
    """
    runners = server.store.active_runners
    saved = set(runners)
    runners.clear()
    runners.update(running)
    try:
        yield
    finally:
        runners.clear()
        runners.update(saved)
