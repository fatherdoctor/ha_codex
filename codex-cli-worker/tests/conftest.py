"""Shared pytest setup for the worker tests."""
import sys
from pathlib import Path
from types import ModuleType

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app_folders import changes, snapshot  # noqa: E402


INSTALLED_CODEX = "/usr/local/bin/codex"


@pytest.fixture(autouse=True)
def no_installed_codex(request, monkeypatch, tmp_path):
    """Hide a Codex program that this computer has: a test never starts it. HA_TEST_CODEX names one for a test that needs it.

    A test module holds its own copy of the worker, often not in sys.modules, so look at the module's own names.
    """
    for value in {id(item): item for item in vars(request.module).values()}.values():
        if isinstance(value, ModuleType) and getattr(value, "CODEX_BINARY", None) == INSTALLED_CODEX:
            monkeypatch.setattr(value, "CODEX_BINARY", str(tmp_path / "no-codex"))


@pytest.fixture(autouse=True)
def no_writes_under_the_real_app_folders(request):
    """Fail a test that creates, changes or deletes anything under /data, /homeassistant or /addon_config.

    A test that needs those folders uses app_folders.isolated_app_folders() with a temporary folder.
    """
    before = snapshot()
    yield
    changed = changes(before, snapshot())
    if changed:
        pytest.fail(f"{request.node.nodeid} wrote under the real {', '.join(changed)}; "
                    "use app_folders.isolated_app_folders()", pytrace=False)
