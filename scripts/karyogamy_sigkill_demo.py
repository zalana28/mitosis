"""KARYOGAMY real-crash proof: child process killed with SIGKILL mid-commit,
then a SEPARATE recovery process reconciles from durable files + Point state.

Scenarios (same as v5 but with real process death):
  A. SIGKILL after staging only node a  -> fresh process rolls BACK, staged Point deleted.
  B. SIGKILL after both nodes staged    -> fresh process rolls FORWARD, V2 committed.
  C. SIGKILL after versions.json rename -> fresh process sees already-committed (idempotent).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time

os.environ.setdefault("SYNGAMY_CELLS", "2048")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy, ClusterView  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402

NODES = ("a", "b")
LEDGER_DIR = ROOT / "evidence" / "karyogamy_sigkill_ledger"
WORKER = ROOT / "scripts" / "karyogamy_crash_worker.py"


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


def run_worker(job_path: pathlib.Path, action: str, timeout: float = 120.0) -> dict:
    proc = subprocess.run(
        [sys.executable, str(WORKER), str(job_path), action],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    out = proc.stdout.strip().splitlines()
    parsed = None
    if out:
        try:
            parsed = json.loads(out[-1])
        except Exception:  # noqa: BLE001
            parsed = None
    return {
        "action": action,
        "returncode": proc.returncode,
        "terminated_by_signal": proc.returncode < 0,
        "signal": -proc.returncode if proc.returncode < 0 else None,
        "stdout": out[-1] if out else "",
        "stderr": proc.stderr[-400:],
        "parsed": parsed,
    }


def main() -> int:
    started = time.perf_counter()
    txns = {
        "tx-1": {"a": [10], "b": [2, 3]},
        "tx-2": {"a": [7], "b": [8]},
        "tx-3": {"a": [20], "b": [9]},
    }
    orders = {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"], 3: ["tx-1", "tx-2", "tx-3"]}
    oracle = {f"v{v}": {n: digest(build_arena(n, [(t, txns[t]) for t in order])) for n in NODES} for v, order in orders.items()}
    problems: list[str] = []
    evidence: dict = {
        "kind": "karyogamy_sigkill_demo",
        "started_unix": time.time(),
        "nodes": list(NODES),
        "txns": txns,
        "state": {
            "cells_per_node": job.CELLS,
            "cell_bytes": job.CELL_BYTES,
            "cluster_bytes": len(NODES) * job.CELLS * job.CELL_BYTES,
            "oracle_digests": oracle,
            "crash": "real SIGKILL of a commit child process; recovery runs in a separate fresh process",
        },
        "scenarios": [],
    }

    if LEDGER_DIR.exists():
        for old in LEDGER_DIR.iterdir():
            if old.is_file():
                old.unlink()

    p = Plasmogamy(name="kcrash")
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
        warms = {n: {"name": p.warms[n]["name"], "machine_id": p.warms[n]["machine_id"]} for n in NODES}
        common = {"ledger_dir": str(LEDGER_DIR), "warms": warms, "markers": p.markers, "nonces": p.nonces}

        def apply_patches(base_state: dict, txn_id: str) -> dict:
            run = p.apply_transaction(base_state, txn_id, txns[txn_id])
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error") or sorted(rec.get("changed_cells", [])) != sorted(txns[txn_id].get(n, [])):
                    problems.append(f"apply {txn_id}/{n} bad")
                if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True or rec.get("warm_key_absent") is not True:
                    problems.append(f"apply {txn_id}/{n} inheritance bad")
            return {n: run["nodes"][n]["changed"] for n in NODES}

        # Normal V1 commit in-process.
        patches1 = apply_patches(k.state_of(0), "tx-1")
        res1 = k.commit(0, patches1, version=1, expect=oracle["v1"])
        if res1.get("outcome") != "committed" or k.head()["head"] != 1:
            problems.append("normal V1 commit failed")

        def crash_scenario(name: str, base_version: int, version: int, txn_id: str, failpoint: str, expected_outcome: str, expected_head: int) -> None:
            patches = apply_patches(k.state_of(base_version), txn_id)
            job_data = {
                **common,
                "base_version": base_version,
                "version": version,
                "patches": patches,
                "expect": oracle[f"v{version}"],
                "failpoint": failpoint,
            }
            job_path = LEDGER_DIR / f"job-{name}.json"
            job_path.write_text(json.dumps(job_data, indent=2) + "\n")
            commit_child = run_worker(job_path, "commit")
            if not commit_child["terminated_by_signal"] or commit_child["signal"] != 9:
                problems.append(f"{name}: commit child was not SIGKILLed (rc={commit_child['returncode']})")
            intent = k.ledger.load_intent()
            if intent:
                (LEDGER_DIR / f"intent-{name}-before-recovery.json").write_text(json.dumps(intent, indent=2) + "\n")
            head_before = k.head()
            recover_child = run_worker(job_path, "recover")
            if recover_child["returncode"] != 0 or not recover_child["parsed"]:
                problems.append(f"{name}: recovery process failed rc={recover_child['returncode']}")
            rec = (recover_child["parsed"] or {}).get("result", {})
            head_after = k.head()
            staged_check = None
            if expected_outcome == "rolled-back":
                staged_check = []
                for item in rec.get("removed_points", []):
                    try:
                        pt = p.client.point.get(item["point_id"])
                        staged_check.append({"point_id": item["point_id"], "exists": True, "ready": pt.ready})
                    except Exception as exc:  # noqa: BLE001
                        staged_check.append({"point_id": item["point_id"], "exists": False, "error": type(exc).__name__})
                if any(x.get("exists") for x in staged_check):
                    problems.append(f"{name}: rolled-back staged point still exists")
            if rec.get("outcome") != expected_outcome:
                problems.append(f"{name}: recovery outcome {rec.get('outcome')} != {expected_outcome}")
            if head_after["head"] != expected_head:
                problems.append(f"{name}: head after {head_after['head']} != {expected_head}")
            evidence["scenarios"].append(
                {
                    "name": name,
                    "failpoint": failpoint,
                    "commit_child": commit_child,
                    "intent_before_recovery": intent,
                    "recovery_process": recover_child,
                    "recovery_result": rec,
                    "head_before": {"head": head_before["head"], "versions": head_before["versions"]},
                    "head_after": {"head": head_after["head"], "versions": head_after["versions"]},
                    "staged_point_check": staged_check,
                }
            )

        crash_scenario("A-sigkill-after-first-stage", 1, 2, "tx-2", "after_stage_a", "rolled-back", 1)
        crash_scenario("B-sigkill-after-prepared", 1, 2, "tx-2", "after_prepared", "rolled-forward", 2)
        crash_scenario("C-sigkill-after-publish", 2, 3, "tx-3", "after_publish", "already-committed", 3)

        # Probe V2 (recovered) and V3 (published) with fresh forks.
        probes = {}
        for version in (2, 3):
            probe = p.probe_state(k.state_of(version), expect=oracle[f"v{version}"])
            probes[f"v{version}"] = {n: {k2: probe[n].get(k2) for k2 in ("digest", "digest_ok", "marker_ok", "boot_nonce_ok", "warm_key_on_disk", "error") if k2 in probe[n]} for n in NODES}
            for n in NODES:
                if probe[n].get("digest_ok") is not True or probe[n].get("marker_ok") is not True or probe[n].get("boot_nonce_ok") is not True:
                    problems.append(f"probe v{version}/{n} failed")
        evidence["probes"] = probes
        evidence["ledger_final"] = k.head()
        evidence["ledger_versions"] = k.ledger.load_versions()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = p.inventory()
    finally:
        evidence["teardown"] = p.teardown()
        p.close()

    out = ROOT / "evidence" / "karyogamy_sigkill_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "scenarios": [
            {
                "name": s["name"],
                "commit_child_rc": s["commit_child"]["returncode"],
                "commit_child_signal": s["commit_child"]["signal"],
                "intent_status": (s.get("intent_before_recovery") or {}).get("status"),
                "recovery_process_rc": s["recovery_process"]["returncode"],
                "outcome": s["recovery_result"].get("outcome"),
                "head_after": s["head_after"]["head"],
                "versions_after": s["head_after"]["versions"],
            }
            for s in evidence.get("scenarios", [])
        ],
        "probes_ok": {v: {n: evidence.get("probes", {}).get(v, {}).get(n, {}).get("digest_ok") for n in NODES} for v in ("v2", "v3")},
        "head": evidence.get("ledger_final", {}).get("head"),
        "elapsed_ms": evidence.get("elapsed_ms"),
        "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
