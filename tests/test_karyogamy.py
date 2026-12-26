"""Local tests for KARYOGAMY's durable ledger (no Virtax cluster needed)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.karyogamy import ClusterLedger  # noqa: E402


class LedgerTest(unittest.TestCase):
    def test_versions_and_intent_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ClusterLedger(tmp)
            self.assertEqual(ledger.load_versions(), {"head": None, "versions": {}})
            self.assertIsNone(ledger.load_intent())

            versions = {"head": 0, "versions": {"0": {"version": 0, "parents": [], "nodes": {}}}}
            ledger.save_versions(versions)
            self.assertEqual(ledger.load_versions(), versions)
            self.assertEqual(json.loads(ledger.versions_path.read_text()), versions)

            intent = {"version": 1, "base_version": 0, "status": "preparing", "staged": {"a": {"point_id": "pnt_a"}}}
            ledger.save_intent(intent)
            self.assertEqual(ledger.load_intent(), intent)
            ledger.clear_intent()
            self.assertIsNone(ledger.load_intent())
            ledger.clear_intent()  # idempotent
            self.assertFalse(ledger.intent_path.exists())

    def test_atomic_rewrite_leaves_no_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ClusterLedger(tmp)
            for i in range(5):
                ledger.save_versions({"head": i, "versions": {str(i): {"version": i}}})
                ledger.save_intent({"version": i + 1, "status": "preparing", "staged": {}})
            self.assertEqual(ledger.load_versions()["head"], 4)
            self.assertEqual(ledger.load_intent()["version"], 5)
            left = sorted(os.listdir(tmp))
            self.assertEqual(left, ["intent.json", "versions.json"])


if __name__ == "__main__":
    unittest.main()
