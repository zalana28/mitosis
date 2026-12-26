"""LEDGER live proof (v7): cross-node arithmetic transfers on two VM arenas.

Cells hold an 8-byte little-endian balance. Four transfers read both source and
destination cells and apply `adds` deltas on node a (debit) and node b (credit).
tx-2 conflicts on a1 with tx-1; tx-4 conflicts on b2 with tx-1; both rebase.
The final state is probed against an arithmetic + digest oracle, read back
through /read, and checked for the conservation invariant (total balance unchanged).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import struct
import sys
import time

os.environ.setdefault("SYNGAMY_CELLS", "1024")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import ledger_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")
LEDGER_DIR = ROOT / "evidence" / "ledger_ledger"
TXNS = {
    "tx-1": {"reads": {"a": [1], "b": [2]}, "adds": {"a": [{"cell": 1, "delta": -500}], "b": [{"cell": 2, "delta": 500}]}},
    "tx-2": {"reads": {"a": [1], "b": [3]}, "adds": {"a": [{"cell": 1, "delta": -300}], "b": [{"cell": 3, "delta": 300}]}},
    "tx-3": {"reads": {"a": [4], "b": [5]}, "adds": {"a": [{"cell": 4, "delta": -700}], "b": [{"cell": 5, "delta": 700}]}},
    "tx-4": {"reads": {"a": [6], "b": [2]}, "adds": {"a": [{"cell": 6, "delta": -200}], "b": [{"cell": 2, "delta": 200}]}},
}


def add_cells(txn_id: str, node: str) -> list[int]:
    return [a["cell"] for a in TXNS[txn_id]["adds"].get(node, [])]


def build_arena(node: str, order: list[str]) -> tuple[bytearray, int]:
    arena = bytearray(job.CELLS * job.CELL_BYTES)
    for i in range(job.CELLS):
        arena[i * job.CELL_BYTES : (i + 1) * job.CELL_BYTES] = job.initial_cell(i)
    for tid in order:
        for a in TXNS[tid]["adds"].get(node, []):
            off = a["cell"] * job.CELL_BYTES
            before = struct.unpack_from("<Q", arena, off)[0]
            struct.pack_into("<Q", arena, off, (before + a["delta"]) & ((1 << 64) - 1))
    total = sum(struct.unpack_from("<Q", arena, i * job.CELL_BYTES)[0] for i in range(job.CELLS))
    return arena, total


def balance_at(order: list[str], node: str, cell: int) -> int:
    value = job.initial_balance(cell)
    for tid in order:
        for a in TXNS[tid]["adds"].get(node, []):
            if a["cell"] == cell:
                value = (value + a["delta"]) & ((1 << 64) - 1)
    return value


def main() -> int:
    started = time.perf_counter()
    orders = {
        0: [],
        1: ["tx-1", "tx-3"],
        2: ["tx-1", "tx-3", "tx-2"],
        3: ["tx-1", "tx-3", "tx-2", "tx-4"],
    }
    arenas = {}
    oracle = {}
    totals = {}
    for version, order in orders.items():
        oracle[f"v{version}"] = {}
        totals[f"v{version}"] = {}
        for n in NODES:
            arena, total = build_arena(n, order)
            arenas[(version, n)] = arena
            oracle[f"v{version}"][n] = hashlib.sha256(arena).hexdigest()
            totals[f"v{version}"][n] = total
    problems: list[str] = []
    evidence: dict = {
        "kind": "ledger_demo",
        "started_unix": time.time(),
        "nodes": list(NODES),
        "txns": TXNS,
        "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "cluster_bytes": len(NODES) * job.CELLS * job.CELL_BYTES, "oracle_digests": oracle, "oracle_totals": totals},
        "versions": [],
    }
    if LEDGER_DIR.exists():
        for old in LEDGER_DIR.iterdir():
            if old.is_file():
                old.unlink()

    p = Plasmogamy(name="ledger")
    try:
        state0 = p.provision_cluster(
            str(ROOT / "demo" / "ledger_job.py"), nodes=NODES,
            env={"SYNGAMY_CELLS": str(job.CELLS), "SYNGAMY_CELL_BYTES": str(job.CELL_BYTES)},
        )
        state0.pop("_wall_ms", None)
        v0 = p.capture_state(0)
        v0.pop("capture_wall_ms", None)
        for n in NODES:
            if v0[n]["digest"] != oracle["v0"][n]:
                problems.append(f"V0 digest {n} mismatch")
        k = Karyogamy(p, LEDGER_DIR)
        k.bootstrap(v0, 0)
        evidence["versions"].append({"version": 0, "nodes": {n: {"point_id": v0[n]["point_id"], "digest": v0[n]["digest"]} for n in NODES}, "total_balances": totals["v0"]})
        evidence["warm"] = {n: {"machine_id": p.warms[n]["machine_id"], "marker": p.markers[n], "boot_nonce": p.nonces[n]} for n in NODES}

        def run_txn(base_state: dict, order_before: list[str], txn_id: str):
            spec = TXNS[txn_id]
            run = p.apply_transaction(base_state, txn_id, writes={}, reads=spec["reads"], adds=spec["adds"])
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error"):
                    problems.append(f"{txn_id}/{n}: {rec['error']}")
                    continue
                if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True or rec.get("warm_key_absent") is not True:
                    problems.append(f"{txn_id}/{n}: inheritance bad")
                expected_cells = sorted(add_cells(txn_id, n))
                if sorted(rec.get("changed_cells", [])) != expected_cells:
                    problems.append(f"{txn_id}/{n}: changed {rec.get('changed_cells')} != {expected_cells}")
                if rec.get("unexpected_changed") or rec.get("missing_changed"):
                    problems.append(f"{txn_id}/{n}: unexpected/missing changed")
                for got in rec.get("adds_result", []):
                    before = balance_at(order_before, n, got["cell"])
                    after = (before + got["delta"]) & ((1 << 64) - 1)
                    if got["before"] != before or got["after"] != after:
                        problems.append(f"{txn_id}/{n}/cell{got['cell']}: adds {got['before']}->{got['after']} != oracle {before}->{after}")
            return run

        # 1. Four concurrent transfers from V0.
        t0 = time.perf_counter()
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=4) as pool:
            initial = {tid: pool.submit(run_txn, v0, [], tid) for tid in TXNS}
            runs = {tid: fut.result() for tid, fut in initial.items()}
        wall = round((time.perf_counter() - t0) * 1000, 2)
        evidence["parallel_apply"] = {
            "wall_ms": wall,
            "txns": {tid: {"wall_ms": r["wall_ms"], "nodes": {n: {"changed_cells": v["changed_cells"], "adds_result": v.get("adds_result", []), "reads": v.get("reads", []), "bytes_sent": v.get("bytes_sent", 0), "ready_ms": v.get("ready_ms"), "apply_ms": v.get("apply_ms")} for n, v in r["nodes"].items()}} for tid, r in runs.items()},
        }

        # 2. OCC: write-write or (read ∩ committed writes).
        committed_writes = {n: set() for n in NODES}
        committed, conflicts = [], []
        batch = {n: [] for n in NODES}
        for tid in ("tx-1", "tx-2", "tx-3", "tx-4"):
            spec = TXNS[tid]
            hit = []
            for n in NODES:
                w = set(add_cells(tid, n))
                r = set(spec["reads"].get(n, []))
                if w & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(w & committed_writes[n]), "kind": "write-write"})
                if r & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(r & committed_writes[n]), "kind": "read-write"})
            if hit:
                conflicts.append({"txn": tid, "reasons": hit})
                continue
            committed.append(tid)
            for n in NODES:
                committed_writes[n] |= set(add_cells(tid, n))
                batch[n].extend(runs[tid]["nodes"][n]["changed"])
        v1_res = k.commit(0, batch, version=1, expect=oracle["v1"])
        v1 = k.state_of(1)
        if v1_res.get("outcome") != "committed":
            problems.append(f"V1 commit {v1_res.get('outcome')}")
        for n in NODES:
            if v1[n]["digest"] != oracle["v1"][n]:
                problems.append(f"V1 digest {n} mismatch")
        evidence["v1"] = {"committed": committed, "patches": {n: len(batch[n]) for n in NODES}, "outcome": v1_res.get("outcome"), "points": {n: v1[n]["point_id"] for n in NODES}, "total_balances": totals["v1"]}
        evidence["versions"].append({"version": 1, "nodes": {n: {"point_id": v1[n]["point_id"], "digest": v1[n]["digest"]} for n in NODES}, "total_balances": totals["v1"]})

        latest = v1
        latest_order = orders[1]
        retries = []
        for idx, conflict in enumerate(conflicts, start=1):
            tid = conflict["txn"]
            run = run_txn(latest, latest_order, tid)
            patches = {n: run["nodes"][n]["changed"] for n in NODES}
            version = 1 + idx
            merged = k.commit(1 + idx - 1, patches, version=version, expect=oracle[f"v{version}"])
            new_state = k.state_of(version)
            if merged.get("outcome") != "committed":
                problems.append(f"V{version} commit {merged.get('outcome')}")
            for n in NODES:
                if new_state[n]["digest"] != oracle[f"v{version}"][n]:
                    problems.append(f"V{version} digest {n} mismatch")
            retries.append({"txn": tid, "conflict": conflict, "order_before": latest_order, "new_order": orders[version], "apply": {n: {"changed_cells": run["nodes"][n]["changed_cells"], "changed": run["nodes"][n].get("changed", []), "adds_result": run["nodes"][n].get("adds_result", []), "reads": run["nodes"][n].get("reads", []), "ready_ms": run["nodes"][n].get("ready_ms"), "apply_ms": run["nodes"][n].get("apply_ms"), "bytes_sent": run["nodes"][n].get("bytes_sent", 0)} for n in NODES}, "commit": {"outcome": merged.get("outcome"), "applied": {n: merged.get("stages", {}).get(n, {}).get("applied") for n in NODES}, "digest_ok": {n: merged.get("stages", {}).get(n, {}).get("digest_ok") for n in NODES}}, "points": {n: new_state[n]["point_id"] for n in NODES}, "total_balances": totals[f"v{version}"]})
            evidence["versions"].append({"version": version, "nodes": {n: {"point_id": new_state[n]["point_id"], "digest": new_state[n]["digest"]} for n in NODES}, "total_balances": totals[f"v{version}"]})
            latest = new_state
            latest_order = orders[version]
        evidence["conflicts"] = conflicts
        evidence["retries"] = retries

        # 3. Probe final V3 digests + read actual balances through /read.
        probe = p.probe_state(latest, expect=oracle["v3"])
        evidence["probe"] = {n: {k2: probe[n].get(k2) for k2 in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error") if k2 in probe[n]} for n in NODES}
        for n in NODES:
            if probe[n].get("digest_ok") is not True or probe[n].get("marker_ok") is not True or probe[n].get("boot_nonce_ok") is not True:
                problems.append(f"probe V3/{n} failed")
        wants = {"a": [1, 4, 6], "b": [2, 3, 5]}
        reads = p.read_cells(latest, wants)
        balances = {}
        for n in NODES:
            balances[n] = {}
            if reads[n].get("error"):
                problems.append(f"read {n}: {reads[n]['error']}")
                continue
            for cell in wants[n]:
                c = reads[n]["cells"].get(str(cell))
                if c is None:
                    problems.append(f"read {n}/{cell} missing")
                    continue
                raw = base64.b64decode(c["data"])
                bal = job.read_balance(raw)
                expected = balance_at(orders[3], n, cell)
                balances[n][str(cell)] = {"balance": bal, "expected": expected, "ok": bal == expected, "hash_ok": job.cell_hash(raw) == c["hash"]}
                if bal != expected or job.cell_hash(raw) != c["hash"]:
                    problems.append(f"balance {n}/{cell}: {bal} != {expected}")
        evidence["readback"] = {"cells": wants, "balances": balances, "read_wall_ms": reads.get("_wall_ms")}
        initial_total = totals["v0"]["a"] + totals["v0"]["b"]
        final_total = totals["v3"]["a"] + totals["v3"]["b"]
        evidence["invariant"] = {"initial_total": initial_total, "final_total": final_total, "conserved": initial_total == final_total}
        if initial_total != final_total:
            problems.append("balance total not conserved")
        evidence["ledger_versions"] = k.ledger.load_versions()
        evidence["bytes"] = {"cluster_state_bytes": len(NODES) * job.CELLS * job.CELL_BYTES}
        apply_bytes = sum(v["bytes_sent"] for r in evidence["parallel_apply"]["txns"].values() for v in r["nodes"].values()) + sum(r["apply"][n]["bytes_sent"] for r in retries for n in NODES)
        patch_bytes = sum(len(c["data"]) for group in (batch,) for n in NODES for c in group[n]) + sum(len(c["data"]) for r in retries for n in NODES for c in r["apply"][n].get("changed", []))
        evidence["bytes"].update({"apply_response_b64_bytes": apply_bytes, "commit_patch_b64_bytes": patch_bytes, "total_b64_bytes": apply_bytes + patch_bytes, "ratio": round((apply_bytes + patch_bytes) / (len(NODES) * job.CELLS * job.CELL_BYTES), 5)})
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()

    out = ROOT / "evidence" / "ledger_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"), "problems": evidence.get("problems"),
        "conflicts": evidence.get("conflicts"),
        "final_balances": {n: evidence.get("readback", {}).get("balances", {}).get(n) for n in NODES},
        "invariant": evidence.get("invariant"),
        "probe_v3": evidence.get("probe"),
        "points": {"v3": {n: evidence.get("versions", [{}] * 4)[-1].get("nodes", {}).get(n, {}).get("point_id") for n in NODES} if evidence.get("versions") else None},
        "bytes": evidence.get("bytes"), "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
