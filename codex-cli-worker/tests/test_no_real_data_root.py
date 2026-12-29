"""A unittest run of the chat tests leaves the app's real data folder alone.

Under pytest, conftest.py fails any test that writes under /data. A plain `python -m unittest` run has no such
guard, and a run as root used to leave /data/schedules.sqlite3 behind: the chat tests list chats, listing chats
reads the schedule store under DATA_ROOT, and those tests did not move DATA_ROOT. The leftover file then made
later sandbox tests fail on that machine. This test runs those modules here and fails if anything below the real
DATA_ROOT appears, changes or goes away.

Without root (or another way to create /data) nothing can be written there, so the test passes on such a machine
either way; it guards the runs that matter, in containers and on CI runners that run as root.
"""
import io
import unittest

from app_folders import changes, snapshot
from test_server import server

# The real folder, read when this module loads and before any test patches DATA_ROOT.
REAL_DATA_ROOT = server.DATA_ROOT

# Every module whose tests list chats through the API or open the chat page.
CHAT_MODULES = ("test_attachments", "test_conversations", "test_cx_ui", "test_integration_notice")
# Every test class that runs run_task up to the start of Codex: beginning the exchange saves the chat through the
# store, whatever the test does with server.update_task. LaunchParityTests holds the launch of both a scheduled run
# and a chat on the page, and so checks that neither writes under this folder.
LAUNCH_TESTS = ("test_sched_parity.LaunchParityTests", "test_server.TaskLaunchFailureTests")


class RealDataRootTests(unittest.TestCase):
    def changes_after(self, names):
        """Run the named tests here and return what changed under the real data folder, with the run's result."""
        self.assertEqual(str(REAL_DATA_ROOT), "/data")
        before = snapshot((REAL_DATA_ROOT,))
        suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        self.assertTrue(result.testsRun > 0)
        return changes(before, snapshot((REAL_DATA_ROOT,))), result

    def test_chat_tests_write_nothing_under_the_real_data_root(self):
        changed, result = self.changes_after(CHAT_MODULES)
        self.assertEqual(changed, [],
                         f"a chat test wrote under the real {REAL_DATA_ROOT}; patch server.DATA_ROOT in its setUp")
        self.assertTrue(result.wasSuccessful(), [str(test) for test, _ in result.errors + result.failures])

    def test_launch_tests_write_nothing_under_the_real_data_root(self):
        """Where /data cannot be made, a launch test that writes there fails instead, so the run must also pass."""
        changed, result = self.changes_after(LAUNCH_TESTS)
        self.assertEqual(changed, [], f"a launch test wrote under the real {REAL_DATA_ROOT}; isolate its folders")
        self.assertTrue(result.wasSuccessful(), [str(test) for test, _ in result.errors + result.failures])


if __name__ == "__main__":
    unittest.main()
