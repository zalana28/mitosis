"""Unit tests for SENTINEL: the three-store service, the guard, bisect and blame (no cluster)."""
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

import sentinel_job as job  # noqa: E402
from mitosis.sentinel import audit_verdict, bisect, blame, guard_verdict, replay  # noqa: E402


class _ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._saved = (job.CRASH_ENABLED, job.WARM_KEY_FILE, job.STATE_FILE, job.CRASH_NOTE)
        job.CRASH_ENABLED = False        # a bomb raises instead of killing the test runner
        job.WARM_KEY_FILE = os.path.join(self.tmp.name, "warm.key")
        job.STATE_FILE = os.path.join(self.tmp.name, "ledger-state.json")
        job.CRASH_NOTE = os.path.join(self.tmp.name, "crash.json")
        self.total0 = job.initial_total()

    def tearDown(self) -> None:
        job.CRASH_ENABLED, job.WARM_KEY_FILE, job.STATE_FILE, job.CRASH_NOTE = self._saved

    def warm(self) -> dict:
        state = job.warm()
        self.addCleanup(job.close, state)
        return state

    @staticmethod
    def apply(state: dict, req: int) -> dict | None:
        try:
            return job.solve(state, {"op": "apply", "req": req})
        except RuntimeError:
            return None                           # what the controller sees: no answer

    @staticmethod
    def state(state: dict) -> dict:
        return job.solve(state, {"op": "state"})


class ServiceTest(_ServiceCase):
    def test_warm_is_complete_json_and_consistent(self) -> None:
        state = self.warm()
        info = json.loads(json.dumps(job.info(state)))
        self.assertEqual(info["accounts"], job.ACCOUNTS)
        self.assertEqual(info["total_balance"], self.total0)
        self.assertTrue(info["stores_consistent"])
        self.assertFalse(info["warm_key_on_disk"])
        report = self.state(state)
        self.assertEqual(report["file"], {"processed": 0, "total": self.total0})
        self.assertGreaterEqual(report["min_balance"], job.FLOOR)
        self.assertEqual(report["integrity"], "ok")

    def test_request_kinds_are_a_pure_function_of_the_id(self) -> None:
        kinds = [job.kind_for(r) for r in range(1, 41)]
        self.assertEqual([r for r, k in zip(range(1, 41), kinds) if k == "bomb"], sorted(job.BOMBS))
        self.assertEqual([r for r, k in zip(range(1, 41), kinds) if k == "mint"], sorted(job.MINTS))
        self.assertEqual([r for r, k in zip(range(1, 41), kinds) if k == "latent"], [job.LATENT])
        self.assertEqual(job.transfers_for(6), [])                         # a bomb never reaches the database
        self.assertEqual(len(job.transfers_for(3)), job.TRANSFERS)
        self.assertEqual(job.transfers_for(3), job.transfers_for(3))       # deterministic

    def test_healthy_request_keeps_all_three_stores_agreeing(self) -> None:
        state = self.warm()
        reply = self.apply(state, 3)
        self.assertEqual(reply["kind"], "transfer")
        self.assertEqual(reply["total"], self.total0)                      # money is conserved
        self.assertEqual(reply["file"], {"processed": 1, "total": self.total0})
        self.assertEqual((reply["processed"], reply["processed_mem"]), (1, 1))
        self.assertTrue(reply["stores_consistent"])
        self.assertTrue(guard_verdict(job, reply, expected_total=self.total0, expected_processed=1)["healthy"])

    def test_bomb_leaves_a_half_finished_write_in_every_store_but_the_database(self) -> None:
        state = self.warm()
        self.apply(state, 2)
        self.assertIsNone(self.apply(state, min(job.BOMBS)))            # request 6: the process would be gone
        wreck = self.state(state)                                          # ...but its stores would look like this
        self.assertEqual(wreck["file"]["processed"], 2)                    # the file believes the request happened
        self.assertEqual(wreck["processed_mem"], 2)
        self.assertEqual(wreck["processed"], 1)                            # the database never committed it
        self.assertFalse(wreck["stores_consistent"])
        self.assertEqual(wreck["digest"], job.digest(replay(job, [2])))

    def test_mint_is_consistent_and_still_wrong(self) -> None:
        state = self.warm()
        reply = self.apply(state, 11)
        self.assertTrue(reply["stores_consistent"])
        self.assertEqual(reply["integrity"], "ok")
        self.assertEqual(reply["total"], self.total0 + job.MINT_AMOUNT)
        verdict = guard_verdict(job, reply, expected_total=self.total0, expected_processed=1)
        self.assertFalse(verdict["healthy"])
        self.assertEqual(len(verdict["reasons"]), 1)
        self.assertIn("not conserved", verdict["reasons"][0])

    def test_latent_request_passes_every_guard_check_and_fails_the_audit(self) -> None:
        state = self.warm()
        reply = self.apply(state, job.LATENT)
        self.assertTrue(guard_verdict(job, reply, expected_total=self.total0, expected_processed=1)["healthy"])
        self.assertFalse(audit_verdict(job, reply)["passed"])
        self.assertLess(reply["min_balance"], job.FLOOR)
        self.assertEqual(reply["digest"], job.digest(replay(job, [job.LATENT])))


class GuardBisectBlameTest(_ServiceCase):
    def test_oracle_equals_the_service_step_by_step(self) -> None:
        state = self.warm()
        history = []
        for req in range(1, 41):
            if self.apply(state, req) is None:
                continue                                   # the unprotected service is dead from here on in reality
            history.append(req)
            self.assertEqual(self.state(state)["digest"], job.digest(replay(job, history)))
        self.assertEqual(len(history), 37)

    def test_guarded_history_the_oracle_way(self) -> None:
        trace = list(range(1, 41))
        promoted = [r for r in trace if job.kind_for(r) in ("transfer", "latent")]
        states = [replay(job, promoted[:k]) for k in range(len(promoted) + 1)]
        flags = [min(s.values()) < job.FLOOR for s in states]
        self.assertEqual(flags, sorted(flags))             # monotone: the one thing bisect needs
        self.assertFalse(flags[0])
        self.assertTrue(flags[-1])
        calls = []

        def bad(k: int) -> bool:
            calls.append(k)
            return flags[k]

        found = bisect(bad, len(states) - 1)
        self.assertEqual(promoted[found["first_bad"] - 1], job.LATENT)
        self.assertLessEqual(len(calls), 6)                # log2(36) probes, not 35
        self.assertEqual(calls, [p["mid"] for p in found["probes"]])
        for probe in found["probes"]:
            self.assertTrue(probe["lo"] <= probe["mid"] < probe["hi"])

    def test_bisect_edges(self) -> None:
        self.assertEqual(bisect(lambda k: k >= 1, 1), {"probes": [{"lo": 0, "hi": 1, "mid": 0, "bad": False}], "first_bad": 1})
        self.assertEqual(bisect(lambda k: k >= 1, 8)["first_bad"], 1)   # every commit but the first is bad
        self.assertEqual(bisect(lambda k: True, 8)["first_bad"], 0)     # a history bad from the start
        with self.assertRaises(ValueError):
            bisect(lambda k: True, 0)

    def test_blame_lists_exactly_the_rows_a_request_changed(self) -> None:
        before, after = replay(job, [1, 2]), replay(job, [1, 2, job.LATENT])
        rows = blame(before, after)
        self.assertEqual([r["account"] for r in rows[:3]], [314, 777, 120])
        self.assertEqual(rows[0]["delta"], -job.LATENT_TRANSFERS[0][2])
        self.assertEqual(sum(r["delta"] for r in rows), 0)                # money moved, none vanished
        self.assertEqual(blame(before, before), [])


if __name__ == "__main__":
    unittest.main()
