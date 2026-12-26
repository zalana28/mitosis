"""KARYOGAMY live proof (v5): atomic 2-phase cluster commit + crash recovery.

Runs three crash scenarios against a real two-node Plasmogamy cluster:

  A. crash after staging only node a  -> recovery rolls BACK, staged Point deleted,
                                        head stays V1, no V2 exists.
  B. crash after both nodes are staged -> recovery rolls FORWARD, V2 published,
                                        both final Points probe equal the oracle.
  C. crash after versions.json publish -> recovery is idempotent ("already-committed"),
                                        intent cleared, head V3.

A normal 2PC commit produces V1 first. All oracle digests are computed here from
the deterministic cell formula.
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
from mitosis.karyogamy import Karyogamy, SimulatedCrash  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")
LEDGER_DIR = ROOT / "evidence" / "karyogamy_ledger"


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
    if sorted(rec.get("changed_cells", [])) != sorted(expected):
        problems.append(f"{label}: changed {rec.get('changed_cells')} != {sorted(expected)}")
    if rec.get("unexpected_changed") or rec.get("missing_changed"):
        problems.append(f"{label}: unexpected/missing changed")
    for c in rec.get("changed", []):
        data = base64.b64decode(c["data"], validate=True)
        if len(data) != job.CELL_BYTES or c["offset"] != c["cell"] * job.CELL_BYTES:
            problems.append(f"{label}: bad geometry")
        if job.cell_hash(data) != c["hash"]:
            problems.append(f"{label}: hash mismatch")
    return problems


def main() -> int:
    started = time.perf_counter()
    txns = {
        "tx-1": {"a": [10], "b": [2, 3]},
        "tx-2": {"a": [7], "b": [8]},
        "tx-3": {"a": [20], "b": [9]},
    }
    orders = {
        0: [],
        1: ["tx-1"],
        2: ["tx-1", "tx-2"],
        3: ["tx-1", "tx-2", "tx-3"],
    }
    oracle = {
        f"v{v}": {n: digest(build_arena(n, [(t, txns[t]) for t in order])) for n in NODES}
        for v, order in orders.items()
    }
    problems: list[str] = []
    evidence: dict = {
        "kind": "karyogamy_demo",
        "started_unix": time.time(),
        "nodes": list(NODES),
        "txns": txns,
        "state": {
            "cells_per_node": job.CELLS,
            "cell_bytes": job.CELL_BYTES,
            "cluster_bytes": len(NODES) * job.CELLS * job.CELL_BYTES,
            "oracle_digests": oracle,
            "protocol": "2PC staged Points + fsynced intent + atomic versions.json rename + recovery",
        },
        "scenarios": [],
    }

    if LEDGER_DIR.exists():
        for old in LEDGER_DIR.iterdir():
            if old.is_file():
                old.unlink()

    p = Plasmogamy(name="karyogamy")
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
        boot = k.bootstrap(v0, 0)
        evidence["warm"] = {n: {"machine_id": p.warms[n]["machine_id"], "marker": p.markers[n], "boot_nonce": p.nonces[n]} for n in NODES}
        evidence["bootstrap"] = {"version": boot["version"], "points": boot["nodes"], "head": k.head()}

        results_by_version: dict[int, dict] = {0: v0}

        def apply_and_validate(base_state: dict, txn_id: str, version: int) -> dict:
            run = p.apply_transaction(base_state, txn_id, txns[txn_id])
            for n in NODES:
                problems.extend(check_changes(run["nodes"][n], txns[txn_id].get(n, []), f"{txn_id}/{n}"))
            results_by_version[version] = run["nodes"]  # not a state; just keep bytes
            return run

        # 0. Normal 2PC commit: tx-1 -> V1.
        base1 = k.state_of(0)
        run1 = apply_and_validate(base1, "tx-1", 1)
        patches1 = {n: run1["nodes"][n]["changed"] for n in NODES}
        res1 = k.commit(0, patches1, version=1, expect=oracle["v1"])
        evidence["normal_commit"] = {
            "outcome": res1.get("outcome"),
            "version": res1.get("version"),
            "stages": {n: {k2: res1.get("stages", {}).get(n, {}).get(k2) for k2 in ("point_id", "applied", "rejected", "digest_after", "digest_ok", "ready_ms", "patch_ms", "capture_ms", "error", "marker_ok", "boot_nonce_ok")} for n in NODES},
            "head_after": k.head(),
        }
        if res1.get("outcome") != "committed" or k.head()["head"] != 1:
            problems.append(f"normal commit failed: {res1.get('outcome')}")
        for n in NODES:
            if k.head()["head_record"]["nodes"][n]["digest"] != oracle["v1"][n]:
                problems.append(f"V1 ledger digest {n} mismatch")

        # A. Crash after staging only node a -> recovery must roll BACK.
        base2 = k.state_of(1)
        run2a = apply_and_validate(base2, "tx-2", 2)
        patches2a = {n: run2a["nodes"][n]["changed"] for n in NODES}
        crashed = None
        try:
            k.commit(1, patches2a, version=2, expect=oracle["v2"], failpoint="after_stage_a")
        except SimulatedCrash as exc:
            crashed = str(exc)
        intent_a = k.ledger.load_intent()
        if intent_a:
            (LEDGER_DIR / "intent-A-before-recovery.json").write_text(json.dumps(intent_a, indent=2) + "\n")
        head_before_a = k.head()
        recovery_a = k.recover()
        head_after_a = k.head()
        # The staged point must be gone.
        removed_gone = []
        for item in recovery_a.get("removed_points", []):
            try:
                point = p.client.point.get(item["point_id"])
                removed_gone.append({"point_id": item["point_id"], "exists": bool(point), "ready": point.ready})
            except Exception as exc:  # noqa: BLE001
                removed_gone.append({"point_id": item["point_id"], "exists": False, "error": type(exc).__name__})
        evidence["scenarios"].append({
            "name": "A-crash-after-first-stage",
            "failpoint": "after_stage_a",
            "crash": crashed,
            "intent_before_recovery": intent_a,
            "head_before": {k2: head_before_a[k2] for k2 in ("head", "versions")},
            "recovery": recovery_a,
            "head_after": {k2: head_after_a[k2] for k2 in ("head", "versions")},
            "staged_point_check": removed_gone,
        })
        if crashed is None:
            problems.append("scenario A: no crash raised")
        if recovery_a.get("outcome") != "rolled-back" or head_after_a["head"] != 1 or 2 in head_after_a["versions"]:
            problems.append(f"scenario A wrong: {recovery_a.get('outcome')} head={head_after_a['head']}")
        if len(intent_a.get("staged", {})) != 1 or "b" in intent_a.get("staged", {}):
            problems.append("scenario A intent did not have exactly node a staged")
        if any(item.get("exists") for item in removed_gone):
            problems.append("scenario A: staged Point still exists after rollback")

        # B. Crash after both nodes staged, before publish -> recovery rolls FORWARD.
        run2b = apply_and_validate(base2, "tx-2", 2)
        patches2b = {n: run2b["nodes"][n]["changed"] for n in NODES}
        crashed = None
        try:
            k.commit(1, patches2b, version=2, expect=oracle["v2"], failpoint="after_prepared")
        except SimulatedCrash as exc:
            crashed = str(exc)
        intent_b = k.ledger.load_intent()
        if intent_b:
            (LEDGER_DIR / "intent-B-before-recovery.json").write_text(json.dumps(intent_b, indent=2) + "\n")
        head_before_b = k.head()
        recovery_b = k.recover()
        head_after_b = k.head()
        evidence["scenarios"].append({
            "name": "B-crash-after-both-staged",
            "failpoint": "after_prepared",
            "crash": crashed,
            "intent_before_recovery": intent_b,
            "head_before": {k2: head_before_b[k2] for k2 in ("head", "versions")},
            "recovery": recovery_b,
            "head_after": {k2: head_after_b[k2] for k2 in ("head", "versions")},
        })
        if crashed is None:
            problems.append("scenario B: no crash raised")
        if recovery_b.get("outcome") != "rolled-forward" or head_after_b["head"] != 2:
            problems.append(f"scenario B wrong: {recovery_b.get('outcome')} head={head_after_b['head']}")
        if len(intent_b.get("staged", {})) != len(NODES):
            problems.append("scenario B intent was not fully prepared")

        # C. Crash after publish -> recovery is idempotent ("already-committed").
        base3 = k.state_of(2)
        run3 = apply_and_validate(base3, "tx-3", 3)
        patches3 = {n: run3["nodes"][n]["changed"] for n in NODES}
        crashed = None
        try:
            k.commit(2, patches3, version=3, expect=oracle["v3"], failpoint="after_publish")
        except SimulatedCrash as exc:
            crashed = str(exc)
        intent_c = k.ledger.load_intent()
        if intent_c:
            (LEDGER_DIR / "intent-C-before-recovery.json").write_text(json.dumps(intent_c, indent=2) + "\n")
        head_before_c = k.head()
        recovery_c = k.recover()
        head_after_c = k.head()
        evidence["scenarios"].append({
            "name": "C-crash-after-publish",
            "failpoint": "after_publish",
            "crash": crashed,
            "intent_before_recovery": intent_c,
            "head_before": {k2: head_before_c[k2] for k2 in ("head", "versions")},
            "recovery": recovery_c,
            "head_after": {k2: head_after_c[k2] for k2 in ("head", "versions")},
        })
        if crashed is None:
            problems.append("scenario C: no crash raised")
        if recovery_c.get("outcome") != "already-committed" or head_after_c["head"] != 3:
            problems.append(f"scenario C wrong: {recovery_c.get('outcome')} head={head_after_c['head']}")

        # Probe V2 (rolled forward by recovery) and V3 (normal published path) + historical V1.
        probes = {}
        for version in (1, 2, 3):
            st = k.state_of(version)
            probe = p.probe_state(st, expect=oracle[f"v{version}"])
            probes[f"v{version}"] = {
                n: {k2: probe[n].get(k2) for k2 in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error") if k2 in probe[n]}
                for n in NODES
            }
            for n in NODES:
                if probe[n].get("digest_ok") is not True or probe[n].get("marker_ok") is not True or probe[n].get("boot_nonce_ok") is not True:
                    problems.append(f"probe v{version}/{n} failed")
        evidence["probes"] = probes
        evidence["ledger_final"] = k.head()
        evidence["ledger_versions"] = k.ledger.load_versions()

        # Byte accounting (applies + staged patches).
        applies = [run1, run2a, run2b, run3]
        apply_bytes = sum(rec.get("bytes_sent", 0) for run in applies for rec in run["nodes"].values())
        patch_bytes = sum(len(c["data"]) for patches in (patches1, patches2a, patches2b, patches3) for n in NODES for c in patches[n])
        # tx-2 was applied twice (scenario A rolled back, scenario B committed) - count all work.
        cluster_bytes = len(NODES) * job.CELLS * job.CELL_BYTES
        evidence["bytes"] = {
            "cluster_state_bytes": cluster_bytes,
            "apply_response_b64_bytes": apply_bytes,
            "staged_patch_b64_bytes": patch_bytes,
            "total_b64_bytes": apply_bytes + patch_bytes,
            "ratio": round((apply_bytes + patch_bytes) / cluster_bytes, 5),
        }
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()

    out = ROOT / "evidence" / "karyogamy_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "normal_commit": evidence.get("normal_commit", {}).get("outcome"),
        "scenarios": [
            {
                "name": s["name"],
                "crash": s["crash"],
                "intent_status": (s.get("intent_before_recovery") or {}).get("status"),
                "staged_nodes": sorted((s.get("intent_before_recovery") or {}).get("staged", {}).keys()),
                "recovery": s["recovery"].get("outcome"),
                "head_after": s["head_after"]["head"],
                "versions_after": s["head_after"]["versions"],
            }
            for s in evidence.get("scenarios", [])
        ],
        "probes_ok": {v: {n: evidence.get("probes", {}).get(v, {}).get(n, {}).get("digest_ok") for n in NODES} for v in ("v1", "v2", "v3")},
        "head": evidence.get("ledger_final", {}).get("head"),
        "bytes": evidence.get("bytes"),
        "elapsed_ms": evidence.get("elapsed_ms"),
        "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
