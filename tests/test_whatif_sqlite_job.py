"""Unit test for the WHAT-IF SQLite job: real SQL plans vs an independent oracle."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))


class WhatifJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import whatif_sqlite_job  # noqa: E402

        cls.j = whatif_sqlite_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_plan_transactions_and_score(self) -> None:
        j = self.j
        state = j.warm()
        try:
            info = j.info(state)
            total = sum(j.initial_balance(i) for i in range(j.ACCOUNTS))
            self.assertEqual(info["accounts"], j.ACCOUNTS)
            self.assertEqual(info["total_balance"], total)
            before0 = info["balance_0"]
            r = j.solve(state, {"op": "apply", "txns": [{"id": "t1", "transfers": [[1, 2, 500], [1, 0, 7]]}]})
            self.assertEqual(r["total"], total)
            self.assertEqual(r["score"], before0 + 7)
            self.assertEqual(r["txns"][0]["changes"]["1"], [j.initial_balance(1), j.initial_balance(1) - 507])
            self.assertEqual(r["txns"][0]["changes"]["2"], [j.initial_balance(2), j.initial_balance(2) + 500])
            self.assertEqual(r["txns"][0]["changes"]["0"], [before0, before0 + 7])
            self.assertGreater(r["score"], before0)
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
