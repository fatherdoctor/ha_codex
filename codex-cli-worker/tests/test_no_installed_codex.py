"""Tests never start a Codex program that is installed on the computer (conftest.py, web_fixture.py)."""
import os
from pathlib import Path
from unittest.mock import patch

from test_server import server


def test_a_plain_test_sees_no_installed_codex():
    """Also when the fixed path looks like a program that can run."""
    installed = "/usr/local/bin/codex"
    is_file, access = Path.is_file, os.access
    with (patch.object(Path, "is_file", lambda path: str(path) == installed or is_file(path)),
          patch("os.access", lambda path, mode: str(path) == installed or access(path, mode))):
        assert server.codex_binary_path() is None


def test_the_browser_fixture_names_a_missing_program():
    """Read the source only: the fixture starts a web server."""
    source = Path(__file__).with_name("web_fixture.py").read_text(encoding="utf-8")
    assert 'server.CODEX_BINARY = str(root / "no-codex")' in source


def test_the_app_itself_keeps_the_fixed_path():
    """conftest.py hides the value from the tests, so read it in the source."""
    source = Path(server.__file__).read_text(encoding="utf-8")
    assert '\nCODEX_BINARY = "/usr/local/bin/codex"\n' in source
