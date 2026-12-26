"""WHAT-IF EVOLUTION: two generations of counterfactual SQLite worlds.

Generation 1 forks V0 into 4 real SQLite plans P1-P4; winner P3 becomes V1.
Generation 2 forks V1 into 4 new plans Q1-Q4; winner Q3 becomes V2. Every
candidate is a real ACID SQLite run and remains as a descendant Point; each
winner is re-probed from a fresh fork. Controller oracle is independent.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import secrets
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import virtax  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms, _post_json, machine_address, wait_health  # noqa: E402

ACCOUNTS = 1024
ROUND1 = {
    "P1": [{"id": "P1-1", "transfers": [[1, 2, 1000], [1, 0, 11]]},
           {"id": "P1-2", "transfers": [[3, 4, 800], [3, 0, 9]]},
           {"id": "P1-3", "transfers": [[5, 6, 600], [5, 0, 7]]}],
    "P2": [{"id": "P2-1", "transfers": [[1, 7, 1200], [1, 0, 21]]},
           {"id": "P2-2", "transfers": [[2, 8, 900], [2, 0, 16]]},
           {"id": "P2-3", "transfers": [[3, 9, 1500], [3, 0, 25]]},
           {"id": "P2-4", "transfers": [[4, 10, 700], [4, 0, 12]]}],
    "P3": [{"id": "P3-1", "transfers": [[1, 11, 2000], [1, 0, 31]]},
           {"id": "P3-2", "transfers": [[2, 12, 1800], [2, 0, 29]]},
           {"id": "P3-3", "transfers": [[3, 13, 1600], [3, 0, 27]]}],
    "P4": [{"id": "P4-1", "transfers": [[1, 14, 500], [1, 0, 5]]},
           {"id": "P4-2", "transfers": [[2, 15, 400], [2, 0, 4]]}],
}
ROUND2 = {
    "Q1": [{"id": "Q1-1", "transfers": [[20, 21, 1000], [20, 0, 13]]},
           {"id": "Q1-2", "transfers": [[22, 23, 500], [22, 0, 8]]}],
    "Q2": [{"id": "Q2-1", "transfers": [[24, 25, 1200], [24, 0, 34]]},
           {"id": "Q2-2", "transfers": [[26, 27, 700], [26, 0, 19]]},
           {"id": "Q2-3", "transfers": [[28, 29, 600], [28, 0, 12]]}],
    "Q3": [{"id": "Q3-1", "transfers": [[30, 31, 900], [30, 0, 41]]},
           {"id": "Q3-2", "transfers": [[32, 33, 800], [32, 0, 39]]}],
    "Q4": [{"id": "Q4-1", "transfers": [[34, 35, 400], [34, 0, 7]]}],
}
LEDGER_DIR = ROOT / "evidence" / "whatif_evolution_ledger"


def initial_balances() -> dict[int, int]:
    return {i: 100_000 + (i * 37) % 1000 for i in range(ACCOUNTS)}


def digest(bal: dict[int, int]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()


def apply_plan(bal: dict[int, int], txns: list[dict]) -> tuple[dict[int, int], dict[str, dict[str, list[int]]]]:
    cur = dict(bal)
    changes = {}
    for txn in txns:
        before = dict(cur)
        for src, dst, amount in txn["transfers"]:
            cur[src] -= amount
            cur[dst] += amount
        touched = {i for tr in txn["transfers"] for i in tr[:2]}
        changes[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
    return cur, changes


def oracles_for(start: dict[int, int], plans: dict) -> dict:
    out = {}
    for pid, txns in plans.items():
        final, changes = apply_plan(start, txns)
        out[pid] = {"plan": pid, "digest": digest(final), "total": sum(final.values()),
                    "score": final[0], "changes": changes, "final": final}
    return out


def labels_for(run_id: str, role: str) -> dict[str, str]:
    return {"app": "mitosis", "mitosis.role": role, "mitosis.run": run_id}


def fork_from_point(client, point_id: str, name: str, labels: dict) -> dict:
    started = time.perf_counter()
    network = client.network.create(name=f"{name}-net", labels=labels)
    machine_id = None
    try:
        start = client.image.point(point_id)
        clone = client.machine.create(start, name=name, devices=[virtax.NetDevice(network=network.id, name="main")], labels=labels)
        machine_id = clone.id
        placed = client.machine.until(clone, "running")
        address = machine_address(placed)
        health = wait_health(address, 8000, timeout=60.0)
        return {"network": network, "machine_id": machine_id, "address": address, "health": health,
                "ready_ms": _ms(time.perf_counter() - started)}
    except Exception:
        try:
            if machine_id:
                client.machine.stop(machine_id, force=True, wait=True)
                client.machine.remove(machine_id, disks="all")
        except Exception:  # noqa: BLE001
            pass
        try:
            client.network.remove(network)
        except Exception:  # noqa: BLE001
            pass
        raise


def cleanup_fork(client, fork: dict) -> dict:
    t = time.perf_counter()
    errors = []
    try:
        client.machine.stop(fork["machine_id"], force=True, wait=True)
        client.machine.remove(fork["machine_id"], disks="all")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"machine: {exc}")
    try:
        client.network.remove(fork["network"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"network: {exc}")
    return {"cleanup_ms": _ms(time.perf_counter() - t), "errors": errors}


def run_cmd(fork: dict, cmd: dict) -> dict:
    t = time.perf_counter()
    resp = _post_json(fork["address"], 8000, "/run", {"work": [{"index": 0, "item": cmd}]})
    value = resp["results"][0]["value"]
    return {"value": value, "run_ms": _ms(time.perf_counter() - t), "response_ms": resp["ms"],
            "marker": resp.get("marker"), "boot_nonce": resp.get("boot_nonce")}


def main() -> int:
    started = time.perf_counter()
    problems: list[str] = []
    run_id = secrets.token_hex(4)
    init = initial_balances()
    total0 = sum(init.values())
    o1 = oracles_for(init, ROUND1)
    win1 = max(ROUND1, key=lambda p: (o1[p]["score"], p))
    rank1 = sorted(ROUND1, key=lambda p: (-o1[p]["score"], p))
    v1_balances = o1[win1]["final"]
    o2 = oracles_for(v1_balances, ROUND2)
    win2 = max(ROUND2, key=lambda p: (o2[p]["score"], p))
    rank2 = sorted(ROUND2, key=lambda p: (-o2[p]["score"], p))
    v2_balances = o2[win2]["final"]
    evidence: dict = {
        "kind": "whatif_evolution_demo",
        "started_unix": time.time(),
        "state": {"engine": "Python stdlib sqlite3 (in-memory ACID database)", "accounts": ACCOUNTS,
                  "initial_total": total0, "initial_digest": digest(init),
                  "oracle": {"round1": {k: {x: v[x] for x in ("plan", "digest", "total", "score", "changes")} for k, v in o1.items()},
                             "round2": {k: {x: v[x] for x in ("plan", "digest", "total", "score", "changes")} for k, v in o2.items()}},
                  "v1_digest": digest(v1_balances), "v2_digest": digest(v2_balances),
                  "v1_total": sum(v1_balances.values()), "v2_total": sum(v2_balances.values())},
        "round1": {"plans": ROUND1, "winner": win1, "ranking": rank1, "scores": {k: o1[k]["score"] for k in ROUND1}},
        "round2": {"plans": ROUND2, "winner": win2, "ranking": rank2, "scores": {k: o2[k]["score"] for k in ROUND2}},
        "score_metric": "balance of fee account 0 after real SQLite transactions",
    }
    if LEDGER_DIR.exists():
        shutil.rmtree(LEDGER_DIR)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    m = Mitosis(name="evolve")
    try:
        warm = m.provision_warm(ROOT / "demo" / "whatif_sqlite_job.py", name="evolve-warm")
        wh = warm["health"]
        evidence["warm"] = {"machine_id": warm["machine_id"], "address": warm["address"], "boot_ms": warm["boot_ms"],
                            "total_ms": warm["total_ms"], "health": wh}
        if wh.get("accounts") != ACCOUNTS or wh.get("total_balance") != total0 or wh.get("balance_0") != init[0]:
            problems.append(f"warm health mismatch: {wh}")
        if wh.get("warm_key_on_disk") is not False or not wh.get("sqlite_version"):
            problems.append(f"warm metadata bad: {wh}")
        evidence["state"]["sqlite_version"] = wh.get("sqlite_version")
        client = m.client
        v0 = client.machine.capture(warm["machine_id"], name="evolve-v0", labels=labels_for(run_id, "v0"), wait=True)

        def run_round(gen: str, points: dict, plans: dict, oracle: dict, result_key: str) -> tuple[dict, dict, dict]:
            def run_plan(plan_id: str) -> dict:
                labels = labels_for(run_id, f"{gen}-{plan_id}")
                fork = fork_from_point(client, points, f"evolve-{gen}-{plan_id}", labels)
                try:
                    rec = run_cmd(fork, {"op": "apply", "txns": plans[plan_id]})
                    point = client.machine.capture(fork["machine_id"], name=f"evolve-{gen}-{plan_id}-desc", labels=labels, wait=True)
                    expected = oracle[plan_id]
                    val = rec["value"]
                    ok = (val.get("digest") == expected["digest"] and val.get("total") == expected["total"] and val.get("score") == expected["score"])
                    txns_ok = all(t.get("changes") == expected["changes"].get(t.get("id")) for t in val.get("txns", []))
                    return {"plan": plan_id, "ready_ms": fork["ready_ms"], "run_ms": rec["run_ms"], "value": val,
                            "point": point.id, "marker": rec.get("marker"), "boot_nonce": rec.get("boot_nonce"),
                            "marker_ok": rec.get("marker") == wh.get("memory_marker") and rec.get("boot_nonce") == wh.get("boot_nonce"),
                            "oracle_ok": ok, "txns_ok": txns_ok}
                finally:
                    cleanup_fork(client, fork)
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=len(plans)) as pool:
                branches = list(pool.map(run_plan, plans))
            wall = _ms(time.perf_counter() - t0)
            out = {b["plan"]: b for b in branches}
            for b in branches:
                if not (b["oracle_ok"] and b["txns_ok"] and b["marker_ok"]):
                    problems.append(f"{gen} plan {b['plan']} failed: oracle={b['oracle_ok']} txns={b['txns_ok']} marker={b['marker_ok']}")
            for pid, o in oracle.items():
                if out[pid]["value"].get("digest") != o["digest"] or out[pid]["value"].get("score") != o["score"]:
                    problems.append(f"{gen} plan {pid} result mismatch")
            return out, wall, out

        r1, r1_wall, _ = run_round("r1", v0.id, ROUND1, o1, "round1")
        evidence["r1_branches"] = r1
        evidence["r1_wall_ms"] = r1_wall
        if r1[win1]["value"]["digest"] != digest(v1_balances) or r1[win1]["value"]["score"] != o1[win1]["score"]:
            problems.append("round1 winner mismatch")
        v1_point = r1[win1]["point"]
        evidence["v1_point"] = v1_point

        r2, r2_wall, _ = run_round("r2", v1_point, ROUND2, o2, "round2")
        evidence["r2_branches"] = r2
        evidence["r2_wall_ms"] = r2_wall
        if r2[win2]["value"]["digest"] != digest(v2_balances) or r2[win2]["value"]["score"] != o2[win2]["score"]:
            problems.append("round2 winner mismatch")
        v2_point = r2[win2]["point"]
        evidence["v2_point"] = v2_point

        # Probe winner of generation 2 from a fresh fork.
        probe_labels = labels_for(run_id, "probe-v2")
        probe_fork = fork_from_point(client, v2_point, "evolve-probe-v2", probe_labels)
        try:
            probe = run_cmd(probe_fork, {"op": "state"})
            pv = probe["value"]
            evidence["probe"] = {"point": v2_point, "ready_ms": probe_fork["ready_ms"], "state": pv,
                                 "digest_ok": pv.get("digest") == digest(v2_balances),
                                 "total_ok": pv.get("total") == total0,
                                 "score_ok": pv.get("score") == o2[win2]["score"],
                                 "marker_ok": probe.get("marker") == wh.get("memory_marker") and probe.get("boot_nonce") == wh.get("boot_nonce")}
            if not all(evidence["probe"][k] for k in ("digest_ok", "total_ok", "score_ok", "marker_ok")):
                problems.append(f"V2 probe failed: {evidence['probe']}")
        finally:
            cleanup_fork(client, probe_fork)

        ledger = {
            "head": 2,
            "versions": {
                "0": {"version": 0, "parents": [], "node": {"sqlite": {"point_id": v0.id, "digest": digest(init)}}, "total": total0, "protocol": "whatif-evolution"},
                "1": {"version": 1, "parents": [0], "node": {"sqlite": {"point_id": v1_point, "digest": digest(v1_balances)}}, "total": sum(v1_balances.values()), "protocol": "whatif-evolution", "generation": 1, "selected_plan": win1, "candidates": rank1},
                "2": {"version": 2, "parents": [1], "node": {"sqlite": {"point_id": v2_point, "digest": digest(v2_balances)}}, "total": sum(v2_balances.values()), "protocol": "whatif-evolution", "generation": 2, "selected_plan": win2, "candidates": rank2},
            },
        }
        (LEDGER_DIR / "versions.json").write_text(json.dumps(ledger, indent=2) + "\n")
        evidence["ledger"] = ledger
        evidence["ok"] = not problems
        evidence["problems"] = problems
    finally:
        try:
            evidence["teardown"] = m.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        try:
            evidence["inventory_after"] = m.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        m.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        out = ROOT / "evidence" / "whatif_evolution_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        summary = {
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "round1": {"winner": win1, "scores": evidence["round1"]["scores"], "ranking": rank1, "wall_ms": evidence.get("r1_wall_ms")},
            "round2": {"winner": win2, "scores": evidence["round2"]["scores"], "ranking": rank2, "wall_ms": evidence.get("r2_wall_ms")},
            "v1_point": v1_point, "v2_point": v2_point,
            "probe": {k: evidence.get("probe", {}).get(k) for k in ("digest_ok", "total_ok", "score_ok", "marker_ok")},
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
        }
        print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
