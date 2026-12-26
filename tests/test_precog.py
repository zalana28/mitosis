"""Unit tests for PRECOG: predictor, traces and the settlement job (no cluster)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "src"))

from mitosis.precog import LFUPredictor, make_trace, stats, trace_sha256  # noqa: E402


class PredictorTest(unittest.TestCase):
    def test_sees_only_the_past_and_ranks_by_frequency(self) -> None:
        p = LFUPredictor(window=8, k=2)
        self.assertEqual(p.predict(), [])                     # no past, no guess
        for req in ("a", "b", "a"):
            self.assertLessEqual(set(p.predict()), set(p.history))   # never a request that has not happened
            p.observe(req)
        self.assertEqual(p.predict(), ["a", "b"])

    def test_window_forgets_and_recency_breaks_ties(self) -> None:
        p = LFUPredictor(window=3, k=3)
        for req in ("x", "y", "z", "y", "z"):
            p.observe(req)
        self.assertEqual(p.predict(), ["z", "y"])            # the window of 3 already forgot x
        p.observe("w")
        self.assertEqual(p.predict(), ["w", "z", "y"])        # all tie at 1: most recent first
        with self.assertRaises(ValueError):
            LFUPredictor(window=0, k=1)


class TraceTest(unittest.TestCase):
    def test_traces_are_deterministic_and_honest_about_the_control(self) -> None:
        skewed = make_trace("skewed", 30, 20261226, 12)
        self.assertEqual(skewed, make_trace("skewed", 30, 20261226, 12))
        self.assertEqual(trace_sha256(skewed), trace_sha256(make_trace("skewed", 30, 20261226, 12)))
        self.assertNotEqual(skewed, make_trace("skewed", 30, 20261227, 12))
        self.assertTrue(all(0 <= r < 12 for r in skewed))
        uniform = make_trace("uniform", 14, 20261226, 5000)
        self.assertEqual(len(set(uniform)), 14)               # an unpredictable stream rarely repeats
        p = LFUPredictor(window=8, k=4)
        control_hits = sum(1 for r in uniform if r in p.predict() or p.observe(r))
        self.assertEqual(control_hits, 0)
        p = LFUPredictor(window=8, k=4)
        hits = 0
        for r in skewed:
            hits += r in p.predict()
            p.observe(r)
        self.assertTrue(0 < hits < len(skewed))
        self.assertEqual(stats([3.0, 1.0, 2.0]), {"n": 3, "median": 2.0, "min": 1.0, "max": 3.0})
        self.assertIsNone(stats([]))
        with self.assertRaises(ValueError):
            make_trace("magic", 3, 1, 3)


class PrecogJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MITOSIS_WARM_KEY_FILE"] = str(Path(cls._tmp.name) / "warm.key")
        import precog_job

        cls.j = precog_job

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_a_receipt_proves_the_future_happened_in_this_universe(self) -> None:
        j = self.j
        total = sum(j.initial_balance(i) for i in range(j.ACCOUNTS))
        here, there = j.warm(), j.warm()
        try:
            for state in (here, there):
                self.assertEqual(j.solve(state, {"op": "recall", "req": 5})["found"], False)
            first = j.solve(here, {"op": "batch", "req": 5})["receipt"]
            same = j.solve(there, {"op": "batch", "req": 5})["receipt"]
            self.assertEqual((first["digest"], first["seq"], first["report"]), (same["digest"], same["seq"], same["report"]))
            self.assertEqual(first["total"], total)
            recall = j.solve(there, {"op": "recall", "req": 5})
            self.assertTrue(recall["found"])
            self.assertEqual(recall["receipt"], same)
            # A different history leads to a different world, and seq counts the batches this universe ran.
            other = j.solve(here, {"op": "batch", "req": 9})["receipt"]
            self.assertEqual(other["seq"], 2)
            self.assertNotEqual(other["digest"], same["digest"])
            again = j.solve(here, {"op": "batch", "req": 5})["receipt"]
            self.assertEqual(again["seq"], 3)
            self.assertEqual(j.solve(here, {"op": "recall", "req": 5})["receipt"]["seq"], 3)
            state = j.solve(here, {"op": "state"})
            self.assertEqual((state["seq"], state["total"], state["integrity"], state["receipts"]), (3, total, "ok", 2))
            self.assertEqual(j.solve(here, {"op": "state"})["digest"], again["digest"])
        finally:
            here["conn"].close()
            there["conn"].close()

    def test_oracle_replays_a_history_without_a_database(self) -> None:
        j = self.j
        state = j.warm()
        try:
            balances = {i: j.initial_balance(i) for i in range(j.ACCOUNTS)}
            for req in (3, 3, 8):
                receipt = j.solve(state, {"op": "batch", "req": req})["receipt"]
                for src, dst, amount in j.batch_for(req):
                    balances[src] -= amount
                    balances[dst] += amount
                self.assertEqual(receipt["digest"], j.digest(balances))
                self.assertEqual(receipt["report"], j.report(balances))
            self.assertTrue(all(b >= 0 for b in balances.values()))
        finally:
            state["conn"].close()

    def test_info_is_complete_json(self) -> None:
        state = self.j.warm()
        try:
            info = json.loads(json.dumps(self.j.info(state)))
            self.assertEqual((info["accounts"], info["seq"], info["warm_key_on_disk"]), (self.j.ACCOUNTS, 0, False))
            self.assertEqual(info["transfers_per_batch"], self.j.TRANSFERS)
        finally:
            state["conn"].close()


if __name__ == "__main__":
    unittest.main()
