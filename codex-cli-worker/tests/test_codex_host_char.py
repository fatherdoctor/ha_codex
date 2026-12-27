"""Characterize the warm host's public interface with an in-memory app server."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import codex_host  # noqa: E402


class FingerprintsAndFiles(unittest.TestCase):

    def test_signature_handles_missing_and_changed_files(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            self.assertIsNone(codex_host.file_signature(None))
            self.assertIsNone(codex_host.file_signature(path))
            path.write_text("a", encoding="utf-8")
            first = codex_host.file_signature(path)
            self.assertEqual(first[0], 1)
            path.write_text("longer", encoding="utf-8")
            self.assertEqual(codex_host.file_signature(path)[0], 6)
            self.assertNotEqual(codex_host.file_signature(path), first)


if __name__ == "__main__":
    unittest.main()
