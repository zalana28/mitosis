"""Real-workload demo: fork a warm VM holding an open in-memory SQLite database.

Four clones inherit an open SQLite connection (real B-tree pages in process
memory) through one Virtax Point. Each clone executes real ACID transactions
(`BEGIN IMMEDIATE` ... `COMMIT`) of 8 transfers inside its own disjoint
64-account partition and returns a deterministic partition digest + conserved
total. The controller recomputes every answer from the public rule, and the
independent verifier repeats the same oracle offline.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis import Mitosis  # noqa: E402

SEED = "MITOSIS/SQLITE/v1"
ACCOUNTS = 4096
PARTITION = 64
TRANSFERS = 8
MAX_ITEMS = ACCOUNTS // PARTITION
TOTAL_INITIAL = sum(100_000 + (i * 37) % 1000 for i in range(ACCOUNTS))
ITEMS = list(range(12))


def oracle_item(item: int) -> dict:
    part = int(item) % MAX_ITEMS
    base = part * PARTITION
    balances = {i: 100_000 + (i * 37) % 1000 for i in range(base, base + PARTITION)}
    for k in range(TRANSFERS):
        h = hashlib.sha256(f"{SEED}/transfer/{item}/{k}".encode()).digest()
        src = base + int.from_bytes(h[0:4], "big") % PARTITION
        dst = base + int.from_bytes(h[4:8], "big") % PARTITION
        if src == dst:
            dst = base + ((dst - base + 1) % PARTITION)
        amount = 1 + int.from_bytes(h[8:12], "big") % 500
        balances[src] -= amount
        balances[dst] += amount
    rows = sorted(balances.items())
    digest = hashlib.sha256("".join(f"{i}:{b}\n" for i, b in rows).encode()).hexdigest()
    return {
        "item": int(item),
        "partition": base,
        "transfers": TRANSFERS,
        "partition_sum": sum(b for _, b in rows),
        "total_sum": TOTAL_INITIAL,
        "digest": digest,
    }


def main() -> int:
    started = time.perf_counter()
    problems: list[str] = []
    evidence: dict = {
        "kind": "sqlite_demo",
        "started_unix": time.time(),
        "state": {
            "engine": "Python stdlib sqlite3 (in-memory ACID database)",
            "accounts": ACCOUNTS,
            "partition_accounts": PARTITION,
            "transfers_per_item": TRANSFERS,
            "items": len(ITEMS),
            "initial_total": TOTAL_INITIAL,
        },
        "oracle": {str(i): oracle_item(i) for i in ITEMS},
    }
    m = Mitosis(name="sqlite")
    try:
        warm = m.provision_warm(ROOT / "demo" / "sqlite_job.py", name="sqlite-demo")
        evidence["warm"] = {
            "machine_id": warm["machine_id"],
            "address": warm["address"],
            "boot_ms": warm["boot_ms"],
            "total_ms": warm["total_ms"],
            "health": warm["health"],
        }
        h = warm["health"]
        if h.get("accounts") != ACCOUNTS or h.get("total_balance") != TOTAL_INITIAL:
            problems.append(f"warm DB health mismatch: {h}")
        if not h.get("sqlite_version") or h.get("warm_key_on_disk") is not False:
            problems.append(f"warm DB metadata bad: {h}")

        run = m.forkmap(ITEMS, workers=4, verify=oracle_item, run_name="sqlite-demo")
        evidence["run"] = run
        evidence["state"]["sqlite_version"] = h.get("sqlite_version")
        evidence["state"]["warm_db_pages"] = h.get("db_pages")

        ver = run.get("verification") or {}
        if not ver.get("ok") or ver.get("checked") != len(ITEMS) or ver.get("failed") != 0:
            problems.append(f"oracle verification failed: {ver}")
        proof = run.get("proof") or {}
        for key in ("markers_match", "boot_nonces_match", "warm_key_absent", "descendant_points", "all_workers_ok"):
            if proof.get(key) is not True:
                problems.append(f"proof.{key} != true")
        if len(proof.get("descendants", [])) != 4:
            problems.append(f"expected 4 descendant Points, got {len(proof.get('descendants', []))}")
        for worker in run.get("per_worker", []):
            if worker.get("error"):
                problems.append(f"worker {worker.get('worker')} error: {worker.get('error')}")
            health = worker.get("health") or {}
            if health.get("accounts") != ACCOUNTS or health.get("total_balance") != TOTAL_INITIAL:
                problems.append(f"worker {worker.get('worker')} health mismatch: {health}")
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
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    out = ROOT / "evidence" / "sqlite_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "warm_health": evidence.get("warm", {}).get("health"),
        "verification": evidence.get("run", {}).get("verification"),
        "proof": evidence.get("run", {}).get("proof"),
        "timings": evidence.get("run", {}).get("timings"),
        "wall_ms": evidence.get("run", {}).get("wall_ms"),
        "teardown": evidence.get("teardown"),
        "elapsed_ms": evidence.get("elapsed_ms"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
