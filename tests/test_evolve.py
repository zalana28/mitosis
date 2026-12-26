"""Unit tests for EVOLVE: genes, viability, operators, the seeded search and its live birth path (no cluster)."""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "src"))

import evolve_job as job  # noqa: E402
from mitosis.evolve import (  # noqa: E402
    AMOUNT_MAX, AMOUNT_MIN, FLOOR, GENE_ACCOUNTS, GENES, RATE_MAX, RATE_MIN, Search, crossover_loci, develop, evaluate, gamete,
    image, initial_balances, mutate, mutation_transfers, offline_sweep, random_gene, random_genome, simulate, transfers, verdict_of,
)
from mitosis.meiosis import child_patch, merge3  # noqa: E402


def _rows(balances: dict) -> dict:
    return {str(k): {"balance": int(v)} for k, v in sorted(balances.items())}


class GeneTest(unittest.TestCase):
    def test_genes_are_seeded_in_range_and_conserves_money(self) -> None:
        rng = random.Random("t")
        genome = random_genome(rng)
        self.assertEqual(genome, random_genome(random.Random("t")))
        self.assertEqual(len(genome), GENES)
        base = initial_balances()
        before = sum(base.values())
        after = image(base, genome)
        self.assertEqual(sum(after.values()), before)                      # the house is an account too
        for gene in genome:
            self.assertNotEqual(gene["src"], gene["dst"])
            self.assertLess(max(gene["src"], gene["dst"]), GENE_ACCOUNTS)
            self.assertTrue(AMOUNT_MIN <= gene["amount"] <= AMOUNT_MAX)
            self.assertTrue(0 < gene["fee"] <= round(gene["amount"] * RATE_MAX))
            self.assertGreaterEqual(round(gene["amount"] * RATE_MIN), 0)

    def test_viability_database_then_floor_then_fitness(self) -> None:
        base = initial_balances()
        big = {"src": 1, "dst": 2, "amount": AMOUNT_MAX, "fee": round(AMOUNT_MAX * RATE_MAX)}
        twin = [big, dict(big), {"src": 3, "dst": 4, "amount": 1_000, "fee": 10}]
        verdict = evaluate(base, twin)
        self.assertFalse(verdict["valid"])
        self.assertEqual(verdict["lethal"], "database")                    # the second debit overdraws account 1
        self.assertIn("CHECK constraint", verdict["reason"])
        drained = {"src": 5, "dst": 6, "amount": 75_000, "fee": 10_000}    # 100,185 - 85,000 = 15,185 < floor
        verdict = evaluate(base, [drained])
        self.assertEqual((verdict["valid"], verdict["lethal"]), (False, "floor"))
        mild = {"src": 5, "dst": 6, "amount": 20_000, "fee": 3_000}
        verdict = evaluate(base, [mild])
        self.assertTrue(verdict["valid"])
        self.assertEqual(verdict["fitness"], 3_000)
        self.assertEqual(verdict["balances"][5], base[5] - 23_000)

    def test_express_and_image_agree_when_nothing_is_overdrawn(self) -> None:
        rng = random.Random("gentle")
        genome = [{"src": 40 + k, "dst": 80 + k, "amount": 10_000 + k, "fee": 100 + k} for k in range(GENES)]
        base = initial_balances()
        self.assertTrue(evaluate(base, genome)["valid"])
        self.assertEqual(evaluate(base, genome)["balances"], image(base, genome))


class OperatorTest(unittest.TestCase):
    def test_gamete_is_the_live_image_minus_the_genes_not_inherited(self) -> None:
        base = initial_balances()
        genome = [{"src": 10 + k, "dst": 60 + k, "amount": 5_000 + 100 * k, "fee": 50 + k} for k in range(GENES)]
        live = image(base, genome)
        mask = [k % 2 == 0 for k in range(GENES)]
        half = gamete(live, genome, mask)
        self.assertEqual(half, image(base, [g for g, keep in zip(genome, mask) if keep]))
        self.assertEqual(gamete(live, genome, [True] * GENES), live)
        self.assertEqual(gamete(live, genome, [False] * GENES), base)

    def test_mutations_change_one_locus_and_draw_the_same_amount_of_randomness(self) -> None:
        genome = [{"src": 1 + k, "dst": 50 + k, "amount": 30_000, "fee": 4_000} for k in range(GENES)]
        for seed in ("m1", "m2", "m3"):
            child, mutation = mutate(genome, random.Random(seed))
            k = mutation["locus"]
            self.assertEqual([g for i, g in enumerate(child) if i != k], [g for i, g in enumerate(genome) if i != k])
            self.assertEqual(mutation_transfers(genome[k], child[k])[:2], [[genome[k]["dst"], genome[k]["src"], 30_000], [0, genome[k]["src"], 4_000]])

    def test_develop_refuses_an_impossible_zygote_and_an_impossible_mutation(self) -> None:
        base = initial_balances()
        heavy = {"src": 7, "dst": 8, "amount": 60_000, "fee": 12_000}
        twin = [heavy, dict(heavy)]
        self.assertEqual(evaluate(base, twin, zygote=twin, mutation={"before": heavy, "after": heavy})["lethal"], "database")
        zygote = [{"src": 9, "dst": 10, "amount": 10_000, "fee": 1_000}]
        into_the_red = {"before": zygote[0], "after": {"src": 9, "dst": 10, "amount": 99_000, "fee": 10_000}}   # the fee overdraws
        balances, error = develop(base, zygote, into_the_red)
        self.assertIsNone(balances)
        self.assertIn("mutation", error or "")
        fine = {"before": zygote[0], "after": {"src": 9, "dst": 10, "amount": 5_000, "fee": 900}}
        balances, error = develop(base, zygote, fine)
        self.assertIsNone(error)
        self.assertEqual(balances, image(base, [fine["after"]]))


class SearchTest(unittest.TestCase):
    def test_same_seed_same_experiment(self) -> None:
        a = simulate("MITOSIS/EVOLVE/v1/7")
        b = simulate("MITOSIS/EVOLVE/v1/7")
        self.assertEqual(a, b)
        self.assertNotEqual(a["champion"], simulate("MITOSIS/EVOLVE/v1/8")["champion"])
        self.assertEqual(a["evaluated"], {"evolved": 64, "baseline": 64})

    def test_evolution_beats_random_search_at_an_equal_budget_more_often_than_not(self) -> None:
        sweep = offline_sweep(100)
        self.assertGreater(sweep["evolved_wins"], sweep["random_wins"] * 3)

    def test_search_rejects_silly_shapes(self) -> None:
        with self.assertRaises(ValueError):
            Search("x", generations=1)
        with self.assertRaises(ValueError):
            Search("x", population=1)


class LiveBirthPathTest(unittest.TestCase):
    """The exact sequence the controller runs inside a VM, against the real job."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._key = job.WARM_KEY_FILE
        job.WARM_KEY_FILE = os.path.join(self.tmp.name, "warm.key")

    def tearDown(self) -> None:
        job.WARM_KEY_FILE = self._key

    def test_job_info_is_complete_json(self) -> None:
        state = job.warm()
        self.addCleanup(job.close, state)
        info = json.loads(json.dumps(job.info(state)))
        self.assertEqual(info["accounts"], 1024)
        self.assertEqual(info["floor"], FLOOR)
        self.assertFalse(info["warm_key_on_disk"])
        self.assertTrue(info["memory_marker"] and info["boot_nonce"])

    def test_every_individual_matches_the_oracle_through_the_real_job(self) -> None:
        base = initial_balances()
        search = Search("MITOSIS/EVOLVE/v1/test")
        by_id: dict[int, dict] = {}
        live_rows: dict[int, dict] = {}
        seen = 0
        batch = search.next_batch()
        while batch:
            verdicts = []
            for ind in batch:
                state = job.warm()                                     # one fresh ledger = one fork of the ancestor
                if ind["kind"] in ("founder", "baseline"):
                    reply = job.solve(state, {"op": "apply", "transfers": [t for g in ind["genome"] for t in transfers(g)]})
                else:
                    pa, pb = (by_id[p] for p in ind["parents"])
                    mask = ind["inherited_from_a"]
                    merged = merge3(_rows(base), _rows(gamete(live_rows[pa["id"]], pa["genome"], mask)),
                                    _rows(gamete(live_rows[pb["id"]], pb["genome"], [not x for x in mask])), columns={"balance": "additive"})
                    self.assertTrue(merged["ok"])
                    updates, expect = child_patch(merged, _rows(base))
                    reply = job.solve(state, {"op": "patch", "updates": updates, "expect": expect})
                    if not reply.get("rejected"):
                        mut = ind["mutation"]
                        reply = job.solve(state, {"op": "apply", "transfers": mutation_transfers(mut["before"], mut["after"])})
                expected = verdict_of(base, ind)
                if reply.get("rejected"):
                    self.assertEqual(expected["lethal"], "database")
                    verdicts.append({"fitness": None, "valid": False, "lethal": "database"})
                else:
                    score = job.solve(state, {"op": "score"})
                    live_rows[ind["id"]] = {int(k): v["balance"] for k, v in score["rows"].items()}
                    if score["below_floor"]:
                        self.assertEqual(expected["lethal"], "floor")
                        verdicts.append({"fitness": None, "valid": False, "lethal": "floor"})
                    else:
                        self.assertTrue(expected["valid"])
                        self.assertEqual(score["digest"], job.digest(expected["balances"]))
                        self.assertEqual(score["house"], expected["fitness"])
                        verdicts.append({"fitness": score["house"], "valid": True, "lethal": None})
                by_id[ind["id"]] = ind
                seen += 1
                job.close(state)                                   # one ledger per individual, closed as soon as it is scored
            batch = search.next_batch(verdicts)
        self.assertEqual(seen, 128)
        self.assertEqual(search.summary()["evaluated"], {"evolved": 64, "baseline": 64})


if __name__ == "__main__":
    unittest.main()
