"""Unit test for the replicated SQLite 2PC job: prepare/abort/commit."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))


class SqliteClusterJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import sqlite_cluster_job  # noqa: E402

        cls.j = sqlite_cluster_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_prepare_abort_and_commit(self) -> None:
        j = self.j
        state = j.warm()
        try:
            total = sum(j.initial_balance(i) for i in range(j.ACCOUNTS))
            initial = j.solve(state, {"op": "state"})
            txn = {"id": "T1", "transfers": [[1, 2, 500], [3, 4, 300]]}
            prep = j.solve(state, {"op": "prepare", "id": "T1", "txns": [txn]})
            self.assertTrue(prep["pending"])
            self.assertEqual(prep["txns"][0]["changes"]["1"], [j.initial_balance(1), j.initial_balance(1) - 500])
            with self.assertRaises(RuntimeError):
                j.solve(state, {"op": "state"})
            ab = j.solve(state, {"op": "abort"})
            self.assertFalse(ab["pending"])
            self.assertEqual(ab["digest"], initial["digest"])
            self.assertEqual(ab["total"], total)
            prep2 = j.solve(state, {"op": "prepare", "id": "T1", "txns": [txn]})
            com = j.solve(state, {"op": "commit"})
            self.assertFalse(com["pending"])
            self.assertNotEqual(com["digest"], initial["digest"])
            self.assertEqual(com["total"], total)
            self.assertEqual(prep2["txns"][0]["changes"], prep["txns"][0]["changes"])
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
