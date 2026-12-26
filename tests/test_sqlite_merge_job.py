"""Unit test for the SQLite branch-merge job: real SQL apply/patch/CAS behavior."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))


class SqliteMergeJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import sqlite_merge_job  # noqa: E402

        cls.j = sqlite_merge_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_apply_patch_state_and_cas(self) -> None:
        j = self.j
        state = j.warm()
        try:
            info = j.info(state)
            total = sum(j.initial_balance(i) for i in range(j.ACCOUNTS))
            self.assertEqual(info["accounts"], j.ACCOUNTS)
            self.assertEqual(info["total_balance"], total)
            self.assertEqual(j.solve(state, {"op": "state"})["total"], total)
            applied = j.solve(state, {"op": "apply", "txns": [{"id": "t1", "transfers": [[1, 2, 500]]}]})
            self.assertEqual(applied["txns"][0]["changes"], {"1": [j.initial_balance(1), j.initial_balance(1) - 500],
                                                              "2": [j.initial_balance(2), j.initial_balance(2) + 500]})
            self.assertEqual(applied["total"], total)
            # compare-and-swap patch requires the exact prior balance
            before = j.initial_balance(3)
            patched = j.solve(state, {"op": "patch", "updates": {"3": before - 7}, "expect": {"3": before}})
            self.assertEqual(patched["applied"], 1)
            self.assertEqual(patched["total"], total - 7)
            with self.assertRaises(RuntimeError):
                j.solve(state, {"op": "patch", "updates": {"3": 888}, "expect": {"3": before}})
            self.assertEqual(j.solve(state, {"op": "state"})["total"], total - 7)
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
