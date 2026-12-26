"""Unit tests for the real three-way merge and the SQLite MEIOSIS job (no cluster)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "src"))

from mitosis.meiosis import (  # noqa: E402
    BOTH_SAME,
    CONFLICT_FAIL,
    CONFLICT_OURS,
    CONFLICT_THEIRS,
    DELTA_COMPOSE,
    LEFT,
    RIGHT,
    UNCHANGED,
    child_patch,
    merge3,
)

COLS = {"balance": "additive", "tier": "opaque"}


class Merge3Test(unittest.TestCase):
    def setUp(self) -> None:
        self.base = {5: {"balance": 1000, "tier": "standard"}, 7: {"balance": 50, "tier": "standard"}}

    def test_one_sided_and_identical_changes(self) -> None:
        left = {5: {"balance": 1000, "tier": "gold"}, 7: {"balance": 50, "tier": "standard"}}
        right = {5: {"balance": 1000, "tier": "standard"}, 7: {"balance": 70, "tier": "standard"}}
        m = merge3(self.base, left, right, columns=COLS)
        self.assertEqual(m["rows"], {5: {"balance": 1000, "tier": "gold"}, 7: {"balance": 70, "tier": "standard"}})
        self.assertTrue(m["ok"])
        self.assertEqual(m["conflicts"], [])
        self.assertEqual(m["summary"][LEFT], 1)
        self.assertEqual(m["summary"][RIGHT], 1)
        self.assertEqual(m["summary"][UNCHANGED], 2)
        same = merge3(self.base, {5: {"balance": 900, "tier": "standard"}}, {5: {"balance": 900, "tier": "standard"}}, columns=COLS)
        self.assertEqual(same["summary"][BOTH_SAME], 1)

    def test_additive_deltas_compose_and_opaque_conflicts_need_a_policy(self) -> None:
        left = {5: {"balance": 300, "tier": "gold"}}       # -700
        right = {5: {"balance": 600, "tier": "frozen"}}    # -400
        m = merge3(self.base, left, right, columns=COLS, policy="theirs")
        balance = next(d for d in m["decisions"] if d["column"] == "balance")
        tier = next(d for d in m["decisions"] if d["column"] == "tier")
        self.assertEqual((balance["kind"], balance["merged"]), (DELTA_COMPOSE, 1000 - 700 - 400))
        self.assertEqual((tier["kind"], tier["merged"]), (CONFLICT_THEIRS, "frozen"))
        self.assertEqual(m["rows"][5], {"balance": -100, "tier": "frozen"})
        self.assertEqual(len(m["conflicts"]), 2)
        self.assertEqual(merge3(self.base, left, right, columns=COLS, policy="ours")["rows"][5]["tier"], "gold")
        failed = merge3(self.base, left, right, columns=COLS, policy="fail")
        self.assertFalse(failed["ok"])
        self.assertIsNone(failed["rows"][5]["tier"])
        self.assertEqual(failed["conflicts"][1]["kind"], CONFLICT_FAIL)

    def test_is_value_based_not_spec_based(self) -> None:
        """A transaction that 'wrote' a value identical to the ancestor is not a change."""
        noisy = {5: {"balance": 1000, "tier": "standard"}, 7: {"balance": 50, "tier": "gold"}}
        other = {5: {"balance": 1400, "tier": "standard"}, 7: {"balance": 50, "tier": "standard"}}
        m = merge3(self.base, noisy, other, columns=COLS, policy="fail")
        self.assertTrue(m["ok"])
        self.assertEqual(m["changes"], {5: {"balance": 1400}, 7: {"tier": "gold"}})
        updates, expect = child_patch(m, self.base)
        self.assertEqual(updates, {"5": {"balance": 1400}, "7": {"tier": "gold"}})
        self.assertEqual(expect, {"5": {"balance": 1000}, "7": {"tier": "standard"}})

    def test_inserts_deletes_and_modify_delete_conflicts(self) -> None:
        base5, base7 = self.base[5], self.base[7]
        inserted = {"balance": 1, "tier": "standard"}
        # Both sides insert the same row; the right side deletes a row the left left alone.
        m = merge3(self.base, {5: base5, 7: base7, 9: inserted}, {5: base5, 9: inserted}, columns=COLS)
        self.assertEqual(m["rows"], {5: base5, 9: inserted})
        self.assertEqual((m["deletes"], m["ok"]), ([7], True))
        # Modify/delete: the left side changed row 7, the right side deleted it.
        left = {5: base5, 7: {"balance": 70, "tier": "gold"}}
        right = {5: base5}
        ours = merge3(self.base, left, right, columns=COLS, policy="ours")
        self.assertEqual((ours["rows"][7], ours["deletes"]), ({"balance": 70, "tier": "gold"}, []))
        self.assertEqual(ours["conflicts"][0]["kind"], CONFLICT_OURS)
        theirs = merge3(self.base, left, right, columns=COLS, policy="theirs")
        self.assertEqual((theirs["rows"].get(7), theirs["deletes"]), (None, [7]))
        self.assertEqual(theirs["conflicts"][0]["kind"], CONFLICT_THEIRS)
        with self.assertRaises(ValueError):
            child_patch(theirs, self.base)
        mirrored = merge3(self.base, right, left, columns=COLS, policy="theirs")
        self.assertEqual(mirrored["rows"][7], {"balance": 70, "tier": "gold"})
        self.assertFalse(merge3(self.base, left, right, columns=COLS, policy="fail")["ok"])
        # A missing number is not a composable delta.
        none_left = {5: {"balance": None, "tier": "standard"}, 7: base7}
        m5 = merge3(self.base, none_left, {5: {"balance": 10, "tier": "standard"}, 7: base7}, columns=COLS, policy="theirs")
        kinds = {(d["key"], d["column"]): d["kind"] for d in m5["decisions"]}
        self.assertEqual(kinds[(5, "balance")], CONFLICT_THEIRS)
        self.assertEqual(kinds[(7, "balance")], UNCHANGED)

    def test_rejects_bad_policy_and_column_kind(self) -> None:
        with self.assertRaises(ValueError):
            merge3(self.base, {}, {}, columns=COLS, policy="whatever")
        with self.assertRaises(ValueError):
            merge3(self.base, {}, {}, columns={"balance": "magic"})


class SqliteMeiosisJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import sqlite_meiosis_job

        cls.j = sqlite_meiosis_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _state(self):
        return self.j.warm()

    def test_txn_tiers_prepare_commit_and_digest(self) -> None:
        j = self.j
        state = self._state()
        try:
            total = sum(j.initial_balance(i) for i in range(j.ACCOUNTS))
            init = j.solve(state, {"op": "state"})
            self.assertEqual((init["total"], init["integrity"], init["accounts"]), (total, "ok", j.ACCOUNTS))
            txn = {"id": "A2", "transfers": [[5, 6, 700]], "tiers": [[5, "gold"]]}
            prep = j.solve(state, {"op": "prepare", "id": "A", "txns": [txn]})
            self.assertTrue(prep["pending"])
            b5 = j.initial_balance(5)
            self.assertEqual(prep["txns"][0]["changes"], {
                "5": {"balance": [b5, b5 - 700], "tier": ["standard", "gold"]},
                "6": {"balance": [j.initial_balance(6), j.initial_balance(6) + 700], "tier": ["standard", "standard"]},
            })
            self.assertEqual(prep["total"], total)
            com = j.solve(state, {"op": "commit"})
            self.assertFalse(com["pending"])
            self.assertNotEqual(com["digest"], init["digest"])
            self.assertEqual(com["total"], total)
        finally:
            state["conn"].close()

    def test_info_is_complete_json(self) -> None:
        """The agent calls info() before it serves anything; a bug here kills the VM."""
        import json

        state = self._state()
        try:
            info = json.loads(json.dumps(self.j.info(state)))
            self.assertEqual((info["accounts"], info["pending"], info["warm_key_on_disk"]), (self.j.ACCOUNTS, None, False))
            self.assertTrue(info["memory_marker"] and info["boot_nonce"] and info["total_balance"] > 0)
        finally:
            state["conn"].close()

    def test_cas_patch_and_database_veto(self) -> None:
        j = self.j
        state = self._state()
        try:
            b20 = j.initial_balance(20)
            hit = j.solve(state, {"op": "patch", "updates": {"20": {"balance": b20 - 600}}, "expect": {"20": {"balance": b20}}})
            self.assertFalse(hit["rejected"])
            self.assertEqual(hit["applied"], 1)
            # A stale ancestor image must not overwrite: compare-and-swap refuses.
            stale = j.solve(state, {"op": "patch", "updates": {"20": {"balance": 1}}, "expect": {"20": {"balance": b20}}})
            self.assertTrue(stale["rejected"])
            self.assertIn("compare-and-swap", stale["error"])
            # Two branches each withdrawing 60% compose arithmetically to a negative
            # balance: SQLite's CHECK constraint is the judge, and it says no.
            veto = j.solve(state, {"op": "patch", "updates": {"20": {"balance": b20 - int(b20 * 0.6) * 2}}, "expect": {"20": {"balance": b20 - 600}}})
            self.assertTrue(veto["rejected"])
            self.assertIn("CHECK constraint failed", veto["error"])
            self.assertEqual(veto["integrity"], "ok")
            after = j.solve(state, {"op": "read", "ids": [20]})
            self.assertEqual(after["rows"]["20"]["balance"], b20 - 600)
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
