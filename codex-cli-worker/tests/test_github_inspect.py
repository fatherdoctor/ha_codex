"""Tests for GitHub installation and repository access inspection."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

import github_inspect  # noqa: E402


class GitHubInspectBoolIdTests(unittest.TestCase):
    """inspect_access ignores non-integer boolean installation ids."""

    def test_installation_id_rejects_bool(self) -> None:
        class FakeResponse:
            def __init__(self, status_code, body):
                self.status_code = status_code
                self._body = body
                self.headers = {}

            def json(self):
                return self._body

        class FakeHttp:
            def get(self, url, _token, params=None):
                if url.endswith("/user"):
                    return FakeResponse(200, {"login": "octocat", "id": 1})
                if url.endswith("/user/installations"):
                    return FakeResponse(200, {
                        "installations": [
                            {"id": True, "account": {"login": "octocat"}, "permissions": {"contents": "write", "metadata": "read"}},
                            {"id": 42, "account": {"login": "octocat"}, "permissions": {"contents": "write", "metadata": "read"}},
                        ]
                    })
                if url.endswith("/user/installations/42/repositories"):
                    return FakeResponse(200, {"repositories": []})
                raise AssertionError(f"unexpected url: {url}")

        live = github_inspect.inspect_access(FakeHttp(), "synthetic-token", "app")
        self.assertEqual([inst["id"] for inst in live["installations"]], [42])


if __name__ == "__main__":
    unittest.main()
