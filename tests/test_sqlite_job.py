"""Unit test for the real SQLite workload: real transactions vs pure oracle."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))


class SqliteJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import sqlite_job  # noqa: E402

        cls.j = sqlite_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def oracle(self, item: int) -> dict:
        j = self.j
        part = item % (j.ACCOUNTS // j.PARTITION)
        base = part * j.PARTITION
        balances = {i: j.initial_balance(i) for i in range(base, base + j.PARTITION)}
        for src, dst, amount in j.transfers_for(item):
            balances[src] -= amount
            balances[dst] += amount
        rows = sorted(balances.items())
        digest = hashlib.sha256("".join(f"{i}:{b}\n" for i, b in rows).encode()).hexdigest()
        return {
            "item": item,
            "partition": base,
            "transfers": j.TRANSFERS,
            "partition_sum": sum(b for _, b in rows),
            "total_sum": sum(j.initial_balance(i) for i in range(j.ACCOUNTS)),
            "digest": digest,
        }

    def test_real_sqlite_transactions_match_oracle_and_preserve_total(self) -> None:
        j = self.j
        state = j.warm()
        try:
            info = j.info(state)
            self.assertEqual(info["accounts"], j.ACCOUNTS)
            self.assertEqual(info["total_balance"], sum(j.initial_balance(i) for i in range(j.ACCOUNTS)))
            self.assertTrue(info["warm_key_on_disk"] is False)
            self.assertTrue(info["sqlite_version"])
            for item in range(12):
                got = j.solve(state, item)
                self.assertEqual(got, self.oracle(item), f"item {item}")
            # Real SQLite CHECK constraint rejects negative balances inside a transaction.
            with self.assertRaises(Exception):
                state["conn"].execute("BEGIN IMMEDIATE")
                state["conn"].execute("UPDATE accounts SET balance = -1 WHERE id = 0")
            state["conn"].execute("ROLLBACK")
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
