"""The edit that takes only the app's own entry out of Home Assistant's block list (ban_file.py)."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ban_file  # noqa: E402
from ban_file import ABSENT, REFUSED, REMOVED  # noqa: E402

ADDRESS = "192.0.2.7"
MAPPED = "::ffff:" + ADDRESS
TIME = "  banned_at: '2026-01-02T03:04:05.000006+00:00'\n"


def entry(name):
    """Return one entry as Home Assistant appends it."""
    return f"\n{name}:\n{TIME}"


OWN = entry(ADDRESS)
OTHER = entry("198.51.100.4")
THIRD = entry("203.0.113.9")
IPV6 = entry("2001:db8::7")

# name, input, address, the answer, the text after (None: no new text)
TEXT_CASES = (
    ("C1 Home Assistant's own form", OTHER + OWN + THIRD, ADDRESS, REMOVED, OTHER + "\n" + THIRD),
    ("C2 start of other addresses", entry("192.0.2.70") + OWN + entry("192.0.2.77"), ADDRESS, REMOVED,
     entry("192.0.2.70") + "\n" + entry("192.0.2.77")),
    ("C3 single quotes", f"'{ADDRESS}':\n{TIME}{OTHER}", ADDRESS, REMOVED, OTHER),
    ("C3 double quotes", f'"{ADDRESS}":\n{TIME}{OTHER}', ADDRESS, REMOVED, OTHER),
    ("C4 the only entry", f"{ADDRESS}:\n{TIME}", ADDRESS, REMOVED, ""),
    ("C4 the only entry after a blank line", OWN, ADDRESS, REMOVED, ""),
    ("C5 twice", OWN + OTHER + OWN, ADDRESS, REMOVED, "\n" + OTHER + "\n"),
    ("C5 twice, once in another form", f"{OWN}? {ADDRESS}\n:\n{TIME}", ADDRESS, REFUSED, None),
    ("C6 comments and blank lines", f"# one\n{OTHER}\n# two\n{OWN}\n  # three\n\n# four\n{THIRD}# five\n", ADDRESS,
     REMOVED, f"# one\n{OTHER}\n# two\n\n\n  # three\n\n# four\n{THIRD}# five\n"),
    ("C6 a comment inside the entry", f"{ADDRESS}:\n# note\n{TIME}{OTHER}", ADDRESS, REMOVED, OTHER),
    ("C7 CRLF", (OTHER + OWN + THIRD).replace("\n", "\r\n"), ADDRESS, REMOVED,
     (OTHER + "\n" + THIRD).replace("\n", "\r\n")),
    ("C7 no newline at the end", (OWN + OTHER).rstrip("\n"), ADDRESS, REMOVED, ("\n" + OTHER).rstrip("\n")),
    ("C7 own entry last, no newline", (OTHER + OWN).rstrip("\n"), ADDRESS, REMOVED, OTHER + "\n"),
    ("C8 flow style", "{" + ADDRESS + ": {banned_at: x}}\n", ADDRESS, REFUSED, None),
    ("C8 flow style in another entry", OWN + "198.51.100.4: {banned_at: x}\n", ADDRESS, REFUSED, None),
    ("C8 anchor", f"{ADDRESS}: &a\n{TIME}198.51.100.4: *a\n", ADDRESS, REFUSED, None),
    ("C8 tab", OWN + "198.51.100.4:\t\n" + TIME, ADDRESS, REFUSED, None),
    ("C8 list", f"- {ADDRESS}\n", ADDRESS, REFUSED, None),
    ("C9 not YAML", OWN + "198.51.100.4\n  banned_at: 'x\n", ADDRESS, REFUSED, None),
    ("C9 a date that does not exist", OWN + "198.51.100.4:\n  banned_at: 2026-13-45\n", ADDRESS, REFUSED, None),
    ("C9 not UTF-8", (OWN.encode() + b"# \xff\n").decode("utf-8", "surrogateescape"), ADDRESS, REFUSED, None),
    ("C10 IPv6 stays", IPV6 + OWN + entry(f"'{MAPPED}'"), ADDRESS, REMOVED, IPV6 + "\n" + entry(f"'{MAPPED}'")),
    ("C10 only the mapped form", IPV6 + entry(f"'{MAPPED}'"), ADDRESS, ABSENT, None),
    ("C11 not in the file", OTHER, ADDRESS, ABSENT, None),
    ("C11 empty file", "", ADDRESS, ABSENT, None),
    ("C14 empty address", OWN, "", REFUSED, None),
    ("C14 pattern", OWN, "192.0.2.*", REFUSED, None),
    ("C14 newline", OWN, ADDRESS + "\n", REFUSED, None),
    ("C14 newline in an IPv6 zone", OWN, "2001:db8::7%a\n", REFUSED, None),
)


class TextTests(unittest.TestCase):
    def test_each_case(self):
        for name, text, address, answer, after in TEXT_CASES:
            with self.subTest(name):
                result = ban_file.remove_own_ban(text, address)
                self.assertEqual((result.answer, result.text), (answer, after))
                self.assertEqual(result.reason is not None, answer == REFUSED)
                if answer == REMOVED:
                    wanted = yaml.safe_load(text)
                    del wanted[address]
                    self.assertEqual(yaml.safe_load(result.text) or {}, wanted)


class FileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "files"
        self.folder.mkdir()
        self.path = self.folder / "blocks.yaml"
        self.backups = self.root / "copies"

    def remove(self, address=ADDRESS, hook=None):
        return ban_file.remove_from_file(self.path, address, self.backups, hook)

    def copies(self):
        return [path.read_text() for path in sorted(self.backups.glob("*"))]

    def append(self, text):
        with self.path.open("a") as target:
            target.write(text)

    def test_a_target_or_an_address_that_cannot_be_edited_is_refused_and_nothing_changes(self):
        target = self.root / "target.yaml"
        target.write_text(OWN)
        cases = (
            ("C12 symbolic link", lambda: self.path.symlink_to(target), ADDRESS, ban_file.BAD_FILE),
            ("C12 folder", self.path.mkdir, ADDRESS, ban_file.BAD_FILE),
            ("C12 pipe", lambda: os.mkfifo(self.path), ADDRESS, ban_file.BAD_FILE),
            ("C12 too large", lambda: self.path.write_text(OWN + "#" * 1024 * 1024), ADDRESS, ban_file.BAD_FILE),
            ("C14 address before the file", lambda: None, "192.0.2.*", ban_file.BAD_ADDRESS),
            ("C9 not UTF-8", lambda: self.path.write_bytes(OWN.encode() + b"# \xff\n"), ADDRESS, ban_file.BAD_YAML),
        )
        for name, make, address, reason in cases:
            with self.subTest(name):
                make()
                result = self.remove(address)
                self.assertEqual((result.answer, result.reason), (REFUSED, reason))
                self.assertFalse(self.backups.exists())
                self.assertEqual(target.read_text(), OWN)
                if self.path.is_dir():
                    self.path.rmdir()
                else:
                    self.path.unlink(missing_ok=True)

    def test_a_change_before_the_replace_is_read_again(self):
        self.path.write_text(OWN + OTHER)
        changes = [THIRD]
        result = self.remove(hook=lambda: changes and self.append(changes.pop()))
        self.assertEqual(result.answer, REMOVED)
        self.assertEqual(self.path.read_text(), "\n" + OTHER + THIRD)
        self.assertEqual(self.copies(), [OWN + OTHER + THIRD])

    def test_a_file_that_keeps_changing_is_refused(self):
        self.path.write_text(OWN)
        calls = []

        def change():
            calls.append(1)
            self.append(entry(f"198.51.100.{len(calls)}"))

        self.assertEqual(self.remove(hook=change).answer, REFUSED)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.path.read_text(), OWN + "".join(entry(f"198.51.100.{n}") for n in (1, 2, 3)))
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_the_mode_and_the_owner_are_kept(self):
        self.path.write_text(OWN + OTHER)
        self.path.chmod(0o640)
        before = self.path.stat()
        self.backups.mkdir()
        previous_mask = os.umask(0o200)
        try:
            self.assertEqual(self.remove().answer, REMOVED)
        finally:
            os.umask(previous_mask)
        after = self.path.stat()
        self.assertEqual(self.path.read_text(), "\n" + OTHER)
        self.assertEqual((after.st_mode, after.st_uid, after.st_gid), (before.st_mode, before.st_uid, before.st_gid))
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in self.backups.iterdir()], [0o600])
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_six_runs_leave_the_newest_five_copies(self):
        texts = [OWN + entry(f"198.51.100.{number}") for number in range(1, 7)]
        for text in texts:
            self.path.write_text(text)
            self.assertEqual(self.remove().answer, REMOVED)
        self.assertEqual(self.copies(), texts[1:])

    def test_a_copy_that_fails_leaves_the_file(self):
        self.path.write_text(OWN + OTHER)
        self.backups.write_text("a file where the folder should be")
        self.assertEqual(self.remove().answer, REFUSED)
        self.assertEqual(self.path.read_text(), OWN + OTHER)
        self.assertEqual(list(self.folder.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
