"""MEIOSIS live proof (v6): two parent cluster versions recombine into a child.

  V0 (ancestor) ──┬── V1  branch A: tx-a writes a[5,6], b[1,2]
                  └── V2  branch B: tx-b writes a[6,7], b[3]
  V3 = 3-way cell recombination of V1 and V2 over common ancestor V0:
       cells changed by one parent are inherited; cell a6 changed differently by
       both is a conflict resolved by policy "prefer right (B)". The child is
       born through KARYOGAMY 2PC (parents [1, 2]) and probed against a serial
       oracle (tx-a then tx-b).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import sys
import time

os.environ.setdefault("SYNGAMY_CELLS", "2048")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")
LEDGER_DIR = ROOT / "evidence" / "meiosis_ledger"
TXN_A = {"a": [5, 6], "b": [1, 2]}
TXN_B = {"a": [6, 7], "b": [3]}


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


def main() -> int:
    started = time.perf_counter()
    oracle = {
        "v0": {n: digest(build_arena(n, [])) for n in NODES},
        "v1": {n: digest(build_arena(n, [("tx-a", TXN_A)])) for n in NODES},
        "v2": {n: digest(build_arena(n, [("tx-b", TXN_B)])) for n in NODES},
        "v3": {n: digest(build_arena(n, [("tx-a", TXN_A), ("tx-b", TXN_B)])) for n in NODES},
    }
    problems: list[str] = []
    evidence: dict = {
        "kind": "meiosis_demo",
        "started_unix": time.time(),
        "nodes": list(NODES),
        "txns": {"tx-a": TXN_A, "tx-b": TXN_B},
        "state": {
            "cells_per_node": job.CELLS,
            "cell_bytes": job.CELL_BYTES,
            "cluster_bytes": len(NODES) * job.CELLS * job.CELL_BYTES,
            "oracle_digests": oracle,
            "conflict": {"node": "a", "cell": 6, "a": "tx-a", "b": "tx-b", "policy": "prefer right (B)"},
        },
        "branches": {},
        "merge": {},
        "versions": [],
    }
    if LEDGER_DIR.exists():
        for old in LEDGER_DIR.iterdir():
            if old.is_file():
                old.unlink()

    p = Plasmogamy(name="meiosis")
    try:
        state0 = p.provision_cluster(
            str(ROOT / "demo" / "arena_job.py"),
            nodes=NODES,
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
        warms = {n: {"name": p.warms[n]["name"], "machine_id": p.warms[n]["machine_id"], "marker": p.markers[n], "boot_nonce": p.nonces[n]} for n in NODES}
        evidence["warm"] = warms

        def make_branch(txn_id: str, writes: dict[str, list[int]], version: int) -> dict:
            base_state = k.state_of(0)
            run = p.apply_transaction(base_state, txn_id, writes)
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error") or sorted(rec.get("changed_cells", [])) != sorted(writes.get(n, [])):
                    problems.append(f"{txn_id}/{n}: apply bad")
                if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True or rec.get("warm_key_absent") is not True:
                    problems.append(f"{txn_id}/{n}: inheritance bad")
            patches = {n: run["nodes"][n]["changed"] for n in NODES}
            res = k.commit(0, patches, version=version, expect=oracle[f"v{version}"], parents=[0])
            if res.get("outcome") != "committed":
                problems.append(f"{txn_id}: commit outcome {res.get('outcome')}")
            rec = k.head()["versions"]
            state = k.state_of(version)
            for n in NODES:
                if state[n]["digest"] != oracle[f"v{version}"][n]:
                    problems.append(f"V{version} digest {n} mismatch")
            evidence["branches"][txn_id] = {
                "version": version,
                "applied": {n: {"changed_cells": run["nodes"][n]["changed_cells"], "ready_ms": run["nodes"][n]["ready_ms"], "apply_ms": run["nodes"][n]["apply_ms"], "bytes_sent": run["nodes"][n]["bytes_sent"]} for n in NODES},
                "commit": {"outcome": res.get("outcome"), "stages": {n: {k2: res.get("stages", {}).get(n, {}).get(k2) for k2 in ("point_id", "applied", "digest_after", "digest_ok", "ready_ms", "patch_ms", "capture_ms", "error")} for n in NODES}},
                "points": {n: state[n]["point_id"] for n in NODES},
                "digests": {n: state[n]["digest"] for n in NODES},
            }
            evidence["versions"].append({"version": version, "parents": [0], "nodes": {n: {"point_id": state[n]["point_id"], "digest": state[n]["digest"]} for n in NODES}, "committed_by": "commit"})
            return {"state": state, "patches": patches}

        branch_a = make_branch("tx-a", TXN_A, 1)
        branch_b = make_branch("tx-b", TXN_B, 2)

        # 3-way merge: collect the union of changed cells, read actual values from both parents.
        changed = {n: sorted(set(TXN_A.get(n, [])) | set(TXN_B.get(n, []))) for n in NODES}
        reads_a = p.read_cells(branch_a["state"], changed)
        reads_b = p.read_cells(branch_b["state"], changed)
        for n in NODES:
            for rec in (reads_a[n], reads_b[n]):
                if rec.get("error") or rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True:
                    problems.append(f"read {n} failed: {rec.get('error')}")

        chosen: dict[str, list[dict]] = {n: [] for n in NODES}
        decisions = {n: [] for n in NODES}
        conflicts = []
        for n in NODES:
            for cell in changed[n]:
                a = reads_a[n]["cells"].get(str(cell))
                b = reads_b[n]["cells"].get(str(cell))
                in_a = cell in TXN_A.get(n, [])
                in_b = cell in TXN_B.get(n, [])
                if in_a and in_b:
                    if a["hash"] == b["hash"]:
                        choice, source = a, "both-same"
                    else:
                        choice, source = b, "conflict-prefer-right"
                        conflicts.append({"node": n, "cell": cell, "a_hash": a["hash"], "b_hash": b["hash"], "base_hash": job.cell_hash(job.initial_cell(cell)), "resolution": "prefer right (B)"})
                elif in_a:
                    choice, source = a, "left"
                else:
                    choice, source = b, "right"
                if choice is None:
                    problems.append(f"merge {n}/{cell}: missing value")
                    continue
                data = base64.b64decode(choice["data"])
                if len(data) != job.CELL_BYTES or job.cell_hash(data) != choice["hash"]:
                    problems.append(f"merge {n}/{cell}: bad cell value")
                chosen[n].append({"cell": cell, "offset": cell * job.CELL_BYTES, "hash": choice["hash"], "data": choice["data"]})
                decisions[n].append({"cell": cell, "choice": source, "hash": choice["hash"]})
        if len(conflicts) != 1 or conflicts[0]["node"] != "a" or conflicts[0]["cell"] != 6:
            problems.append(f"expected exactly conflict a6, got {conflicts}")

        # Birth: atomic 2PC commit of the recombined child with two parents.
        child_commit = k.commit(0, chosen, version=3, expect=oracle["v3"], parents=[1, 2])
        child_state = k.state_of(3) if child_commit.get("outcome") == "committed" else None
        if child_commit.get("outcome") != "committed":
            problems.append(f"child commit outcome {child_commit.get('outcome')}")
        else:
            if k.head()["head_record"].get("parents") != [1, 2]:
                problems.append(f"child parents wrong: {k.head()['head_record'].get('parents')}")
            for n in NODES:
                if child_state[n]["digest"] != oracle["v3"][n]:
                    problems.append(f"V3 digest {n} mismatch")
            probe = p.probe_state(child_state, expect=oracle["v3"])
            evidence["probe"] = {n: {k2: probe[n].get(k2) for k2 in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error") if k2 in probe[n]} for n in NODES}
            for n in NODES:
                if probe[n].get("digest_ok") is not True or probe[n].get("marker_ok") is not True or probe[n].get("boot_nonce_ok") is not True:
                    problems.append(f"probe V3/{n} failed")
            evidence["versions"].append({"version": 3, "parents": [1, 2], "nodes": {n: {"point_id": child_state[n]["point_id"], "digest": child_state[n]["digest"]} for n in NODES}, "committed_by": "commit"})

        evidence["merge"] = {
            "changed_cells": changed,
            "decisions": decisions,
            "conflicts": conflicts,
            "child_commit": {
                "outcome": child_commit.get("outcome"),
                "parents": [1, 2],
                "stages": {n: {k2: child_commit.get("stages", {}).get(n, {}).get(k2) for k2 in ("point_id", "applied", "digest_after", "digest_ok", "ready_ms", "patch_ms", "capture_ms", "error")} for n in NODES},
                "head_after": k.head(),
            },
            "reads_wall_ms": {"left": reads_a.get("_wall_ms"), "right": reads_b.get("_wall_ms")},
        }
        evidence["ledger_versions"] = k.ledger.load_versions()
        apply_bytes = sum(b["applied"][n]["bytes_sent"] for b in evidence["branches"].values() for n in NODES)
        merge_bytes = sum(len(c["data"]) for n in NODES for c in chosen[n])
        evidence["bytes"] = {
            "cluster_state_bytes": len(NODES) * job.CELLS * job.CELL_BYTES,
            "apply_response_b64_bytes": apply_bytes,
            "merge_patch_b64_bytes": merge_bytes,
            "total_b64_bytes": apply_bytes + merge_bytes,
            "ratio": round((apply_bytes + merge_bytes) / (len(NODES) * job.CELLS * job.CELL_BYTES), 5),
        }
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()

    out = ROOT / "evidence" / "meiosis_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "branches": {tid: {"version": b["version"], "digests": b["digests"], "points": b["points"]} for tid, b in evidence.get("branches", {}).items()},
        "conflicts": evidence.get("merge", {}).get("conflicts"),
        "decisions": evidence.get("merge", {}).get("decisions"),
        "child": {"outcome": (evidence.get("merge", {}).get("child_commit") or {}).get("outcome"), "parents": (evidence.get("merge", {}).get("child_commit") or {}).get("parents")},
        "probe_v3": evidence.get("probe"),
        "bytes": evidence.get("bytes"),
        "elapsed_ms": evidence.get("elapsed_ms"),
        "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
