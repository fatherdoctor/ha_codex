"""Card 9 deleted the old Remote Control engine, so this file's own tests went with it. The four route tests the
worker still serves moved to test_cx_pair_f.py, where they run against the real routes; nothing else here tested
the worker, only the engine.

The file cannot be removed with the tools this card has, so it stays as a tombstone with one check: the engine
module holds no code. That check is red against the old engine (remote_control.py held code) and keeps holding if
a later card takes this file and the emptied engine whole.
"""
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]


class EngineGoneTests(unittest.TestCase):
    def test_the_engine_module_holds_no_code(self):
        """remote_control.py was emptied with the engine; a file that is gone counts as gone too."""
        engine = WORKER / "remote_control.py"
        self.assertFalse(engine.exists() and engine.read_text(encoding="utf-8").strip())
