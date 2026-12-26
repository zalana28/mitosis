"""WHAT-IF SQLITE: fork one real SQLite DB into four counterfactual worlds.

Each world executes a different real transaction plan; the controller scores
each final database (balance of fee account 0), picks the winner, promotes its
descendant Point to canonical V1 and probes it from a fresh fork. All four
worlds remain as independent Points.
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
PLANS = {
    "P1": [
        {"id": "P1-1", "transfers": [[1, 2, 1000], [1, 0, 11]]},
        {"id": "P1-2", "transfers": [[3, 4, 800], [3, 0, 9]]},
        {"id": "P1-3", "transfers": [[5, 6, 600], [5, 0, 7]]},
    ],
    "P2": [
        {"id": "P2-1", "transfers": [[1, 7, 1200], [1, 0, 21]]},
        {"id": "P2-2", "transfers": [[2, 8, 900], [2, 0, 16]]},
        {"id": "P2-3", "transfers": [[3, 9, 1500], [3, 0, 25]]},
        {"id": "P2-4", "transfers": [[4, 10, 700], [4, 0, 12]]},
    ],
    "P3": [
        {"id": "P3-1", "transfers": [[1, 11, 2000], [1, 0, 31]]},
        {"id": "P3-2", "transfers": [[2, 12, 1800], [2, 0, 29]]},
        {"id": "P3-3", "transfers": [[3, 13, 1600], [3, 0, 27]]},
    ],
    "P4": [
        {"id": "P4-1", "transfers": [[1, 14, 500], [1, 0, 5]]},
        {"id": "P4-2", "transfers": [[2, 15, 400], [2, 0, 4]]},
    ],
}
LEDGER_DIR = ROOT / "evidence" / "whatif_ledger"


def initial_balances() -> dict[int, int]:
    return {i: 100_000 + (i * 37) % 1000 for i in range(ACCOUNTS)}


def digest(bal: dict[int, int]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()


def apply_plan(init: dict[int, int], txns: list[dict]) -> tuple[dict[int, int], dict[str, dict[str, list[int]]]]:
    cur = dict(init)
    changes = {}
    for txn in txns:
        before = dict(cur)
        for src, dst, amount in txn["transfers"]:
            cur[src] -= amount
            cur[dst] += amount
        touched = {i for tr in txn["transfers"] for i in tr[:2]}
        changes[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
    return cur, changes


def oracle_for(plan_id: str) -> dict:
    init = initial_balances()
    final, changes = apply_plan(init, PLANS[plan_id])
    return {"plan": plan_id, "digest": digest(final), "total": sum(final.values()), "score": final[0], "changes": changes}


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
    oracles = {pid: oracle_for(pid) for pid in PLANS}
    scores = {pid: oracles[pid]["score"] for pid in PLANS}
    if len(set(scores.values())) != len(scores):
        problems.append(f"plan scores not unique: {scores}")
    winner = max(scores, key=lambda pid: (scores[pid], pid))
    ranking = sorted(PLANS, key=lambda pid: (-scores[pid], pid))
    evidence: dict = {
        "kind": "whatif_sqlite_demo",
        "started_unix": time.time(),
        "state": {"engine": "Python stdlib sqlite3 (in-memory ACID database)",
                  "accounts": ACCOUNTS, "initial_total": total0,
                  "oracle": oracles},
        "plans": PLANS,
        "winner": winner,
        "ranking": ranking,
        "score_metric": "balance of fee account 0 after real SQLite transactions",
    }
    if LEDGER_DIR.exists():
        shutil.rmtree(LEDGER_DIR)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    m = Mitosis(name="whatif")
    try:
        warm = m.provision_warm(ROOT / "demo" / "whatif_sqlite_job.py", name="whatif-warm")
        wh = warm["health"]
        evidence["warm"] = {"machine_id": warm["machine_id"], "address": warm["address"], "boot_ms": warm["boot_ms"],
                            "total_ms": warm["total_ms"], "health": wh}
        if wh.get("accounts") != ACCOUNTS or wh.get("total_balance") != total0:
            problems.append(f"warm health mismatch: {wh}")
        if wh.get("balance_0") != init[0] or wh.get("warm_key_on_disk") is not False or not wh.get("sqlite_version"):
            problems.append(f"warm metadata bad: {wh}")
        evidence["state"]["sqlite_version"] = wh.get("sqlite_version")
        client = m.client
        lv0 = labels_for(run_id, "v0")
        v0 = client.machine.capture(warm["machine_id"], name="whatif-v0", labels=lv0, wait=True)

        def run_plan(plan_id: str) -> dict:
            labels = labels_for(run_id, f"plan-{plan_id}")
            fork = fork_from_point(client, v0.id, f"whatif-{plan_id}", labels)
            try:
                rec = run_cmd(fork, {"op": "apply", "txns": PLANS[plan_id]})
                point = client.machine.capture(fork["machine_id"], name=f"whatif-{plan_id}-desc", labels=labels, wait=True)
                expected = oracles[plan_id]
                val = rec["value"]
                ok = val.get("digest") == expected["digest"] and val.get("total") == total0 and val.get("score") == expected["score"]
                txns_ok = all(t.get("changes") == expected["changes"].get(t.get("id")) for t in val.get("txns", []))
                return {"plan": plan_id, "ready_ms": fork["ready_ms"], "run_ms": rec["run_ms"],
                        "value": val, "point": point.id, "point_capture_ms": None,
                        "marker": rec.get("marker"), "boot_nonce": rec.get("boot_nonce"),
                        "marker_ok": rec.get("marker") == wh.get("memory_marker") and rec.get("boot_nonce") == wh.get("boot_nonce"),
                        "oracle_ok": ok, "txns_ok": txns_ok}
            finally:
                cleanup_fork(client, fork)
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=len(PLANS)) as pool:
            branches = list(pool.map(run_plan, PLANS))
        branch_wall = _ms(time.perf_counter() - t0)
        evidence["branches"] = {b["plan"]: b for b in branches}
        evidence["branches_wall_ms"] = branch_wall
        for b in branches:
            if not (b["oracle_ok"] and b["txns_ok"] and b["marker_ok"]):
                problems.append(f"plan {b['plan']} failed: oracle={b['oracle_ok']} txns={b['txns_ok']} marker={b['marker_ok']}")
        win = evidence["branches"][winner]
        evidence["winner_point"] = win["point"]
        evidence["winner_score"] = win["value"]["score"]

        # Promote winner: fork fresh VM from the winner descendant Point and re-read the DB.
        labels_probe = labels_for(run_id, "probe-winner")
        probe_fork = fork_from_point(client, win["point"], "whatif-probe-winner", labels_probe)
        try:
            probe = run_cmd(probe_fork, {"op": "state"})
            pv = probe["value"]
            evidence["probe"] = {
                "point": win["point"], "ready_ms": probe_fork["ready_ms"], "state": pv,
                "digest_ok": pv.get("digest") == oracles[winner]["digest"],
                "total_ok": pv.get("total") == total0,
                "score_ok": pv.get("score") == oracles[winner]["score"],
                "marker_ok": probe.get("marker") == wh.get("memory_marker") and probe.get("boot_nonce") == wh.get("boot_nonce"),
            }
            if not (evidence["probe"]["digest_ok"] and evidence["probe"]["total_ok"] and evidence["probe"]["score_ok"] and evidence["probe"]["marker_ok"]):
                problems.append(f"winner probe failed: {evidence['probe']}")
        finally:
            cleanup_fork(client, probe_fork)

        ledger = {
            "head": 1,
            "versions": {
                "0": {"version": 0, "parents": [], "node": {"sqlite": {"point_id": v0.id, "digest": digest(init)}}, "total": total0, "protocol": "whatif-sqlite"},
                "1": {"version": 1, "parents": [0], "node": {"sqlite": {"point_id": win["point"], "digest": oracles[winner]["digest"]}}, "total": total0, "protocol": "whatif-sqlite", "selected_plan": winner, "candidates": ranking},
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
        out = ROOT / "evidence" / "whatif_sqlite_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        summary = {
            "ok": evidence.get("ok"), "problems": evidence.get("problems"), "ranking": ranking,
            "scores": scores, "winner": winner,
            "branches": {pid: {k: evidence["branches"][pid].get(k) for k in ("ready_ms", "run_ms", "point", "oracle_ok", "txns_ok", "marker_ok")} | {"score": evidence["branches"][pid]["value"].get("score")} for pid in PLANS} if evidence.get("branches") else None,
            "branches_wall_ms": evidence.get("branches_wall_ms"),
            "probe": {k: evidence.get("probe", {}).get(k) for k in ("digest_ok", "total_ok", "score_ok", "marker_ok")},
            "winner_point": evidence.get("winner_point"),
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
        }
        print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
