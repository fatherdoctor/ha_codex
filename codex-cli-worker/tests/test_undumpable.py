"""The worker marks itself not dumpable, so a sandboxed command cannot read its memory or environment."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class UndumpableWorkerTests(unittest.TestCase):
    """``server.py: make_worker_undumpable`` sets the flag (moved here from the removed test_gate.py)."""

    def test_the_flag_is_set(self) -> None:
        # Only the function is run (server.py starts threads on import); PR_GET_DUMPABLE is 3.
        code = (
            "import ctypes, sys;"
            "sys.path.insert(0, sys.argv[1]);"
            "from worker_constants import PR_SET_DUMPABLE;"
            "src = open(sys.argv[1] + '/server.py').read();"
            "start = src.index('def make_worker_undumpable'); end = src.index('def main()');"
            "ns = {'PR_SET_DUMPABLE': PR_SET_DUMPABLE}; exec(src[start:end], ns);"
            "assert ns['make_worker_undumpable']();"
            "libc = ctypes.CDLL(None); print(libc.prctl(3, 0, 0, 0, 0))"
        )
        result = subprocess.run([sys.executable, "-c", code, str(Path(__file__).resolve().parents[1])],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stdout.strip(), "0")


if __name__ == "__main__":
    unittest.main()
