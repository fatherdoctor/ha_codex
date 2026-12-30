"""The one-time scan for old /config/ paths in the owner's own text after the move to /homeassistant (CX-HA-PATH)."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import old_path_scan  # noqa: E402

PLANTED = "invented-canary-text-7f3a"


class ScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agents = self.root / "AGENTS.md"
        self.notes = self.root / "workdir"
        self.notes.mkdir()
        self.notices = []
        self.schedules = []

    def scan(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = old_path_scan.scan_once(self.root, self.agents, self.notes, lambda: self.schedules,
                                             self.notify)
        return result, out.getvalue()

    def notify(self, *notice):
        """Record the notice; report it sent unless a test set self.sent to False."""
        self.notices.append(notice)
        return getattr(self, "sent", True)

    def test_a_planted_line_in_each_place_is_counted(self):
        self.agents.write_text(f"Keep notes in /config/notes.md {PLANTED}\nNothing here\nAlso /config/www/x\n")
        self.schedules = [{"name": "Morning check", "prompt": f"Read /config/automations.yaml {PLANTED}"},
                          {"name": "Clean", "prompt": "Read /homeassistant/automations.yaml"}]
        findings, log = self.scan()
        self.assertEqual([(f.lines, f.schedules) for f in findings], [(2, ()), (1, ("Morning check",))])
        self.assertIn("2 line(s) with /config/", log)
        self.assertIn("(schedules: Morning check)", log)
        title, message, notice_id = self.notices[0]
        self.assertEqual(notice_id, "codex_cli_config_path")
        self.assertIn("/homeassistant", title)
        self.assertIn("Morning check", message)

    def test_the_text_never_reaches_the_log_or_the_notification(self):
        self.agents.write_text(f"/config/secrets.yaml holds {PLANTED}\n")
        self.schedules = [{"name": "Night", "prompt": f"cat /config/{PLANTED}.yaml"}]
        _, log = self.scan()
        self.assertNotIn(PLANTED, log)
        self.assertNotIn(PLANTED, json.dumps(self.notices))
        self.assertNotIn("secrets.yaml", log + json.dumps(self.notices))

    def test_the_app_page_address_and_names_that_end_in_config_are_not_counted(self):
        self.agents.write_text("Open /config/app/abc_codex/config\nSee lovelace/config and .git/config\n"
                               "Home Assistant's own /configuration.yaml\n")
        findings, log = self.scan()
        self.assertEqual(findings, [])
        self.assertEqual(self.notices, [])
        self.assertIn("no /config/ path", log)

    def test_a_second_start_does_not_scan(self):
        self.agents.write_text("/config/x\n")
        self.scan()
        self.assertEqual(json.loads((self.root / old_path_scan.MARKER_NAME).read_text())["version"], "0.6")
        self.notices.clear()
        result, log = self.scan()
        self.assertIsNone(result)
        self.assertEqual(self.notices, [])
        self.assertEqual(log, "")

    def test_a_notice_that_was_not_sent_leaves_no_marker_so_the_next_start_scans_again(self):
        self.agents.write_text("/config/x\n")
        self.sent = False
        findings, log = self.scan()
        self.assertEqual(len(findings), 1)
        self.assertFalse((self.root / old_path_scan.MARKER_NAME).exists())
        self.assertIn("the scan runs again at the next start", log)
        self.sent = True
        findings, _ = self.scan()
        self.assertEqual(len(findings), 1)
        self.assertEqual(len(self.notices), 2)
        self.assertTrue((self.root / old_path_scan.MARKER_NAME).exists())

    def test_a_missing_file_and_a_broken_schedule_store_find_nothing(self):
        def broken():
            raise OSError("database is locked")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            findings = old_path_scan.scan_once(self.root, self.agents, self.notes, broken, self.notify)
        self.assertEqual(findings, [])
        self.assertIn("could not read the schedules (OSError)", out.getvalue())
        self.assertNotIn("database is locked", out.getvalue())



class NotesTests(unittest.TestCase):
    """The working folder's notes: Markdown and text files under it, read without following a link."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.notes = self.root / "media" / ".agents" / "codex"
        self.notes.mkdir(parents=True)
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "elsewhere.md").write_text("/config/elsewhere.yaml\n")

    def scan(self, notes_root=None):
        self.notices = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            findings = old_path_scan.scan_once(self.root, self.root / "AGENTS.md", notes_root or self.notes,
                                               list, lambda *notice: self.notices.append(notice) or True)
        return findings, out.getvalue()

    def test_an_old_path_in_a_note_is_counted_without_its_text_or_file_name(self):
        (self.notes / "projects").mkdir()
        (self.notes / "projects" / f"{PLANTED}.md").write_text(f"Edit /config/scripts.yaml {PLANTED}\nok\n")
        (self.notes / "todo.txt").write_text("Check /config/www/x.png\nRead /homeassistant/x\n")
        findings, log = self.scan()
        self.assertEqual([(f.place, f.lines) for f in findings], [(f"working folder's notes ({self.notes})", 2)])
        self.assertIn(f"working folder's notes ({self.notes}): 2 line(s) with /config/", log)
        self.assertIn("working folder's notes", self.notices[0][1])
        self.assertNotIn(PLANTED, log + json.dumps(self.notices))
        self.assertNotIn("scripts.yaml", log + json.dumps(self.notices))

    def test_links_hidden_folders_other_files_and_large_files_are_not_read(self):
        (self.notes / "link.md").symlink_to(self.outside / "elsewhere.md")
        (self.notes / "linked").symlink_to(self.outside, target_is_directory=True)
        (self.notes / ".git").mkdir()
        (self.notes / ".git" / "notes.md").write_text("/config/a\n")
        (self.notes / "settings.yaml").write_text("/config/a\n")
        (self.notes / "big.md").write_text("/config/a\n" + "x" * old_path_scan.MAX_NOTE_BYTES)
        (self.notes / "binary.md").write_bytes(b"\xff\xfe/config/a\n")
        findings, log = self.scan()
        self.assertEqual(findings, [])
        self.assertIn("the working folder's notes", log)

    def test_a_working_folder_that_is_a_link_or_missing_gives_none(self):
        link = self.root / "media" / "link"
        link.symlink_to(self.outside, target_is_directory=True)
        self.assertEqual(old_path_scan.note_files(link), [])
        self.assertEqual(old_path_scan.note_files(link / "."), [])
        self.assertEqual(old_path_scan.note_files(self.root / "missing"), [])
        findings, _ = self.scan(link)
        self.assertEqual(findings, [])

    def test_the_scan_stops_at_the_file_limit(self):
        for number in range(5):
            (self.notes / f"n{number}.md").write_text("/config/a\n")
        with unittest.mock.patch.object(old_path_scan, "MAX_NOTE_FILES", 3):
            findings, _ = self.scan()
        self.assertEqual(findings[0].lines, 3)


class StartTests(unittest.TestCase):
    def test_the_start_runs_the_scan_once_after_the_schedules_are_ready(self):
        source = (Path(old_path_scan.__file__).parent / "server.py").read_text(encoding="utf-8")
        main = source[source.index("\ndef main("):]
        self.assertLess(main.index("schedule_service.engine()"), main.index("old_path_scan.scan_once("))

    def test_the_start_scans_the_working_folder(self):
        source = (Path(old_path_scan.__file__).parent / "server.py").read_text(encoding="utf-8")
        self.assertIn("old_path_scan.scan_once(paths.data_root, paths.agents_path, paths.codex_workdir,", source)


if __name__ == "__main__":
    unittest.main()
