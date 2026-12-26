"""PLASMOGAMY live proof: fork-merge transactions across TWO Virtax VMs.

Each node holds a 16 MiB cell arena. Four transactions fork from state V0 on
the nodes they touch. tx-2 reads node a cell 5 (changed by tx-0); tx-3 reads
node b cell 2 (changed by tx-1). Those read-write conflicts abort both; tx-2 is
rebased on V1 and merged into V2, tx-3 on V2 and merged into V3. Both nodes'
final 16 MiB digests are compared against a serial oracle in the controller.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import sys
import time

os.environ.setdefault("SYNGAMY_CELLS", "4096")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")


def build_arena(node: str, writes: list[tuple[str, dict[str, list[int]]]]) -> bytearray:
    arena = bytearray(job.CELLS * job.CELL_BYTES)
    cb = job.CELL_BYTES
    for i in range(job.CELLS):
        arena[i * cb : (i + 1) * cb] = job.initial_cell(i)
    for txn, per_node in writes:
        for cell in per_node.get(node, []):
            arena[cell * cb : (cell + 1) * cb] = job.make_cell(cell, txn)
    return arena


def digest(arena: bytearray) -> str:
    return hashlib.sha256(arena).hexdigest()


def check_changes(rec: dict, expected: list[int], label: str) -> list[str]:
    problems: list[str] = []
    if rec.get("error"):
        problems.append(f"{label}: error {rec['error']}")
    if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True:
        problems.append(f"{label}: marker/nonce not inherited")
    if rec.get("warm_key_absent") is not True:
        problems.append(f"{label}: arena key not absent")
    got = sorted(rec.get("changed_cells", []))
    if got != sorted(expected):
        problems.append(f"{label}: changed {got} != written {sorted(expected)}")
    if rec.get("unexpected_changed") or rec.get("missing_changed"):
        problems.append(f"{label}: unexpected/missing changed cells")
    for c in rec.get("changed", []):
        data = base64.b64decode(c["data"], validate=True)
        if len(data) != job.CELL_BYTES or c["offset"] != c["cell"] * job.CELL_BYTES:
            problems.append(f"{label}: bad cell geometry")
        if job.cell_hash(data) != c["hash"]:
            problems.append(f"{label}: cell {c['cell']} hash mismatch")
    return problems


def main() -> int:
    started = time.perf_counter()
    txns = [
        {"id": "tx-0", "reads": {}, "writes": {"a": [5, 6], "b": [1]}},
        {"id": "tx-1", "reads": {}, "writes": {"a": [10], "b": [2, 3]}},
        {"id": "tx-2", "reads": {"a": [5]}, "writes": {"a": [7], "b": [8]}},
        {"id": "tx-3", "reads": {"b": [2]}, "writes": {"a": [20], "b": [9]}},
    ]

    def oracle_write_set(ids: list[str]):
        lookup = {t["id"]: t for t in txns}
        return [(i, lookup[i]["writes"]) for i in ids]

    order0: list[str] = []
    order1 = ["tx-0", "tx-1"]
    order2 = ["tx-0", "tx-1", "tx-2"]
    order3 = ["tx-0", "tx-1", "tx-2", "tx-3"]
    oracle = {
        "v0": {n: digest(build_arena(n, oracle_write_set(order0))) for n in NODES},
        "v1": {n: digest(build_arena(n, oracle_write_set(order1))) for n in NODES},
        "v2": {n: digest(build_arena(n, oracle_write_set(order2))) for n in NODES},
        "v3": {n: digest(build_arena(n, oracle_write_set(order3))) for n in NODES},
    }
    problems: list[str] = []
    evidence: dict = {
        "kind": "plasmogamy_demo",
        "started_unix": time.time(),
        "nodes": list(NODES),
        "txns": txns,
        "state": {
            "cells_per_node": job.CELLS,
            "cell_bytes": job.CELL_BYTES,
            "bytes_per_node": job.CELLS * job.CELL_BYTES,
            "cluster_bytes": len(NODES) * job.CELLS * job.CELL_BYTES,
            "oracle_digests": oracle,
            "designed_conflicts": [
                {"txn": "tx-2", "reads": {"a": [5]}, "against": "tx-0 writes a5 (read-write)"},
                {"txn": "tx-3", "reads": {"b": [2]}, "against": "tx-1 writes b2 (read-write)"},
            ],
        },
    }

    p = Plasmogamy(name="plasmogamy")
    try:
        env = {"SYNGAMY_CELLS": str(job.CELLS), "SYNGAMY_CELL_BYTES": str(job.CELL_BYTES)}
        state0 = p.provision_cluster(str(ROOT / "demo" / "arena_job.py"), nodes=NODES, env=env)
        evidence["warm"] = {
            n: {"machine_id": p.warms[n]["machine_id"], "boot_ms": p.warms[n]["boot_ms"], "total_ms": p.warms[n]["total_ms"], "marker": p.markers[n], "boot_nonce": p.nonces[n]}
            for n in NODES
        }
        evidence["warm_wall_ms"] = state0.pop("_wall_ms", None)
        for n in NODES:
            if state0[n]["digest"] != oracle["v0"][n]:
                problems.append(f"warm digest {n} != oracle v0")
        v0 = p.capture_state(0)
        v0.pop("_wall_ms", None)
        evidence["versions"] = [{"version": 0, "nodes": {n: {"point_id": v0[n]["point_id"], "digest": v0[n]["digest"]} for n in NODES}, "capture_wall_ms": v0["capture_wall_ms"]}]

        # 1. Execute all four transactions in parallel from V0.
        t0 = time.perf_counter()
        initial = [p.apply_transaction(v0, t["id"], t["writes"], t.get("reads")) for t in txns]
        wall_apply = round((time.perf_counter() - t0) * 1000, 2)
        for txn, run in zip(txns, initial):
            for n in NODES:
                rec = run["nodes"].get(n)
                # every txn touches both nodes in this demo
                if rec is None:
                    problems.append(f"{txn['id']}/{n}: node record missing")
                    continue
                problems.extend(check_changes(rec, txn["writes"].get(n, []), f"{txn['id']}/{n}"))
                for read in rec.get("reads", []):
                    expected_hash = job.cell_hash(job.initial_cell(read["cell"]))
                    if read["hash"] != expected_hash:
                        problems.append(f"{txn['id']}/{n}: read hash for cell {read['cell']} != initial")
        evidence["parallel_apply"] = {"wall_ms": wall_apply, "runs": initial}

        # 2. OCC validation: write-write or (read intersects committed writes).
        committed_writes: dict[str, set[int]] = {n: set() for n in NODES}
        committed = []
        conflicts = []
        batch: dict[str, list[dict]] = {n: [] for n in NODES}
        for txn, run in zip(txns, initial):
            hit = []
            for n in NODES:
                wx = set(txn["writes"].get(n, []))
                rx = set(txn["reads"].get(n, []))
                if wx & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(wx & committed_writes[n]), "kind": "write-write"})
                if rx & committed_writes[n]:
                    hit.append({"node": n, "cells": sorted(rx & committed_writes[n]), "kind": "read-write"})
            if hit:
                conflicts.append({"txn": txn["id"], "reasons": hit})
                continue
            committed.append(txn["id"])
            for n in NODES:
                committed_writes[n] |= set(txn["writes"].get(n, []))
                batch[n].extend(run["nodes"][n]["changed"])

        v1_res = p.merge_state(v0, batch, version=1, expect=oracle["v1"])
        v1 = v1_res["_state"]
        evidence["v1_merge"] = {
            "committed": committed,
            "patches": {n: len(batch[n]) for n in NODES},
            "nodes": {n: {k: v1_res[n].get(k) for k in ("applied", "rejected", "digest_after", "digest_ok", "ready_ms", "patch_ms", "capture_ms", "error")} for n in NODES},
            "wall_ms": v1_res.get("merge_wall_ms"),
            "state": v1,
        }
        for n in NODES:
            if v1_res[n].get("digest_ok") is not True or v1_res[n].get("rejected"):
                problems.append(f"V1 merge {n} failed")
        evidence["versions"].append({"version": 1, "nodes": {n: {"point_id": v1[n]["point_id"], "digest": v1[n]["digest"]} for n in NODES}, "wall_ms": v1_res.get("merge_wall_ms")})

        # 3. Rebase conflicting transactions one by one on the latest state.
        latest = v1
        retries = []
        for idx, conflict in enumerate(conflicts, start=1):
            txn = next(t for t in txns if t["id"] == conflict["txn"])
            run = p.apply_transaction(latest, txn["id"], txn["writes"], txn.get("reads"))
            for n in NODES:
                rec = run["nodes"].get(n)
                if rec is None:
                    problems.append(f"retry {txn['id']}/{n}: missing")
                    continue
                problems.extend(check_changes(rec, txn["writes"].get(n, []), f"retry {txn['id']}/{n}"))
            # Read set must now observe the committed value from the earlier txn.
            for n, reads in txn["reads"].items():
                for read in run["nodes"][n].get("reads", []):
                    source = next(t["id"] for t in txns if read["cell"] in t["writes"].get(n, []))
                    expected_hash = job.cell_hash(job.make_cell(read["cell"], source))
                    if read["hash"] != expected_hash:
                        problems.append(f"retry {txn['id']}/{n}: read hash != value written by {source}")
            merged = p.merge_state(latest, {n: run["nodes"][n]["changed"] for n in NODES}, version=1 + idx, expect=oracle[f"v{1 + idx}"])
            new_state = merged["_state"]
            for n in NODES:
                if merged[n].get("digest_ok") is not True or merged[n].get("rejected"):
                    problems.append(f"V{1 + idx} merge {n} failed")
            retries.append({
                "txn": txn["id"], "conflict": conflict,
                "reads_initial": {n: initial[txns.index(txn)]["nodes"][n].get("reads", []) for n in txn["reads"]},
                "reads_rebased": {n: run["nodes"][n].get("reads", []) for n in txn["reads"]},
                "apply": run["nodes"], "apply_wall_ms": run["wall_ms"],
                "merge": {n: {k: merged[n].get(k) for k in ("applied", "rejected", "digest_after", "digest_ok", "ready_ms", "patch_ms", "capture_ms", "error")} for n in NODES},
                "merge_wall_ms": merged.get("merge_wall_ms"), "state": new_state,
            })
            evidence["versions"].append({"version": 1 + idx, "nodes": {n: {"point_id": new_state[n]["point_id"], "digest": new_state[n]["digest"]} for n in NODES}, "wall_ms": merged.get("merge_wall_ms")})
            latest = new_state
        evidence["conflicts"] = conflicts
        evidence["retries"] = retries

        # 4. Fork both final Points and verify their full digests.
        probe = p.probe_state(latest, expect=oracle["v3"])
        evidence["final_probe"] = {n: {k: probe[n].get(k) for k in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error", "health") if k in probe[n]} for n in NODES}
        evidence["final_probe_wall_ms"] = probe.get("_wall_ms")
        for n in NODES:
            if probe[n].get("digest_ok") is not True or probe[n].get("marker_ok") is not True or probe[n].get("boot_nonce_ok") is not True:
                problems.append(f"final probe {n} failed: {probe[n].get('error') or probe[n].get('digest')}")

        # 5. Byte accounting.
        apply_bytes = 0
        for run in initial:
            apply_bytes += sum(rec.get("bytes_sent", 0) for rec in run["nodes"].values())
        retry_apply_bytes = sum(sum(rec.get("bytes_sent", 0) for rec in rt["apply"].values()) for rt in retries)
        merge_bytes = sum(len(c["data"]) for c in batch["a"] + batch["b"])
        for rt in retries:
            merge_bytes += sum(len(c["data"]) for n in NODES for c in rt["apply"][n]["changed"])
        cluster_bytes = len(NODES) * job.CELLS * job.CELL_BYTES
        evidence["bytes"] = {
            "cluster_state_bytes": cluster_bytes,
            "apply_response_b64_bytes": apply_bytes + retry_apply_bytes,
            "merge_patch_b64_bytes": merge_bytes,
            "total_b64_bytes": apply_bytes + retry_apply_bytes + merge_bytes,
            "ratio": round((apply_bytes + retry_apply_bytes + merge_bytes) / cluster_bytes, 5),
        }
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()

    out = ROOT / "evidence" / "plasmogamy_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "warm_wall_ms": evidence.get("warm_wall_ms"),
        "parallel_apply_wall_ms": evidence.get("parallel_apply", {}).get("wall_ms"),
        "conflicts": evidence.get("conflicts"),
        "versions": [(v["version"], {n: v["nodes"][n]["point_id"] for n in NODES}) for v in evidence.get("versions", [])],
        "final_probe": {n: evidence.get("final_probe", {}).get(n, {}).get("digest_ok") for n in NODES},
        "oracle_v3": oracle["v3"],
        "bytes": evidence.get("bytes"),
        "elapsed_ms": evidence.get("elapsed_ms"),
        "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
