"""Characterize the warm host's public interface with an in-memory app server."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import codex_host  # noqa: E402
from test_codex_host import HostTest, wait_until  # noqa: E402


class FingerprintsAndFiles(unittest.TestCase):
    def test_fingerprints_are_stable_per_row_and_diff_names_are_sorted(self):
        before = codex_host.fingerprint({"b": {"z": 1, "a": 2}, "a": [1, 2]})
        reordered = codex_host.fingerprint({"a": [1, 2], "b": {"a": 2, "z": 1}})
        self.assertEqual(before, reordered)
        self.assertEqual(codex_host.changed_rows(before, codex_host.fingerprint({"b": {}, "c": 3})),
                         ["a", "b", "c"])
        self.assertTrue(all(len(value) == 64 for value in before.values()))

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


class HostInterface(HostTest):
    def test_stderr_marks_redaction_and_generation_guard(self):
        self.start()
        mark = self.host.stderr_mark()
        self.codex.stderr.put("a token-value-1 line\n")
        self.assertTrue(wait_until(lambda: self.host.stderr_mark() > mark))
        self.assertEqual(self.host.stderr_since(mark), ["a [hidden] line"])
        self.assertEqual(self.host.stderr_since(self.host.stderr_mark()), [])
        self.host.stop("old generation", generation=-1)
        self.assertTrue(self.host.running())
        self.host.stop("current generation")
        self.assertFalse(self.host.running())


if __name__ == "__main__":
    unittest.main()
