"""FORKBANK SQL live proof: typed SQL DML over fork-merge cells + SQL DQL + time travel."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("SYNGAMY_CELLS", "512")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import ledger_job as job  # noqa: E402
from mitosis.forkbank import ForkBankSQL, parse_transaction  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")
LEDGER_DIR = ROOT / "evidence" / "sql_ledger"
SQL = {
    "tx-1": "BEGIN; UPDATE accounts SET balance = balance - 500 WHERE node = 'a' AND id = 1; UPDATE accounts SET balance = balance + 500 WHERE node = 'b' AND id = 2; COMMIT;",
    "tx-2": "BEGIN; UPDATE accounts SET balance = balance - 300 WHERE node = 'a' AND id = 1; UPDATE accounts SET balance = balance + 300 WHERE node = 'b' AND id = 3; COMMIT;",
    "tx-3": "BEGIN; UPDATE accounts SET balance = balance - 700 WHERE node = 'a' AND id = 4; UPDATE accounts SET balance = balance + 700 WHERE node = 'b' AND id = 5; COMMIT;",
}


def balance_at(order: list[str], node: str, cell: int) -> int:
    v = job.initial_balance(cell)
    for tid in order:
        for n, c, d in parse_transaction(SQL[tid]):
            if n == node and c == cell:
                v = (v + d) & ((1 << 64) - 1)
    return v


def build_arena(node: str, order: list[str]) -> tuple[bytearray, int]:
    arena = bytearray(job.CELLS * job.CELL_BYTES)
    for i in range(job.CELLS):
        arena[i * job.CELL_BYTES:(i + 1) * job.CELL_BYTES] = job.initial_cell(i)
    for tid in order:
        for n, c, d in parse_transaction(SQL[tid]):
            if n == node:
                off = c * job.CELL_BYTES
                before = struct.unpack_from("<Q", arena, off)[0]
                struct.pack_into("<Q", arena, off, (before + d) & ((1 << 64) - 1))
    total = sum(struct.unpack_from("<Q", arena, i * job.CELL_BYTES)[0] for i in range(job.CELLS))
    return arena, total


def main() -> int:
    started = time.perf_counter()
    orders = {0: [], 1: ["tx-1", "tx-3"], 2: ["tx-1", "tx-3", "tx-2"]}
    oracle, totals = {}, {}
    for v, order in orders.items():
        oracle[f"v{v}"] = {}
        totals[f"v{v}"] = {}
        for n in NODES:
            arena, total = build_arena(n, order)
            oracle[f"v{v}"][n] = hashlib.sha256(arena).hexdigest()
            totals[f"v{v}"][n] = total
    problems: list[str] = []
    evidence: dict = {"kind": "sql_demo", "started_unix": time.time(), "nodes": list(NODES), "sql": SQL, "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "oracle_digests": oracle, "oracle_totals": totals}, "queries": {}, "versions": []}
    if LEDGER_DIR.exists():
        for old in LEDGER_DIR.iterdir():
            if old.is_file():
                old.unlink()
    p = Plasmogamy(name="sql")
    try:
        state0 = p.provision_cluster(str(ROOT / "demo" / "ledger_job.py"), nodes=NODES, env={"SYNGAMY_CELLS": str(job.CELLS), "SYNGAMY_CELL_BYTES": str(job.CELL_BYTES)})
        state0.pop("_wall_ms", None)
        v0 = p.capture_state(0); v0.pop("capture_wall_ms", None)
        for n in NODES:
            if v0[n]["digest"] != oracle["v0"][n]:
                problems.append(f"V0 digest {n} mismatch")
        k = Karyogamy(p, LEDGER_DIR)
        k.bootstrap(v0, 0)
        bank = ForkBankSQL(p, cells=job.CELLS, cell_bytes=job.CELL_BYTES)
        evidence["warm"] = {n: {"machine_id": p.warms[n]["machine_id"], "marker": p.markers[n], "boot_nonce": p.nonces[n]} for n in NODES}

        def run_sql(base_state, order_before, tid):
            run = bank.run_transaction(base_state, tid, SQL[tid])
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error"):
                    problems.append(f"{tid}/{n}: {rec['error']}"); continue
                if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True or rec.get("warm_key_absent") is not True:
                    problems.append(f"{tid}/{n}: inheritance bad")
                expected = sorted(c for nn, c, _ in parse_transaction(SQL[tid]) if nn == n)
                if sorted(rec.get("changed_cells", [])) != expected:
                    problems.append(f"{tid}/{n}: changed {rec.get('changed_cells')} != {expected}")
                for got in rec.get("adds_result", []):
                    exp = balance_at(order_before, n, got["cell"])
                    if got["before"] != exp or got["after"] != (exp + got["delta"]) & ((1 << 64) - 1):
                        problems.append(f"{tid}/{n}/{got['cell']}: adds mismatch")
            return run

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {tid: pool.submit(run_sql, v0, [], tid) for tid in SQL}
            runs = {tid: f.result() for tid, f in futs.items()}
        evidence["parallel_sql_wall_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        evidence["apply"] = {tid: {"wall_ms": r["wall_ms"], "nodes": {n: {"changed_cells": rec["changed_cells"], "adds_result": rec.get("adds_result", []), "reads": rec.get("reads", []), "bytes_sent": rec.get("bytes_sent"), "ready_ms": rec.get("ready_ms"), "apply_ms": rec.get("apply_ms")} for n, rec in r["nodes"].items()}} for tid, r in runs.items()}

        committed_writes = {n: set() for n in NODES}
        committed, conflicts = [], []
        batch = {n: [] for n in NODES}
        for tid in ("tx-1", "tx-2", "tx-3"):
            updates = parse_transaction(SQL[tid])
            hit = []
            for n in NODES:
                w = {c for nn, c, _ in updates if nn == n}
                rds = {c for nn, c, _ in updates if nn == n}
                if w & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(w & committed_writes[n]), "kind": "write-write"})
                if rds & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(rds & committed_writes[n]), "kind": "read-write"})
            if hit:
                conflicts.append({"txn": tid, "reasons": hit}); continue
            committed.append(tid)
            for n in NODES:
                committed_writes[n] |= {c for nn, c, _ in updates if nn == n}
                batch[n].extend(runs[tid]["nodes"][n]["changed"])
        v1_res = k.commit(0, batch, version=1, expect=oracle["v1"])
        v1 = k.state_of(1)
        if v1_res.get("outcome") != "committed":
            problems.append(f"V1 commit {v1_res.get('outcome')}")
        for n in NODES:
            if v1[n]["digest"] != oracle["v1"][n]:
                problems.append(f"V1 digest {n} mismatch")
        evidence["v1"] = {"committed": committed, "outcome": v1_res.get("outcome"), "points": {n: v1[n]["point_id"] for n in NODES}}
        evidence["versions"].append({"version": 1, "nodes": {n: {"point_id": v1[n]["point_id"], "digest": v1[n]["digest"]} for n in NODES}})
        evidence["conflicts"] = conflicts

        latest, latest_order = v1, orders[1]
        retries = []
        for idx, conflict in enumerate(conflicts, start=1):
            tid = conflict["txn"]
            run = run_sql(latest, latest_order, tid)
            patches = {n: run["nodes"][n]["changed"] for n in NODES}
            version = 1 + idx
            merged = k.commit(1 + idx - 1, patches, version=version, expect=oracle[f"v{version}"])
            new_state = k.state_of(version)
            if merged.get("outcome") != "committed":
                problems.append(f"V{version} commit {merged.get('outcome')}")
            for n in NODES:
                if new_state[n]["digest"] != oracle[f"v{version}"][n]:
                    problems.append(f"V{version} digest {n} mismatch")
            retries.append({"txn": tid, "conflict": conflict, "apply": {n: {"changed_cells": run["nodes"][n]["changed_cells"], "adds_result": run["nodes"][n].get("adds_result", []), "bytes_sent": run["nodes"][n].get("bytes_sent")} for n in NODES}, "outcome": merged.get("outcome")})
            evidence["versions"].append({"version": version, "nodes": {n: {"point_id": new_state[n]["point_id"], "digest": new_state[n]["digest"]} for n in NODES}})
            latest, latest_order = new_state, orders[version]
        evidence["retries"] = retries

        # SQL DQL on final state + time travel on V1.
        q_a1 = bank.query(latest, "SELECT balance FROM accounts WHERE node = 'a' AND id = 1")
        q_b2 = bank.query(latest, "SELECT balance FROM accounts WHERE node = 'b' AND id = 2")
        q_sum = bank.query(latest, "SELECT SUM(balance) AS total FROM accounts")
        q_v1_a1 = bank.query(v1, "SELECT balance FROM accounts WHERE node = 'a' AND id = 1")
        evidence["queries"] = {"final_a1": q_a1, "final_b2": q_b2, "final_sum": q_sum, "v1_a1_time_travel": q_v1_a1}
        expected_a1 = balance_at(orders[2], "a", 1)
        expected_b2 = balance_at(orders[2], "b", 2)
        expected_v1_a1 = balance_at(orders[1], "a", 1)
        expected_total = totals["v2"]["a"] + totals["v2"]["b"]
        if q_a1["rows"][0][0] != expected_a1: problems.append(f"SQL a1 {q_a1['rows'][0][0]} != {expected_a1}")
        if q_b2["rows"][0][0] != expected_b2: problems.append(f"SQL b2 {q_b2['rows'][0][0]} != {expected_b2}")
        if q_sum["rows"][0][0] != expected_total: problems.append(f"SQL SUM {q_sum['rows'][0][0]} != {expected_total}")
        if q_v1_a1["rows"][0][0] != expected_v1_a1: problems.append(f"SQL V1 a1 {q_v1_a1['rows'][0][0]} != {expected_v1_a1}")
        evidence["expected"] = {"a1": expected_a1, "b2": expected_b2, "total": expected_total, "v1_a1": expected_v1_a1}
        probe = p.probe_state(latest, expect=oracle["v2"])
        evidence["probe"] = {n: {k2: probe[n].get(k2) for k2 in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error") if k2 in probe[n]} for n in NODES}
        for n in NODES:
            if probe[n].get("digest_ok") is not True: problems.append(f"probe {n} failed")
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()
    out = ROOT / "evidence" / "sql_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"), "conflicts": evidence.get("conflicts"), "queries": evidence.get("queries"), "expected": evidence.get("expected"), "versions": [v["version"] for v in evidence.get("versions", [])], "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
