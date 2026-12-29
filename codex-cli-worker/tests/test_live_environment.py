"""The environment row of the live process's fingerprint (moved as it was from test_live_exchange.py, for its size)."""

import os
import unittest
from unittest.mock import patch

from test_server import server  # It loads server.py, which puts the worker folder on sys.path.


class EnvironmentRowTests(unittest.TestCase):
    """The environment row of the fingerprint that decides a restart of the live process."""

    def row(self) -> dict:
        """The environment row alone; the other rows read files and options that have no part in it."""
        with (patch.object(server, "build_app_server_args", return_value=[]),
              patch.object(server, "build_page_instructions", return_value=""),
              patch.object(server, "_auth_signature", return_value=(1, 2))):
            return server.live_fingerprint_rows()["environment"]

    def test_web_server_start_does_not_change_the_environment_row(self):
        """Werkzeug adds its listening descriptor after the warm process can start."""
        name = "WERKZEUG_SERVER_FD"
        with patch.dict(os.environ):
            os.environ.pop(name, None)
            before = self.row()
            os.environ[name] = str(12)
            self.assertNotIn(name, server.codex_env())
            self.assertEqual(before, self.row())
            os.environ["OTHER_SETTING"] = "changed"
            self.assertNotEqual(before, self.row())


if __name__ == "__main__":
    unittest.main()
