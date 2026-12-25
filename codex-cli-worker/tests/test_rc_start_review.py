"""Card 9 deleted the old Remote Control engine, and the start-review checks this file held went with it.

The file cannot be removed with the tools this card has, so it stays as a tombstone: one check that the engine it
exercised holds no code. That holds now, and keeps holding if a later card takes this file and the emptied engine
whole.
"""
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]


class EngineGoneTests(unittest.TestCase):
    def test_the_engine_module_holds_no_code(self):
        """remote_control.py was emptied with the engine; a file that is gone counts as gone too."""
        engine = WORKER / "remote_control.py"
        self.assertFalse(engine.exists() and engine.read_text(encoding="utf-8").strip())
