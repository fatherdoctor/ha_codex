"""The rules editor can load the shipped starter text; browser_smoke.cjs checks the button in a real page."""
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server

ROOT = Path(__file__).resolve().parents[1]
OWNER_TEXT = "Synthetic owner rules.\n"


class LoadStarter(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.agents = self.root / "AGENTS.md"
        self.agents.write_text(OWNER_TEXT, encoding="utf-8")
        self.value = secrets.token_hex(16)
        for patcher in (patch.object(server.paths, "agents_path", self.agents),
                        patch.object(server, "api_token", return_value=self.value)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = server.app.test_client()

    def test_the_starter_has_the_access_rule_of_the_editor_and_writes_nothing(self):
        ingress = {"X-Ingress-Path": "/synthetic"}
        cases = (
            # who asks, headers, address, status
            ("the page", ingress, server.INGRESS_PROXY_IP, 200),
            ("the integration", {"Authorization": f"Bearer {self.value}"}, "192.0.2.1", 200),
            ("nobody known", {}, "192.0.2.1", 401),
            ("a false page", ingress, "192.0.2.1", 403),
        )
        starter = (ROOT / "starter_agents.md").read_text(encoding="utf-8")
        for who, headers, address, status in cases:
            for path, content in (("/agents", OWNER_TEXT), ("/agents/starter", starter)):
                with self.subTest(who=who, path=path):
                    response = self.client.get(path, headers=headers, environ_base={"REMOTE_ADDR": address})
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.get_json().get("content"), content if status == 200 else None)
        self.assertEqual(self.agents.read_text(encoding="utf-8"), OWNER_TEXT)

    def test_a_starter_that_cannot_be_read_is_an_error(self):
        with patch.object(server.paths, "starter_agents_path", self.root / "missing.md"):
            response = self.client.get("/agents/starter", headers={"Authorization": f"Bearer {self.value}"})
        self.assertEqual(response.status_code, 500)
        self.assertTrue(response.get_json()["error"])

    def test_the_editor_has_the_button(self):
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        editor = page.split('<dialog id="workspace-dialog"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn(">Load starter</button>", editor)


if __name__ == "__main__":
    unittest.main()
