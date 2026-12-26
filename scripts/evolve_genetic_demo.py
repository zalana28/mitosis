"""EVOLVE live proof (v21): evolution in which every individual is a running machine.

Problem. A small bank earns fees by moving money between its 128 most active
accounts: a gene moves `amount` from `src` to `dst` and pays a `fee` to the house.
A genome has 8 genes. Fitness is the house balance — but only a viable organism
counts: an account below zero is impossible (SQLite's own CHECK constraint refuses
the write) and an account below the solvency floor is insolvent (a business rule).

Individuals are VMs forked from one ancestor Point. Two arms, equal budget:

  random search   64 random genomes, each expressed in its own fork as real SQL
  evolution       8 founders, then 7 generations of 8 children. A child inherits
                  each locus from one of the two fittest parents: the controller
                  builds each parent's gamete from its *live* image minus the genes
                  not inherited, the zygote is born from `merge3` + a compare-and-swap
                  patch on a fork of the ancestor, and one locus mutates — expressed
                  as guarded inverse + forward SQL the database may refuse.

Parents are selected (mu + lambda) from the two fittest of parents ∪ children, so
the search never regresses. Nothing is simulated: every fitness below is a query
against a live SQLite database, and the controller checks each individual against
an independent oracle.

Honesty. The problem is small and the parameters were chosen offline. The
evidence therefore also carries `offline_sweep`: the same experiment on 400 other
seeds, with the oracle in place of the machines. The live seed was fixed before
the run (the date), not picked after seeing the result.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import virtax  # noqa: E402
import evolve_job as job  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms, _post_json  # noqa: E402
from mitosis.evolve import (  # noqa: E402
    ACCOUNTS, AMOUNT_MAX, AMOUNT_MIN, FLOOR, GENES, GENE_ACCOUNTS, LIVE_SEED, RATE_MAX, RATE_MIN, SWEEP_SEEDS,
    Search, gamete, initial_balances, mutation_transfers, offline_sweep, transfers, verdict_of,
)
from mitosis.meiosis import child_patch, merge3  # noqa: E402
from mitosis.precog import stats  # noqa: E402
from mitosis.sqlite_cluster import fork_from_point, labels_for  # noqa: E402

GENERATIONS, POPULATION, PARALLEL = 8, 8, 4


def rows(balances: dict) -> dict:
    return {str(k): {"balance": int(v)} for k, v in sorted(balances.items())}


def ask(address: str, cmd: dict, timeout: float = 60.0) -> dict:
    """Send one command to an agent and never raise."""
    t = time.perf_counter()
    try:
        resp = _post_json(address, 8000, "/run", {"work": [{"index": 0, "item": cmd}]}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "ms": _ms(time.perf_counter() - t)}
    return {"ok": True, "value": resp["results"][0]["value"], "ms": _ms(time.perf_counter() - t)}


def phase_of(client, machine_id: str) -> str:
    try:
        for machine in client.machine.list(labels={"app": "mitosis"}):
            if machine.id == machine_id:
                return str(machine.phase)
        return "gone"
    except Exception as exc:  # noqa: BLE001
        return f"unknown: {type(exc).__name__}: {exc}"


def drop(client, fork: dict) -> dict:
    """Destroy an organism whether or not it is still running."""
    phase = phase_of(client, fork["machine_id"])
    errors: list[str] = []
    if phase == "running":
        try:
            client.machine.stop(fork["machine_id"], force=True, wait=True)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"stop: {exc}")
    if phase != "gone":
        try:
            client.machine.remove(fork["machine_id"], disks="all")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"remove: {exc}")
    try:
        client.network.remove(fork["network"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"network: {exc}")
    return {"phase_before": phase, "errors": errors}


def live_evaluator(point0: str, base: dict, health: dict, live_rows: dict, run_id: str, problems: list[str]):
    by_id = {}

    def one(ind: dict) -> tuple[dict, dict]:
        client = virtax.Client()
        rec: dict = {}
        verdict: dict = {"fitness": None, "valid": False, "lethal": None, "reason": "not evaluated"}
        try:
            fork = fork_from_point(client, point0, f"evolve-{ind['id']}", labels_for(run_id, "evolve-organism"))
            rec.update(ready_ms=fork["ready_ms"],
                       inherited=fork["health"].get("memory_marker") == health.get("memory_marker") and fork["health"].get("boot_nonce") == health.get("boot_nonce"))
            try:
                if ind["kind"] in ("founder", "baseline"):
                    flat = [t for gene in ind["genome"] for t in transfers(gene)]
                    reply = ask(fork["address"], {"op": "apply", "transfers": flat})
                    rec["birth"] = {"how": "genes expressed as guarded SQL from the ancestor", "statements": 2 * len(flat)}
                else:
                    pa, pb = (by_id[p] for p in ind["parents"])
                    mask = ind["inherited_from_a"]
                    left = gamete(live_rows[pa["id"]], pa["genome"], mask)              # live image minus the genes not inherited
                    right = gamete(live_rows[pb["id"]], pb["genome"], [not x for x in mask])
                    merged = merge3(rows(base), rows(left), rows(right), columns={"balance": "additive"})
                    updates, expect = child_patch(merged, rows(base))
                    rec["merge"] = dict(merged["summary"])
                    rec["patch_rows"] = len(updates)
                    reply = ask(fork["address"], {"op": "patch", "updates": updates, "expect": expect})
                    if not reply["ok"] or reply["value"].get("rejected"):
                        raise RuntimeError(f"zygote patch refused: {reply.get('error') or reply['value'].get('error')}")
                    mut = ind["mutation"]
                    rec["birth"] = {"how": "merge3 of two gametes + compare-and-swap patch, then the mutation as guarded SQL",
                                    "mutation": mut["kind"], "locus": mut["locus"]}
                    reply = ask(fork["address"], {"op": "apply", "transfers": mutation_transfers(mut["before"], mut["after"])})
                if not reply["ok"]:
                    raise RuntimeError(f"agent did not answer: {reply['error']}")
                value = reply["value"]
                if value.get("rejected"):
                    verdict = {"fitness": None, "valid": False, "lethal": "database", "reason": value["error"]}
                    rec["vetoed_by"] = "SQLite CHECK constraint"
                else:
                    score = ask(fork["address"], {"op": "score"})["value"]
                    rec["live"] = {k: score[k] for k in ("digest", "house", "below_floor", "min_balance", "integrity")}
                    live_rows[ind["id"]] = {int(k): v["balance"] for k, v in score["rows"].items()}
                    if score["below_floor"]:
                        verdict = {"fitness": None, "valid": False, "lethal": "floor", "reason": f"{score['below_floor']} account(s) below the floor of {job.FLOOR}"}
                        rec["vetoed_by"] = "solvency floor"
                    else:
                        verdict = {"fitness": score["house"], "valid": True, "lethal": None, "reason": None}
            finally:
                rec["destroyed"] = drop(client, fork)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"individual {ind['id']}: {type(exc).__name__}: {exc}")
            rec["error"] = f"{type(exc).__name__}: {exc}"
            verdict = {"fitness": None, "valid": False, "lethal": "error", "reason": rec["error"]}
        finally:
            client.close()
        expected = verdict_of(base, ind)
        rec["oracle"] = {k: expected[k] for k in ("fitness", "valid", "lethal")}
        rec["matches_oracle"] = (expected["valid"] == verdict["valid"] and expected["lethal"] == verdict["lethal"]
                                 and (not verdict["valid"] or expected["fitness"] == verdict["fitness"]))
        if verdict["valid"]:
            rec["digest_ok"] = bool(rec.get("live")) and rec["live"]["digest"] == job.digest(expected["balances"])
        by_id[ind["id"]] = ind
        return verdict, rec

    def run(batch: list[dict]) -> list[dict]:
        with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
            pairs = list(pool.map(one, batch))
        return pairs

    return run


def main() -> int:
    started = time.perf_counter()
    run_id = secrets.token_hex(4)
    problems: list[str] = []
    base = initial_balances()
    total0 = sum(base.values())
    evidence: dict = {
        "kind": "evolve_demo", "version": 21, "started_unix": time.time(),
        "state": {
            "engine": "one in-memory SQLite ledger per VM; fitness is a query against it",
            "accounts": ACCOUNTS, "gene_accounts": GENE_ACCOUNTS, "genes": GENES, "amount_range": [AMOUNT_MIN, AMOUNT_MAX],
            "fee_rate_range": [RATE_MIN, RATE_MAX], "floor": FLOOR, "initial_total": total0, "seed": LIVE_SEED,
            "generations": GENERATIONS, "population": POPULATION, "budget_per_arm": GENERATIONS * POPULATION,
            "selection": "(mu + lambda): the two fittest of parents and children parent the next generation",
            "lethal": ["SQLite CHECK(balance >= 0) refuses an impossible write", f"the solvency rule refuses an account below {FLOOR}"],
        },
    }
    t_sweep = time.perf_counter()
    evidence["offline_sweep"] = {**offline_sweep(SWEEP_SEEDS), "ms": _ms(time.perf_counter() - t_sweep),
                                 "note": "same experiment on other seeds with the oracle in place of the machines"}
    m = Mitosis(name="evolve")
    try:
        warm = m.provision_warm(ROOT / "demo" / "evolve_job.py", name="evolve-ancestor")
        health = warm["health"]
        if health.get("accounts") != ACCOUNTS or health.get("total_balance") != total0 or health.get("floor") != FLOOR:
            problems.append(f"ancestor health mismatch {health}")
        if health.get("warm_key_on_disk") is not False:
            problems.append("ancestor warm key still on disk")
        point = m.client.machine.capture(warm["machine_id"], name="evolve-v0", labels=labels_for(run_id, "evolve-ancestor"), wait=True)
        base_live = ask(warm["address"], {"op": "read"})["value"]["rows"]
        if {int(k): v["balance"] for k, v in base_live.items()} != base:
            problems.append("ancestor ledger differs from the oracle's initial ledger")
        evidence["ancestor"] = {k: warm[k] for k in ("machine_id", "address", "boot_ms")} | {"point": point.id, "health": health}
        evidence["state"]["sqlite_version"] = health.get("sqlite_version")

        search = Search(LIVE_SEED, generations=GENERATIONS, population=POPULATION)
        live_rows: dict[int, dict[int, int]] = {}
        evaluate_live = live_evaluator(point.id, base, health, live_rows, run_id, problems)
        batches = 0
        batch = search.next_batch()
        while batch:
            t_batch = time.perf_counter()
            pairs = evaluate_live(batch)
            for ind, (_, rec) in zip(batch, pairs):
                ind["live"] = rec
            batches += 1
            best = max((v["fitness"] or 0 for v, _ in pairs), default=0)
            print(json.dumps({"batch": batches, "kind": batch[0]["kind"], "generation": batch[0]["generation"], "n": len(batch),
                              "viable": sum(1 for v, _ in pairs if v["valid"]), "best_fitness": best,
                              "ms": _ms(time.perf_counter() - t_batch)}), flush=True)
            batch = search.next_batch([v for v, _ in pairs])      # records the verdicts and hands back the next batch
        summary = search.summary()
        inds = search.individuals
        if summary["evaluated"] != {"evolved": GENERATIONS * POPULATION, "baseline": GENERATIONS * POPULATION}:
            problems.append(f"evaluation budget not as designed: {summary['evaluated']}")
        if not all(x["live"].get("matches_oracle") for x in inds):
            problems.append("a live individual disagrees with the oracle")
        if not all(x["live"].get("digest_ok", True) for x in inds):
            problems.append("a viable live ledger differs from the oracle's ledger")
        if not all(x["live"].get("inherited") for x in inds):
            problems.append("an organism did not inherit the ancestor process")
        if summary["champion"] is None:
            problems.append("no viable champion")
        ready = [x["live"]["ready_ms"] for x in inds if x["live"].get("ready_ms") is not None]
        summary.update({
            "fitness_by_generation": [g["best_fitness"] for g in summary["per_generation"]],
            "improvement_vs_first_generation": (summary["champion"]["fitness"] - summary["per_generation"][0]["best_fitness"]) if summary["champion"] else None,
            "evolved_beats_random": (summary["champion"]["fitness"] > summary["random_search_best"]["fitness"]) if summary["champion"] and summary["random_search_best"] else None,
            "crossover_births": sum(1 for x in inds if x["kind"] == "child"),
            "delta_composed_cells": sum((x["live"].get("merge") or {}).get("delta-compose", 0) for x in inds),
            "organism_ready_ms": stats(ready), "organisms": len(inds),
        })
        evidence["individuals"] = list(inds)
        evidence["summary"] = summary
        evidence["ok"] = not problems
        evidence["problems"] = problems
    except Exception as exc:  # noqa: BLE001 - the evidence must still be written and the lab cleaned
        problems.append(f"{type(exc).__name__}: {exc}")
        evidence["ok"] = False
        evidence["problems"] = problems
    finally:
        try:
            evidence["teardown"] = m.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        if evidence["teardown"].get("errors"):
            problems.append(f"teardown: {evidence['teardown']['errors']}")
        try:
            evidence["inventory_after"] = m.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        m.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        out = ROOT / "evidence"
        out.mkdir(parents=True, exist_ok=True)
        (out / "evolve_genetic_demo.json").write_text(json.dumps(evidence, indent=2) + "\n")
        s = evidence.get("summary", {})
        print(json.dumps({
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "champion": s.get("champion"), "random_search_best": s.get("random_search_best"),
            "evolved_beats_random": s.get("evolved_beats_random"), "fitness_by_generation": s.get("fitness_by_generation"),
            "lethal": s.get("lethal"), "viable": s.get("viable"), "crossover_births": s.get("crossover_births"),
            "delta_composed_cells": s.get("delta_composed_cells"), "organism_ready_ms": s.get("organism_ready_ms"),
            "offline_sweep": evidence.get("offline_sweep"), "elapsed_ms": evidence.get("elapsed_ms"),
            "teardown": evidence.get("teardown"), "inventory_after": evidence.get("inventory_after"),
        }, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
