"""Unit test for the hot SQLite job: live writer thread, contiguous journal, integrity."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))


class HotSqliteJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import hot_sqlite_job  # noqa: E402

        cls.j = hot_sqlite_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_live_writer_advances_and_keeps_invariants(self) -> None:
        j = self.j
        state = j.warm()
        try:
            time.sleep(0.15)
            s1 = j.solve(state, {"op": "status"})
            time.sleep(0.25)
            s2 = j.solve(state, {"op": "status"})
            self.assertEqual(s1["integrity"], "ok")
            self.assertEqual(s2["integrity"], "ok")
            self.assertGreaterEqual(s1["journal_count"], 1)
            self.assertGreater(s2["journal_count"], s1["journal_count"])
            for s in (s1, s2):
                self.assertTrue(s["contiguous"])
                self.assertEqual(s["negative_accounts"], 0)
                self.assertEqual(s["accounts"], j.ACCOUNTS)
                self.assertEqual(s["total"], sum(j.initial_balance(i) for i in range(j.ACCOUNTS)))
                self.assertTrue(s["writer_alive"])
        finally:
            state["stop"].set()
            state["writer"].join(timeout=2)
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
