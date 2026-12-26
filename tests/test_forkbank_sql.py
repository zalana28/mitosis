"""Unit tests for the FORKBANK SQL parser/compiler (pure functions, no Virtax)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.forkbank import parse_select, parse_transaction, parse_update  # noqa: E402


class SqlParserTest(unittest.TestCase):
    def test_parse_update(self) -> None:
        self.assertEqual(parse_update("UPDATE accounts SET balance = balance - 500 WHERE node = 'a' AND id = 1"), ("a", 1, -500))
        self.assertEqual(parse_update("update accounts set balance=balance+300 where node='b' and id=12"), ("b", 12, 300))
        with self.assertRaises(ValueError):
            parse_update("UPDATE accounts SET balance = 1 WHERE node = 'a' AND id = 1")
        with self.assertRaises(ValueError):
            parse_update("UPDATE accounts SET balance = balance - 0 WHERE node = 'a' AND id = 1")

    def test_parse_transaction(self) -> None:
        sql = (
            "BEGIN;"
            "UPDATE accounts SET balance = balance - 500 WHERE node = 'a' AND id = 1;"
            "UPDATE accounts SET balance = balance + 500 WHERE node = 'b' AND id = 2;"
            "COMMIT;"
        )
        self.assertEqual(parse_transaction(sql), [("a", 1, -500), ("b", 2, 500)])
        with self.assertRaises(ValueError):
            parse_transaction("UPDATE accounts SET balance = balance - 1 WHERE node = 'a' AND id = 1;")
        with self.assertRaises(ValueError):
            parse_transaction("BEGIN; COMMIT;")

    def test_parse_select(self) -> None:
        self.assertEqual(parse_select("SELECT balance FROM accounts WHERE node = 'a' AND id = 1"), {"kind": "balance", "node": "a", "id": 1})
        self.assertEqual(parse_select("SELECT SUM(balance) AS total FROM accounts WHERE node = 'b'"), {"kind": "sum", "node": "b"})
        self.assertEqual(parse_select("SELECT SUM(balance) FROM accounts;"), {"kind": "sum", "node": None})
        with self.assertRaises(ValueError):
            parse_select("SELECT * FROM accounts")


if __name__ == "__main__":
    unittest.main()
