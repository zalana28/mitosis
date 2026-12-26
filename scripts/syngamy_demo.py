"""SYNGAMY live proof: fork → mutate → dirty diff → OCC conflict → merge → new Point.

Run on the controller inside the lab (VIRTAX_API / VIRTAX_API_KEY set):

    python3 scripts/syngamy_demo.py

Four transactions fork from the same 64 MiB state Point and mutate cells.
tx-3 conflicts with tx-0 on cell 11. Non-conflicting diffs are patched into a
fresh VM forked from V0 and captured as V1; tx-3 is rebased from V1 and merged
into V2. V2 is forked once more and its full 64 MiB digest is compared against
a serial oracle computed here in the controller.
"""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.syngamy import Syngamy  # noqa: E402


def build_arena(writes: list[tuple[str, list[int]]]) -> bytearray:
    arena = bytearray(job.CELLS * job.CELL_BYTES)
    cell_bytes = job.CELL_BYTES
    for i in range(job.CELLS):
        arena[i * cell_bytes : (i + 1) * cell_bytes] = job.initial_cell(i)
    for txn, cells in writes:
        for c in cells:
            arena[c * cell_bytes : (c + 1) * cell_bytes] = job.make_cell(c, txn)
    return arena


def digest(arena: bytearray) -> str:
    return hashlib.sha256(arena).hexdigest()


def validate_changed(record: dict, expected_cells: list[int]) -> list[str]:
    problems: list[str] = []
    if record.get("error"):
        problems.append(f"error: {record['error']}")
    changed = record.get("changed", [])
    got = {c["cell"] for c in changed}
    if got != set(expected_cells):
        problems.append(f"changed cells {sorted(got)} != written {sorted(expected_cells)}")
    if record.get("unexpected_changed"):
        problems.append(f"unexpected changed cells {record['unexpected_changed']}")
    if record.get("missing_changed"):
        problems.append(f"missing changed cells {record['missing_changed']}")
    for c in changed:
        try:
            data = base64.b64decode(c["data"], validate=True)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"cell {c.get('cell')}: bad b64 {exc}")
            continue
        if len(data) != job.CELL_BYTES:
            problems.append(f"cell {c.get('cell')}: wrong length {len(data)}")
        if c["offset"] != c["cell"] * job.CELL_BYTES:
            problems.append(f"cell {c.get('cell')}: bad offset")
        if job.cell_hash(data) != c["hash"]:
            problems.append(f"cell {c.get('cell')}: hash mismatch")
    return problems


def main() -> int:
    started = time.perf_counter()
    txns = [
        {"id": "tx-0", "writes": [10, 11, 12]},
        {"id": "tx-1", "writes": [20, 21, 22]},
        {"id": "tx-2", "writes": [30, 31, 32]},
        {"id": "tx-3", "writes": [11, 40, 41]},
    ]

    # Serial oracle, computed here in the controller.
    initial = build_arena([])
    oracle_v0 = digest(initial)
    oracle_v1 = digest(build_arena([(t["id"], t["writes"]) for t in txns[:3]]))
    oracle_v2 = digest(build_arena([(t["id"], t["writes"]) for t in txns]))

    s = Syngamy(name="syngamy")
    evidence: dict = {
        "kind": "syngamy_demo",
        "started_unix": time.time(),
        "txns": txns,
        "state": {
            "cells": job.CELLS,
            "cell_bytes": job.CELL_BYTES,
            "data_bytes": job.CELLS * job.CELL_BYTES,
            "oracle_digests": {"v0": oracle_v0, "v1": oracle_v1, "v2": oracle_v2},
            "conflict": {"cell": 11, "between": ["tx-0", "tx-3"]},
        },
    }
    problems: list[str] = []

    try:
        warm = s.provision_warm(str(ROOT / "demo" / "arena_job.py"))
        evidence["warm"] = warm
        marker = warm["health"]["memory_marker"]
        nonce = warm["health"]["boot_nonce"]
        if warm["health"]["data_sha256"] != oracle_v0:
            problems.append("warm digest does not match oracle v0")

        v0 = s.capture_base()
        evidence["versions"] = [v0]
        if v0["digest"] != oracle_v0:
            problems.append("V0 digest mismatch")

        # 1. Execute all four transactions concurrently against V0.
        t0 = time.perf_counter()

        def run_txn(txn):
            return s.apply_transaction(
                v0["point_id"], txn["id"], txn["writes"],
                expect_marker=marker, expect_boot_nonce=nonce,
            )

        with ThreadPoolExecutor(max_workers=len(txns)) as pool:
            records = list(pool.map(run_txn, txns))
        for txn, rec in zip(txns, records):
            problems.extend(f"{txn['id']}: {p}" for p in validate_changed(rec, txn["writes"]))
            if rec.get("marker_ok") is not True or rec.get("boot_nonce_ok") is not True:
                problems.append(f"{txn['id']}: marker/nonce not inherited")
            if rec.get("warm_key_absent") is not True:
                problems.append(f"{txn['id']}: arena key not absent")
        evidence["parallel_apply"] = {"wall_ms": round((time.perf_counter() - t0) * 1000, 2), "records": records}

        # 2. OCC commit: non-conflicting txns merge into V1, conflicts are rebased.
        by_id = {r["txn"]: r for r in records}
        committed_cells: set[int] = set()
        batch: list[dict] = []
        conflicts: list[dict] = []
        commit_order: list[str] = []
        for txn in txns:
            cells = set(txn["writes"])
            if cells & committed_cells:
                conflicts.append({"txn": txn["id"], "cells": sorted(cells & committed_cells), "against": sorted(committed_cells & cells)})
                continue
            committed_cells |= cells
            commit_order.append(txn["id"])
            batch.extend(by_id[txn["id"]]["changed"])

        v1 = s.merge_patches(
            v0["point_id"], batch, version=1, expect_digest=oracle_v1, expect_marker=marker, expect_boot_nonce=nonce
        )
        evidence["v1_merge"] = {"committed": commit_order, "cells": sorted(committed_cells), "record": v1}
        if v1.get("error") or v1.get("digest_ok") is not True or v1.get("applied") != len(batch) or v1.get("rejected"):
            problems.append(f"V1 merge failed: {v1.get('error') or v1.get('digest_after')}")
        evidence["versions"].append({"version": 1, "point_id": v1.get("point_id"), "digest": v1.get("digest_after")})

        # 3. Rebase each conflicting txn on the latest merged Point and merge again.
        latest = v1
        retries = []
        for index, conflict in enumerate(conflicts, start=1):
            txn = next(t for t in txns if t["id"] == conflict["txn"])
            rec = s.apply_transaction(latest["point_id"], txn["id"], txn["writes"], expect_marker=marker, expect_boot_nonce=nonce)
            problems.extend(f"retry {txn['id']}: {p}" for p in validate_changed(rec, txn["writes"]))
            expected_digest = oracle_v2 if index == len(conflicts) else oracle_v1  # one conflict in this demo
            merged = s.merge_patches(
                latest["point_id"], rec["changed"], version=1 + index, expect_digest=expected_digest,
                expect_marker=marker, expect_boot_nonce=nonce,
            )
            if merged.get("error") or merged.get("digest_ok") is not True or merged.get("rejected"):
                problems.append(f"retry merge failed: {merged.get('error') or merged.get('digest_after')}")
            retries.append({"txn": txn["id"], "conflict_cells": conflict["cells"], "apply": rec, "merge": merged})
            latest = merged
            evidence["versions"].append({"version": merged.get("version"), "point_id": merged.get("point_id"), "digest": merged.get("digest_after")})
        evidence["conflicts"] = conflicts
        evidence["retries"] = retries

        # 4. Fork the final Point once and verify its whole 64 MiB digest.
        probe = s.probe_point(latest["point_id"], expect_marker=marker, expect_boot_nonce=nonce)
        evidence["final_probe"] = probe
        if probe.get("error") or probe.get("digest") != oracle_v2:
            problems.append(f"final probe digest mismatch: {probe.get('digest')} != {oracle_v2}")
        if probe.get("marker_ok") is not True or probe.get("boot_nonce_ok") is not True:
            problems.append("final probe marker/nonce mismatch")

        # 5. Accounting.
        apply_bytes = sum(r.get("bytes_sent", 0) for r in records)
        retry_bytes = sum(r["apply"].get("bytes_sent", 0) for r in retries)
        merge_bytes = sum(len(c["data"]) for c in batch) + sum(len(c["data"]) for r in retries for c in r["apply"]["changed"])
        state_bytes = job.CELLS * job.CELL_BYTES
        evidence["bytes"] = {
            "state_bytes": state_bytes,
            "apply_response_b64_bytes": apply_bytes + retry_bytes,
            "merge_patch_b64_bytes": merge_bytes,
            "total_b64_bytes": apply_bytes + retry_bytes + merge_bytes,
            "ratio": round((apply_bytes + retry_bytes + merge_bytes) / state_bytes, 5),
        }
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        evidence["inventory_before_teardown"] = s.inventory()
    finally:
        evidence["teardown"] = s.teardown()
        s.close()

    out = ROOT / "evidence" / "syngamy_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {
        "ok": evidence.get("ok"),
        "problems": evidence.get("problems"),
        "warm_total_ms": evidence.get("warm", {}).get("total_ms"),
        "parallel_apply_wall_ms": evidence.get("parallel_apply", {}).get("wall_ms"),
        "v0_point": evidence["versions"][0]["point_id"] if evidence.get("versions") else None,
        "v1_point": evidence["versions"][1]["point_id"] if len(evidence.get("versions", [])) > 1 else None,
        "v1_digest_ok": evidence.get("v1_merge", {}).get("record", {}).get("digest_ok"),
        "conflicts": evidence.get("conflicts"),
        "versions": len(evidence.get("versions", [])),
        "final_probe_digest": evidence.get("final_probe", {}).get("digest"),
        "oracle_v2": oracle_v2,
        "bytes": evidence.get("bytes"),
        "elapsed_ms": evidence.get("elapsed_ms"),
        "teardown": evidence.get("teardown"),
    }
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
