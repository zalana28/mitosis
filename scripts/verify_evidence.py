"""Independent offline verifier for MITOSIS evidence.

No Virtax cluster needed. Rebuilds the deterministic 128 MiB dataset from the
public seed, recomputes every expected answer, and checks every run, lineage
node, descendant check and cold baseline in evidence/.

Usage:  python3 scripts/verify_evidence.py [evidence_dir]
Exit 0 if every check passes, 1 otherwise.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "src"))
import job  # noqa: E402
from mitosis.ledger_crypto import mac_valid, verify_bytes, write_message  # noqa: E402
from mitosis.meiosis import child_patch, merge3  # noqa: E402
from mitosis.precog import LFUPredictor, make_trace, stats, trace_sha256  # noqa: E402
from mitosis.evolve import Search, gamete, offline_sweep, verdict_of  # noqa: E402

KNOWN_SHA256 = "b84c11a760f70ab2867c3ddd976881839a361c8a2825811a46cf72348febaaef"
CHECKS = 0
FAILURES: list[str] = []


def check(condition, message: str) -> bool:
    global CHECKS
    CHECKS += 1
    if not condition:
        FAILURES.append(message)
    return bool(condition)


def load(path: pathlib.Path):
    return json.loads(path.read_text())


def verify_run(path: pathlib.Path, oracle: dict) -> dict:
    run = load(path)
    tag = path.name
    n = run["items"]
    check(run["verification"]["ok"] is True, f"{tag}: verification.ok is not true")
    check(run["verification"]["checked"] == n, f"{tag}: checked {run['verification']['checked']} != {n}")
    check(run["verification"]["passed"] == n, f"{tag}: passed != items")
    check(run["verification"]["failed"] == 0, f"{tag}: failed != 0")

    proof = run["proof"]
    warm_health = run["warm"]["health"]
    check(proof["marker"] == warm_health["memory_marker"], f"{tag}: proof marker differs from warm health")
    check(proof["boot_nonce"] == warm_health["boot_nonce"], f"{tag}: proof nonce differs from warm health")
    check(proof["data_sha256"] == KNOWN_SHA256, f"{tag}: data_sha256 mismatch")
    check(warm_health["data_bytes"] == job.DATA_BYTES, f"{tag}: data_bytes mismatch")
    for field in ("markers_match", "boot_nonces_match", "warm_key_absent", "all_workers_ok"):
        check(proof.get(field) is True, f"{tag}: proof.{field} is not true")
    if "descendant_points" in proof:  # the first run predates the lineage feature
        check(proof["descendant_points"] is True, f"{tag}: descendant_points not true")

    # Every result must equal the oracle recomputed here, in original item order.
    results = run["results"]
    check(len(results) == n, f"{tag}: results length {len(results)} != {n}")
    seen = set()
    for i, entry in enumerate(results):
        check(entry is not None, f"{tag}: missing result index {i}")
        if entry is None:
            continue
        check(entry["index"] == i, f"{tag}: result {i} carries index {entry['index']}")
        seen.add(entry["index"])
        expected = job.solve(oracle, i)
        check(entry["value"] == expected, f"{tag}: oracle mismatch at item {i}")
        check(0 <= entry["worker"] < run["workers"], f"{tag}: result {i} has bad worker")
    check(seen == set(range(n)), f"{tag}: result indices incomplete")

    # Every worker's reported results agree with the flattened table and are
    # covered by exactly one worker; all workers report the same inherited marker.
    per_worker = run["per_worker"]
    check(len(per_worker) == run["workers"], f"{tag}: per_worker count != workers")
    covered = 0
    for record in per_worker:
        w = record["worker"]
        check("error" not in record, f"{tag}: worker {w} has an error")
        check(record.get("marker") == proof["marker"], f"{tag}: worker {w} marker mismatch")
        check(record.get("boot_nonce") == proof["boot_nonce"], f"{tag}: worker {w} boot nonce mismatch")
        check(record.get("warm_key_absent") is True, f"{tag}: worker {w} warm key not absent")
        check(bool(record.get("descendant_point")) == ("descendant_points" in proof and proof["descendant_points"]),
              f"{tag}: worker {w} descendant point presence mismatch")
        for item in record.get("results", []):
            idx = item["index"]
            check(results[idx]["value"] == item["value"], f"{tag}: worker {w} value disagrees for {idx}")
            check(results[idx]["worker"] == w, f"{tag}: worker {w} attribution disagrees for {idx}")
            covered += 1
    check(covered == n, f"{tag}: per-worker results cover {covered} of {n} items")

    fi = proof.get("fault_injection")
    if fi:
        check(fi["requested"] is True, f"{tag}: fault injection requested false")
        check(fi["triggered"] is True, f"{tag}: injected loss never triggered")
        check(fi["recovered"] is True, f"{tag}: injected loss not recovered")
        recovered = [r for r in per_worker if r.get("recovered")]
        check(len(recovered) == 1 and recovered[0]["worker"] == fi["worker"], f"{tag}: no recovered worker record")
        if recovered:
            check(len(recovered[0].get("previous_attempts", [])) >= 1, f"{tag}: missing previous attempt record")

    return run


def verify_lineage(path: pathlib.Path, oracle: dict, runs: list[dict]) -> int:
    if not path.exists():
        return 0
    nodes = load(path)
    known_markers = {r["proof"]["marker"] for r in runs}
    known_nonces = {r["proof"]["boot_nonce"] for r in runs}
    children = {n["child_point"]: n for n in nodes if n.get("child_point")}
    prev = None
    count = 0
    for node in nodes:
        g = node.get("generation", 1)
        check("error" not in node, f"lineage {node.get('id')}: error")
        check(node.get("marker") in known_markers, f"lineage {node.get('id')}: unknown marker")
        check(node.get("boot_nonce") in known_nonces, f"lineage {node.get('id')}: unknown boot nonce")
        check(node.get("marker_ok") is True, f"lineage {node.get('id')}: marker_ok not true")
        check(node.get("boot_nonce_ok") is True, f"lineage {node.get('id')}: boot_nonce_ok not true")
        check(node.get("warm_key_absent") is True, f"lineage {node.get('id')}: warm key not absent")
        if node.get("item") is not None:
            check(node.get("verified") is True, f"lineage {node.get('id')}: item not verified")
            check(node.get("value") == job.solve(oracle, node["item"]), f"lineage {node.get('id')}: oracle mismatch")
        check(bool(node.get("child_point")), f"lineage {node.get('id')}: missing child Point")
        parent = children.get(node.get("parent_point"))
        expected_gen = (parent.get("generation", 1) + 1) if parent else 1
        check(g == expected_gen, f"lineage {node.get('id')}: generation {g} != {expected_gen}")
        prev = node
        count += 1
    return count


def main() -> int:
    evidence = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "evidence"
    oracle = {"data": job.dataset_bytes()}
    check(hashlib.sha256(oracle["data"]).hexdigest() == KNOWN_SHA256, "oracle dataset digest mismatch")

    run_paths = sorted(p for p in evidence.glob("run-*.json"))
    check(bool(run_paths), "no run-*.json files found")
    runs = []
    for path in run_paths:
        runs.append(verify_run(path, oracle))

    lineage_count = verify_lineage(evidence / "lineage.json", oracle, runs)

    dc = evidence / "descendant_check.json"
    if dc.exists():
        node = load(dc)
        check(node["kind"] == "descendant_check", "descendant_check: wrong kind")
        check(node["health"]["ok"] is True, "descendant_check: health not ok")
        check(node["health"]["pid"] == 1, "descendant_check: pid not 1")
        check(node["health"]["memory_marker"] in {r["proof"]["marker"] for r in runs},
              "descendant_check: marker not from a recorded run")
        check(node["health"]["boot_nonce"] in {r["proof"]["boot_nonce"] for r in runs},
              "descendant_check: boot nonce not from a recorded run")
        check(node["health"]["data_bytes"] == job.DATA_BYTES, "descendant_check: dataset bytes mismatch")
        check(node["health"]["data_sha256"] == KNOWN_SHA256, "descendant_check: dataset sha mismatch")

    pg_path = evidence / "plasmogamy_demo.json"
    plasma_nodes = 0
    if pg_path.exists():
        pg = load(pg_path)
        check(pg.get("kind") == "plasmogamy_demo", "plasmogamy: wrong kind")
        check(pg.get("ok") is True and not pg.get("problems"), "plasmogamy: ok/problems not clean")
        cells = pg["state"]["cells_per_node"]
        cell_bytes = pg["state"]["cell_bytes"]
        nodes = pg["nodes"]
        txns = {t["id"]: t for t in pg["txns"]}

        def syngamy_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def syngamy_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = syngamy_cell(i, "initial")
            for tid in order:
                for c in txns[tid]["writes"].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = syngamy_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        committed = pg["v1_merge"]["committed"]
        orders = {0: [], 1: list(committed)}
        for i, rt in enumerate(pg["retries"], start=2):
            orders[i] = orders[i - 1] + [rt["txn"]]
        for version, order in orders.items():
            vrec = next((v for v in pg["versions"] if v["version"] == version), None)
            check(vrec is not None, f"plasmogamy: version {version} missing")
            if not vrec:
                continue
            for node in nodes:
                expected = syngamy_digest(node, order)
                check(vrec["nodes"][node]["digest"] == expected, f"plasmogamy: v{version}/{node} digest != oracle")
        for node in nodes:
            check(pg["final_probe"][node].get("digest_ok") is True, f"plasmogamy: final probe {node} digest_ok")
            check(pg["final_probe"][node].get("marker_ok") is True, f"plasmogamy: final probe {node} marker")
            check(pg["final_probe"][node].get("boot_nonce_ok") is True, f"plasmogamy: final probe {node} nonce")
            check(pg["final_probe"][node].get("warm_key_on_disk") is False, f"plasmogamy: final probe {node} key present")
        # Read-write conflicts: both conflicts must exist, observe the pre-commit
        # cell hash before rebase and the committed cell hash after rebase.
        reasons = [r for c in pg["conflicts"] for r in c["reasons"]]
        check(len(pg["conflicts"]) == 2, "plasmogamy: expected 2 conflicts")
        check(all(r["kind"] == "read-write" for r in reasons) and len(reasons) == 2, "plasmogamy: conflicts not read-write")
        for rt in pg["retries"]:
            txn = txns[rt["txn"]]
            for node, reads in txn["reads"].items():
                cell = reads[0]
                initial_hash = hashlib.blake2b(syngamy_cell(cell, "initial"), digest_size=16).hexdigest()
                source = next(t["id"] for t in pg["txns"] if cell in t["writes"].get(node, []))
                committed_hash = hashlib.blake2b(syngamy_cell(cell, source), digest_size=16).hexdigest()
                check(rt["reads_initial"][node][0]["hash"] == initial_hash, f"plasmogamy: {rt['txn']} initial read hash")
                check(rt["reads_rebased"][node][0]["hash"] == committed_hash, f"plasmogamy: {rt['txn']} rebased read hash")
        check(pg["bytes"]["ratio"] < 0.01, "plasmogamy: bytes ratio not tiny")
        plasma_nodes = len(nodes)

    karyo_versions = 0
    k_path = evidence / "karyogamy_demo.json"
    if k_path.exists():
        k = load(k_path)
        check(k.get("kind") == "karyogamy_demo", "karyogamy: wrong kind")
        check(k.get("ok") is True and not k.get("problems"), "karyogamy: ok/problems not clean")
        cells = k["state"]["cells_per_node"]
        cell_bytes = k["state"]["cell_bytes"]
        nodes = k["nodes"]
        txns = k["txns"]

        def k_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def k_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = k_cell(i, "initial")
            for tid in order:
                for c in txns[tid].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = k_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        orders = {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"], 3: ["tx-1", "tx-2", "tx-3"]}
        ledger = k["ledger_versions"]
        check(ledger.get("head") == 3, "karyogamy: final head != 3")
        check(sorted(ledger["versions"].keys()) == ["0", "1", "2", "3"], "karyogamy: versions missing")
        for version, order in orders.items():
            rec = ledger["versions"].get(str(version))
            check(rec is not None, f"karyogamy: version {version} missing")
            if not rec:
                continue
            check(rec.get("protocol") == "karyogamy-2pc", f"karyogamy: v{version} wrong protocol")
            for node in nodes:
                expected = k_digest(node, order)
                check(k["state"]["oracle_digests"][f"v{version}"][node] == expected, f"karyogamy: oracle v{version}/{node} mismatch")
                check(rec["nodes"][node]["digest"] == expected, f"karyogamy: ledger v{version}/{node} digest != oracle")
        expected_scenarios = [
            ("A-crash-after-first-stage", "rolled-back", 1, 1, [0, 1], "preparing", ["a"]),
            ("B-crash-after-both-staged", "rolled-forward", 1, 2, [0, 1, 2], "prepared", ["a", "b"]),
            ("C-crash-after-publish", "already-committed", 3, 3, [0, 1, 2, 3], "prepared", ["a", "b"]),
        ]
        check(len(k.get("scenarios", [])) == 3, "karyogamy: expected 3 crash scenarios")
        for scen, (name, outcome, head_before, head_after, versions, status, staged_nodes) in zip(k.get("scenarios", []), expected_scenarios):
            check(scen["name"] == name, f"karyogamy: scenario order/name {scen['name']}")
            check(scen["recovery"]["outcome"] == outcome, f"karyogamy: {name} recovery {scen['recovery']['outcome']}")
            check(scen["head_after"]["head"] == head_after and scen["head_after"]["versions"] == versions, f"karyogamy: {name} head after")
            check(scen["head_before"]["head"] == head_before, f"karyogamy: {name} head before")
            check(scen["intent_before_recovery"]["status"] == status, f"karyogamy: {name} intent status")
            check(sorted(scen["intent_before_recovery"]["staged"].keys()) == staged_nodes, f"karyogamy: {name} staged nodes")
            if outcome == "rolled-back":
                check(len(scen["recovery"].get("removed_points", [])) == 1, "karyogamy: rollback did not remove staged point")
                check(all(item.get("exists") is False for item in scen.get("staged_point_check", [])), "karyogamy: rolled-back point still exists")
                check(scen["recovery"].get("missing_nodes") == ["b"], "karyogamy: rollback missing_nodes")
        for version in ("v1", "v2", "v3"):
            for node in nodes:
                probe = k["probes"][version][node]
                check(probe.get("digest_ok") is True, f"karyogamy: probe {version}/{node} digest")
                check(probe.get("marker_ok") is True, f"karyogamy: probe {version}/{node} marker")
                check(probe.get("boot_nonce_ok") is True, f"karyogamy: probe {version}/{node} nonce")
                check(probe.get("warm_key_on_disk") is False, f"karyogamy: probe {version}/{node} key")
        check(k["bytes"]["ratio"] < 0.01, "karyogamy: bytes ratio not tiny")
        karyo_versions = len(orders)

    sigkill_scenarios = 0
    ks_path = evidence / "karyogamy_sigkill_demo.json"
    if ks_path.exists():
        ks = load(ks_path)
        check(ks.get("kind") == "karyogamy_sigkill_demo", "sigkill: wrong kind")
        check(ks.get("ok") is True and not ks.get("problems"), "sigkill: ok/problems not clean")
        cells = ks["state"]["cells_per_node"]
        cell_bytes = ks["state"]["cell_bytes"]
        nodes = ks["nodes"]
        txns = ks["txns"]

        def ks_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def ks_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = ks_cell(i, "initial")
            for tid in order:
                for c in txns[tid].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = ks_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        ks_orders = {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"], 3: ["tx-1", "tx-2", "tx-3"]}
        ledger = ks["ledger_versions"]
        check(ledger.get("head") == 3, "sigkill: final head != 3")
        check(sorted(ledger["versions"].keys()) == ["0", "1", "2", "3"], "sigkill: versions missing")
        for version, order in ks_orders.items():
            rec = ledger["versions"].get(str(version))
            check(rec is not None, f"sigkill: version {version} missing")
            if rec:
                check(rec.get("protocol") == "karyogamy-2pc", f"sigkill: v{version} protocol")
                for node in nodes:
                    expected = ks_digest(node, order)
                    check(ks["state"]["oracle_digests"][f"v{version}"][node] == expected, f"sigkill: oracle v{version}/{node}")
                    check(rec["nodes"][node]["digest"] == expected, f"sigkill: ledger v{version}/{node} != oracle")
        expected_scen = [
            ("A-sigkill-after-first-stage", "rolled-back", 1, 1, [0, 1], "preparing"),
            ("B-sigkill-after-prepared", "rolled-forward", 1, 2, [0, 1, 2], "prepared"),
            ("C-sigkill-after-publish", "already-committed", 3, 3, [0, 1, 2, 3], "prepared"),
        ]
        check(len(ks.get("scenarios", [])) == 3, "sigkill: expected 3 scenarios")
        for scen, (name, outcome, hb, ha, versions, status) in zip(ks.get("scenarios", []), expected_scen):
            check(scen["name"] == name, f"sigkill: scenario {scen['name']}")
            check(scen["commit_child"]["returncode"] == -9 and scen["commit_child"]["signal"] == 9, f"sigkill: {name} child not SIGKILLed")
            check(scen["commit_child"]["terminated_by_signal"] is True, f"sigkill: {name} not terminated")
            check(scen["recovery_process"]["returncode"] == 0, f"sigkill: {name} recovery process failed")
            check(scen["recovery_result"].get("outcome") == outcome, f"sigkill: {name} outcome {scen['recovery_result'].get('outcome')}")
            check(scen["head_before"]["head"] == hb, f"sigkill: {name} head before")
            check(scen["head_after"]["head"] == ha and scen["head_after"]["versions"] == versions, f"sigkill: {name} head after")
            check((scen.get("intent_before_recovery") or {}).get("status") == status, f"sigkill: {name} intent status")
            if outcome == "rolled-back":
                check(len(scen["recovery_result"].get("removed_points", [])) == 1, "sigkill: rollback didn't remove staged point")
                check(all(x.get("exists") is False for x in scen.get("staged_point_check", [])), "sigkill: rolled-back point exists")
            sigkill_scenarios += 1
        for version in ("v2", "v3"):
            for node in nodes:
                probe = ks["probes"][version][node]
                check(probe.get("digest_ok") is True, f"sigkill: probe {version}/{node} digest")
                check(probe.get("marker_ok") is True, f"sigkill: probe {version}/{node} marker")
                check(probe.get("boot_nonce_ok") is True, f"sigkill: probe {version}/{node} nonce")

    meiosis_child = 0
    me_path = evidence / "meiosis_demo.json"
    if me_path.exists():
        me = load(me_path)
        check(me.get("kind") == "meiosis_demo", "meiosis: wrong kind")
        check(me.get("ok") is True and not me.get("problems"), "meiosis: ok/problems not clean")
        cells = me["state"]["cells_per_node"]
        cell_bytes = me["state"]["cell_bytes"]
        nodes = me["nodes"]
        txns = me["txns"]

        def me_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def me_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = me_cell(i, "initial")
            for tid in order:
                for c in txns[tid].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = me_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        orders = {0: [], 1: ["tx-a"], 2: ["tx-b"], 3: ["tx-a", "tx-b"]}
        ledger = me["ledger_versions"]
        check(ledger.get("head") == 3, "meiosis: head != 3")
        for version, order in orders.items():
            rec = ledger["versions"].get(str(version))
            check(rec is not None, f"meiosis: version {version} missing")
            if rec:
                for node in nodes:
                    expected = me_digest(node, order)
                    check(me["state"]["oracle_digests"][f"v{version}"][node] == expected, f"meiosis: oracle v{version}/{node}")
                    check(rec["nodes"][node]["digest"] == expected, f"meiosis: ledger v{version}/{node} != oracle")
        check(ledger["versions"]["1"]["parents"] == [0], "meiosis: V1 parents")
        check(ledger["versions"]["2"]["parents"] == [0], "meiosis: V2 parents")
        check(ledger["versions"]["3"]["parents"] == [1, 2], "meiosis: child parents != [1,2]")
        conflicts = me["merge"]["conflicts"]
        check(len(conflicts) == 1 and conflicts[0]["node"] == "a" and conflicts[0]["cell"] == 6, "meiosis: conflict not exactly a6")
        if conflicts:
            c = conflicts[0]
            check(c["a_hash"] != c["b_hash"], "meiosis: conflict hashes equal")
            check(c["base_hash"] == hashlib.blake2b(me_cell(6, "initial"), digest_size=16).hexdigest(), "meiosis: base hash mismatch")
        da = {(d["cell"], d["choice"]) for d in me["merge"]["decisions"]["a"]}
        db = {(d["cell"], d["choice"]) for d in me["merge"]["decisions"]["b"]}
        check(da == {(5, "left"), (6, "conflict-prefer-right"), (7, "right")}, "meiosis: decisions a")
        check(db == {(1, "left"), (2, "left"), (3, "right")}, "meiosis: decisions b")
        check(me["merge"]["child_commit"]["outcome"] == "committed", "meiosis: child not committed")
        check(me["merge"]["child_commit"]["parents"] == [1, 2], "meiosis: child commit parents")
        for node in nodes:
            probe = me["probe"][node]
            check(probe.get("digest_ok") is True, f"meiosis: probe {node} digest")
            check(probe.get("marker_ok") is True, f"meiosis: probe {node} marker")
            check(probe.get("boot_nonce_ok") is True, f"meiosis: probe {node} nonce")
            check(probe.get("warm_key_on_disk") is False, f"meiosis: probe {node} key")
        check(me["bytes"]["ratio"] < 0.01, "meiosis: bytes ratio not tiny")
        meiosis_child = 1

    ledger_runs = 0
    lg_path = evidence / "ledger_demo.json"
    if lg_path.exists():
        lg = load(lg_path)
        check(lg.get("kind") == "ledger_demo", "ledger: wrong kind")
        check(lg.get("ok") is True and not lg.get("problems"), "ledger: ok/problems not clean")
        cells = lg["state"]["cells_per_node"]
        cell_bytes = lg["state"]["cell_bytes"]
        nodes = lg["nodes"]
        txns = lg["txns"]

        def init_balance(cell: int) -> int:
            return 100000 + (cell * 37) % 1000

        def add_cells(tid: str, node: str) -> list[int]:
            return [a["cell"] for a in txns[tid]["adds"].get(node, [])]

        def ledger_digest(node: str, order: list[str]) -> tuple[str, dict[int, int]]:
            balances = {i: init_balance(i) for i in range(cells)}
            for tid in order:
                for a in txns[tid]["adds"].get(node, []):
                    balances[a["cell"]] = (balances[a["cell"]] + a["delta"]) & ((1 << 64) - 1)
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : i * cell_bytes + 8] = balances[i].to_bytes(8, "little")
            return hashlib.sha256(arena).hexdigest(), balances

        orders = {0: [], 1: ["tx-1", "tx-3"], 2: ["tx-1", "tx-3", "tx-2"], 3: ["tx-1", "tx-3", "tx-2", "tx-4"]}
        ledger = lg["ledger_versions"]
        check(ledger.get("head") == 3, "ledger: head != 3")
        final_balances = {}
        for version, order in orders.items():
            rec = ledger["versions"].get(str(version))
            check(rec is not None, f"ledger: version {version} missing")
            for node in nodes:
                expected_digest, balances = ledger_digest(node, order)
                check(lg["state"]["oracle_digests"][f"v{version}"][node] == expected_digest, f"ledger: oracle v{version}/{node}")
                if rec:
                    check(rec["nodes"][node]["digest"] == expected_digest, f"ledger: ledger v{version}/{node} != oracle")
                if version == 3:
                    final_balances[node] = balances
        # Conflicts: exactly tx-2 on a1 and tx-4 on b2, each read-write.
        got = {(c["txn"], r["node"], tuple(r["cells"]), r["kind"]) for c in lg["conflicts"] for r in c["reasons"]}
        check(("tx-2", "a", (1,), "read-write") in got, "ledger: tx-2 read-write conflict missing")
        check(("tx-4", "b", (2,), "read-write") in got, "ledger: tx-4 read-write conflict missing")
        check(len(lg["conflicts"]) == 2, "ledger: expected 2 conflicts")
        # Readback balances equal the arithmetic oracle.
        for node, cells_wanted in {"a": [1, 4, 6], "b": [2, 3, 5]}.items():
            for cell in cells_wanted:
                gotv = lg["readback"]["balances"][node][str(cell)]
                check(gotv["balance"] == final_balances[node][cell], f"ledger: balance {node}/{cell} != oracle")
                check(gotv["ok"] is True and gotv["hash_ok"] is True, f"ledger: readback {node}/{cell} not ok")
        check(lg["invariant"]["conserved"] is True and lg["invariant"]["initial_total"] == lg["invariant"]["final_total"], "ledger: invariant not conserved")
        for node in nodes:
            probe = lg["probe"][node]
            check(probe.get("digest_ok") is True, f"ledger: probe {node} digest")
            check(probe.get("marker_ok") is True, f"ledger: probe {node} marker")
            check(probe.get("boot_nonce_ok") is True, f"ledger: probe {node} nonce")
        check(lg["bytes"]["ratio"] < 0.05, "ledger: bytes ratio not small")
        ledger_runs += 1

    quorum_runs = 0
    q_path = evidence / "quorum_demo.json"
    if q_path.exists():
        q = load(q_path)
        check(q.get("kind") == "quorum_demo", "quorum: wrong kind")
        check(q.get("ok") is True and not q.get("problems"), "quorum: ok/problems not clean")
        check(len(q.get("replicas", [])) == 3, "quorum: need 3 replicas")
        check(q["commit_v1"].get("outcome") == "committed", "quorum: V1 not committed")
        check(q["replica_heads_after_v1"] == {"r1": 1, "r2": 1, "r3": 1}, "quorum: V1 heads")
        check(q["commit_v2"].get("outcome") == "committed", "quorum: V2 not committed after losing r3")
        check(q["replica_heads_after_v2"] == {"r1": 2, "r2": 2}, "quorum: V2 heads")
        check(len(q.get("kills", [])) == 2 and all(k["returncode"] == -9 for k in q["kills"]), "quorum: replicas not SIGKILLed")
        f = q["fencing"]
        check(f["status"] == 409 and f["body"].get("error") == "stale-term" and f["head_after"] == 2, "quorum: fencing failed")
        g = q["gc"]
        check(g["orphan_gone"] is True and g["orphan_point"] in g["removed"] and g["kept_count"] >= 6, "quorum: orphan GC failed")
        nq = q["noquorum"]
        check("QuorumUnavailable" in (nq.get("commit_error") or ""), "quorum: no-quorum commit did not fail")
        check("QuorumUnavailable" in (nq.get("read_error") or ""), "quorum: no-quorum read did not fail")
        check(nq.get("r1_versions_head") == 2, "quorum: head changed under no quorum")
        check((nq.get("r1_intent") or {}).get("value") is None, "quorum: intent written under no quorum")
        check(q["teardown"].get("errors") == [], "quorum: teardown errors")
        quorum_runs += 1

    repeat_sets = 0
    rep_path = evidence / "repeatability.json"
    if rep_path.exists():
        rep = load(rep_path)
        check(rep.get("kind") == "repeatability", "repeats: wrong kind")
        fm = rep.get("forkmap", [])
        check(len(fm) == 3 and all(x.get("verified") is True for x in fm), "repeats: forkmap 3x verified")
        lg = rep.get("ledger", [])
        check(len(lg) == 3 and all(x.get("ok") is True and x.get("invariant_conserved") is True for x in lg), "repeats: ledger 3x ok+conserved")
        sg = rep.get("sigkill", [])
        check(len(sg) == 3 and all(x.get("ok") is True and x.get("outcomes") == ["rolled-back", "rolled-forward", "already-committed"] and x.get("child_signals") == [9, 9, 9] for x in sg), "repeats: sigkill 3x full outcomes")
        repeat_sets += 3

    crosshost_runs = 0
    qx_path = evidence / "quorum_crosshost_demo.json"
    if qx_path.exists():
        qx = load(qx_path)
        check(qx.get("kind") == "quorum_crosshost_demo", "crosshost: wrong kind")
        check(qx.get("ok") is True and not qx.get("problems"), "crosshost: ok/problems not clean")
        urls = qx.get("replica_urls", [])
        check(len(urls) == 3 and all(u.startswith("https://") for u in urls), "crosshost: 3 https replica urls")
        check(all(x.get("ok") is True for x in qx.get("replica_health_before", [])) and len(qx.get("replica_health_before", [])) == 3, "crosshost: replica health")
        check(qx["commit_v1"].get("outcome") == "committed" and qx["commit_v2"].get("outcome") == "committed", "crosshost: commits")
        check(qx["heads_v1"] == {u: 1 for u in urls}, "crosshost: V1 heads")
        hv2 = qx["heads_v2"]
        check(hv2[urls[0]] == 2 and hv2[urls[1]] == 2 and hv2[urls[2]] is None, "crosshost: V2 heads with r3 offline")
        f = qx["fencing"]
        check(f["status"] == 409 and f["body"].get("error") == "stale-term" and f["head_after"] == 2, "crosshost: fencing")
        g = qx["gc"]
        check(g["orphan_gone"] is True and g["orphan_point"] in g["removed"], "crosshost: GC")
        nq = qx["noquorum"]
        check("QuorumUnavailable" in (nq.get("commit_error") or "") and "QuorumUnavailable" in (nq.get("read_error") or ""), "crosshost: no-quorum errors")
        check(nq.get("r1_versions_head") == 2 and (nq.get("r1_intent") or {}).get("value") is None, "crosshost: no-quorum state")
        check(qx["teardown"].get("errors") == [], "crosshost: teardown")
        crosshost_runs += 1

    sql_runs = 0
    sq_path = evidence / "sql_demo.json"
    if sq_path.exists():
        sq = load(sq_path)
        check(sq.get("kind") == "sql_demo", "sql: wrong kind")
        check(sq.get("ok") is True and not sq.get("problems"), "sql: ok/problems not clean")
        cells = sq["state"]["cells_per_node"]
        cell_bytes = sq["state"]["cell_bytes"]
        nodes = sq["nodes"]
        sqls = sq["sql"]

        def upd(tid):
            out = []
            for sign, amount, node, cell in re.findall(
                r"balance\s*=\s*balance\s*([+-])\s*(\d+)\s+WHERE\s+node\s*=\s*'([ab])'\s+AND\s+id\s*=\s*(\d+)", sqls[tid], re.I
            ):
                out.append((node, int(cell), int(amount) if sign == "+" else -int(amount)))
            return out

        def bal(order, node, cell):
            v = 100000 + (cell * 37) % 1000
            for tid in order:
                for n, c, d in upd(tid):
                    if n == node and c == cell:
                        v = (v + d) & ((1 << 64) - 1)
            return v

        def sql_digest(node, order):
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : i * cell_bytes + 8] = bal(order, node, i).to_bytes(8, "little")
            return hashlib.sha256(arena).hexdigest()

        orders = {0: [], 1: ["tx-1", "tx-3"], 2: ["tx-1", "tx-3", "tx-2"]}
        versions_by = {v["version"]: v for v in sq["versions"]}
        check(sorted(versions_by) == [1, 2], "sql: versions 1 and 2 expected")
        for version, order in orders.items():
            rec = versions_by.get(version)
            for node in nodes:
                expected = sql_digest(node, order)
                check(sq["state"]["oracle_digests"][f"v{version}"][node] == expected, f"sql: oracle v{version}/{node}")
                if rec:
                    check(rec["nodes"][node]["digest"] == expected, f"sql: version v{version}/{node} != oracle")
        got = {(c["txn"], r["node"], tuple(r["cells"]), r["kind"]) for c in sq["conflicts"] for r in c["reasons"]}
        check(len(sq["conflicts"]) == 1 and ("tx-2", "a", (1,), "read-write") in got, "sql: conflict tx-2 a1")
        q = sq["queries"]
        final_order = orders[2]
        check(q["final_a1"]["rows"][0][0] == bal(final_order, "a", 1) == sq["expected"]["a1"], "sql: final a1")
        check(q["final_b2"]["rows"][0][0] == bal(final_order, "b", 2) == sq["expected"]["b2"], "sql: final b2")
        check(q["v1_a1_time_travel"]["rows"][0][0] == bal(orders[1], "a", 1) == sq["expected"]["v1_a1"], "sql: v1 time travel a1")
        total = sum(bal(final_order, n, i) for n in nodes for i in range(cells))
        check(q["final_sum"]["rows"][0][0] == total == sq["expected"]["total"], "sql: SUM total")
        check(q["final_sum"]["scanned"] == cells * len(nodes), "sql: SUM scanned cells")
        for node in nodes:
            probe = sq["probe"][node]
            check(probe.get("digest_ok") is True and probe.get("marker_ok") is True and probe.get("boot_nonce_ok") is True, f"sql: probe {node}")
        check(sq["teardown"].get("errors") == [], "sql: teardown")
        sql_runs += 1

    bft_runs = 0
    bft_path = evidence / "quorum_bft_demo.json"
    if bft_path.exists():
        b = load(bft_path)
        check(b.get("kind") == "quorum_bft", "bft: wrong kind")
        topo = b["topology"]
        check(topo.get("replicas") == 4 and topo.get("honest") == 3 and topo.get("byzantine") == 1, "bft: 4-replica 3 honest + 1 byzantine topology")
        check(topo.get("majority") == 3, "bft: majority must be 3 (=2f+1 for f=1)")
        byz = b["byzantine"]
        check(byz["fake_term"] > 1 and byz["fake_value"]["head"] == 666, "bft: byzantine lie parameters")
        c = b["checks"]
        check(c["forged_write_no_signature_status"] == 403 and c["forged_write_garbage_signature_status"] == 403, "bft: forged writes must be 403")
        check(c["head_after_write_0"] == 0 and c["head_after_write_1"] == 1, "bft: honest head values")
        check(c["intent_read_status"] == "prepared" and c["intent_after_clear"] is None, "bft: intent roundtrip/clear")
        check(c["byzantine_ignored"] is True and c["byzantine_puts_fake_acked"] >= 1 and c["byzantine_gets_served"] >= 1, "bft: byzantine served but ignored")
        check(c["one_honest_down"] == "QuorumUnavailable" and "signed quorum" in c.get("one_honest_down_error", ""), "bft: fail closed with 2 honest + 1 liar")
        check(c["pass"] is True, "bft: checks.pass false")
        # Cryptographic replay: controller RSA signatures on archived writes.
        pub = b.get("controller_public_key")
        recs = b.get("signed_records") or []
        check(bool(pub) and "PUBLIC KEY" in pub, "bft: controller public key archived")
        check(len(recs) >= 4, "bft: signed records archived")
        for rec in recs:
            check(verify_bytes(pub, write_message(rec["key"], rec["term"], rec["value"]), rec.get("sig") or ""),
                  f"bft: controller signature invalid on {rec.get('key')} term {rec.get('term')}")
        check(any(r["key"] == "versions" and (r["value"] or {}).get("head") == 1 for r in recs), "bft: archived signed versions head 1")
        samples = b.get("response_signing_samples") or []
        check(len(samples) == 3, "bft: 3 signed response samples")
        for smp in samples:
            check(mac_valid(smp["secret"], smp["term"], smp["value"], smp["sig"]), f"bft: response HMAC invalid for {smp.get('replica')}")
            check((smp["value"] or {}).get("head") == 1, f"bft: archived response head != 1 for {smp.get('replica')}")
        bft_runs += 1

    bftk_path = evidence / "quorum_bft_karyogamy_demo.json"
    if bftk_path.exists():
        bk = load(bftk_path)
        check(bk.get("kind") == "quorum_bft_karyogamy", "bft-karyo: wrong kind")
        check(bk.get("ok") is True and not bk.get("problems"), "bft-karyo: ok/problems not clean")
        check(bk.get("majority") == 3 and bk["topology"].get("replicas") == 4 and bk["topology"].get("byzantine") == 1, "bft-karyo: 4 replicas majority 3")
        fw = bk["forged_write"]
        check(fw["no_signature_status"] == 403 and fw["garbage_signature_status"] == 403, "bft-karyo: forged writes 403")
        nodes = bk["nodes"]
        txns = bk["txns"]
        cells = bk["state"]["cells_per_node"]
        cell_bytes = bk["state"]["cell_bytes"]

        def bk_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def bk_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = bk_cell(i, "initial")
            for tid in order:
                for c in txns[tid].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = bk_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        orders = {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"]}
        for version, order in orders.items():
            for node in nodes:
                expected = bk_digest(node, order)
                check(bk["state"]["oracle_digests"][f"v{version}"][node] == expected, f"bft-karyo: oracle v{version}/{node}")
        for version in (1, 2):
            rec = bk["commits"][f"v{version}"]
            check(rec.get("outcome") == "committed" and rec.get("head") == version, f"bft-karyo: V{version} commit/head")
            check(rec.get("honest_heads") == {"honest1": version, "honest2": version, "honest3": version}, f"bft-karyo: V{version} honest heads")
            for node in nodes:
                check(rec["state_digests"][node] == bk_digest(node, orders[version]), f"bft-karyo: V{version}/{node} state digest != oracle")
        check(bk["byzantine_ignored"] is True, "bft-karyo: byzantine ignored")
        calls = bk["byzantine_calls"]
        check(calls.get("get", 0) > 0 and calls.get("put", 0) > 0, "bft-karyo: byzantine participated (served lies/fake acks)")
        f = bk["fencing"]
        check(f["status"] == 409 and f["body"].get("error") == "stale-term" and f["head_after"] == 2, "bft-karyo: fencing")
        od = bk["one_honest_down"]
        check(od.get("result") == "QuorumUnavailable" and "signed quorum" in od.get("error", ""), "bft-karyo: fail closed read")
        check(od["honest_heads"]["honest1"] == 2 and od["honest_heads"]["honest2"] == 2 and "error" in od["honest_heads"]["honest3"], "bft-karyo: honest heads before/after loss")
        check(bk["teardown"].get("errors") == [], "bft-karyo: teardown errors")
        # Cryptographic replay of controller signatures + per-replica response HMACs.
        pub = bk.get("controller_public_key")
        recs = bk.get("signed_records") or []
        check(bool(pub) and "PUBLIC KEY" in pub, "bft-karyo: controller public key archived")
        check(len(recs) >= 6, "bft-karyo: signed records archived")
        for rec in recs:
            check(verify_bytes(pub, write_message(rec["key"], rec["term"], rec["value"]), rec.get("sig") or ""),
                  f"bft-karyo: controller signature invalid on {rec.get('key')} term {rec.get('term')}")
        check(any(r["key"] == "versions" and (r["value"] or {}).get("head") == 2 for r in recs), "bft-karyo: archived signed versions head 2")
        samples = bk.get("response_signing_samples") or []
        check(len(samples) == 3, "bft-karyo: 3 signed response samples")
        for smp in samples:
            check(mac_valid(smp["secret"], smp["term"], smp["value"], smp["sig"]), f"bft-karyo: response HMAC invalid for {smp.get('replica')}")
            check((smp["value"] or {}).get("head") == 2, f"bft-karyo: archived response head != 2 for {smp.get('replica')}")
        bft_runs += 1

    bftx_path = evidence / "quorum_bft_crosshost_demo.json"
    if bftx_path.exists():
        bx = load(bftx_path)
        check(bx.get("kind") == "quorum_bft_crosshost_demo", "bft-xhost: wrong kind")
        check(bx.get("ok") is True and not bx.get("problems"), "bft-xhost: ok/problems not clean")
        topo = bx["topology"]
        check(topo.get("replicas") == 4 and topo.get("honest") == 3 and topo.get("byzantine") == 1, "bft-xhost: 4-replica 3 honest + 1 byzantine topology")
        check(bx.get("majority") == 3, "bft-xhost: majority must be 3")
        urls = topo.get("urls", [])
        check(len(urls) == 4 and all(u.startswith("https://") for u in urls) and len(set(urls)) == 4, "bft-xhost: 4 distinct HTTPS host URLs")
        check(len(bx.get("replica_health_before", [])) == 4 and all(h.get("ok") is True for h in bx["replica_health_before"]), "bft-xhost: all 4 hosts healthy before start")
        check(bx["replica_health_before"][3].get("role") == "byzantine", "bft-xhost: host 4 identified as byzantine")
        fw = bx["forged_write"]
        check(fw["no_signature_status"] == 403 and fw["garbage_signature_status"] == 403, "bft-xhost: forged writes 403")
        nodes = bx["nodes"]
        txns = bx["txns"]
        cells = bx["state"]["cells_per_node"]
        cell_bytes = bx["state"]["cell_bytes"]

        def bx_cell(cell: int, txn: str) -> bytes:
            tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
            return (tag * ((cell_bytes + len(tag) - 1) // len(tag)))[:cell_bytes]

        def bx_digest(node: str, order: list[str]) -> str:
            arena = bytearray(cells * cell_bytes)
            for i in range(cells):
                arena[i * cell_bytes : (i + 1) * cell_bytes] = bx_cell(i, "initial")
            for tid in order:
                for c in txns[tid].get(node, []):
                    arena[c * cell_bytes : (c + 1) * cell_bytes] = bx_cell(c, tid)
            return hashlib.sha256(arena).hexdigest()

        orders = {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"]}
        for version, order in orders.items():
            for node in nodes:
                check(bx["state"]["oracle_digests"][f"v{version}"][node] == bx_digest(node, order), f"bft-xhost: oracle v{version}/{node}")
        for version in (1, 2):
            rec = bx["commits"][f"v{version}"]
            check(rec.get("outcome") == "committed" and rec.get("head") == version, f"bft-xhost: V{version} commit/head")
            hh = rec.get("honest_heads", {})
            check(all(hh.get(f"honest{i}", {}).get("status") == 200 and hh.get(f"honest{i}", {}).get("head") == version for i in (1, 2, 3)), f"bft-xhost: V{version} honest host heads")
            for node in nodes:
                check(rec["state_digests"][node] == bx_digest(node, orders[version]), f"bft-xhost: V{version}/{node} state digest != oracle")
        check(bx["byzantine_ignored"] is True, "bft-xhost: byzantine ignored")
        calls = bx.get("byzantine_calls", {})
        check(calls.get("get", 0) > 0 and calls.get("put", 0) > 0, "bft-xhost: byzantine served lies/fake acks")
        f = bx["fencing"]
        check(f["status"] == 409 and f["body"].get("error") == "stale-term" and f["head_after"] == 2, "bft-xhost: fencing")
        od = bx["one_honest_down"]
        check(od.get("result") == "QuorumUnavailable" and "signed quorum" in od.get("error", ""), "bft-xhost: fail closed read")
        hh = od.get("honest_heads", {})
        check(hh.get("honest1", {}).get("status") == 200 and hh.get("honest1", {}).get("head") == 2, "bft-xhost: honest1 head after loss")
        check(hh.get("honest2", {}).get("status") == 200 and hh.get("honest2", {}).get("head") == 2, "bft-xhost: honest2 head after loss")
        check(hh.get("honest3", {}).get("status") == 503, "bft-xhost: honest3 offline 503")
        check(bx.get("offline_honest3", {}).get("status") == 200 and bx.get("online_honest3", {}).get("status") == 200, "bft-xhost: admin offline/online lifecycle")
        check(bx["teardown"].get("errors") == [], "bft-xhost: teardown errors")
        # Cryptographic replay of cross-host signed records and responses.
        pub = bx.get("controller_public_key")
        recs = bx.get("signed_records") or []
        check(bool(pub) and "PUBLIC KEY" in pub, "bft-xhost: controller public key archived")
        check(len(recs) >= 6, "bft-xhost: signed records archived")
        for rec in recs:
            check(verify_bytes(pub, write_message(rec["key"], rec["term"], rec["value"]), rec.get("sig") or ""),
                  f"bft-xhost: controller signature invalid on {rec.get('key')} term {rec.get('term')}")
        check(any(r["key"] == "versions" and (r["value"] or {}).get("head") == 2 for r in recs), "bft-xhost: archived signed versions head 2")
        samples = bx.get("response_signing_samples") or []
        check(len(samples) == 3, "bft-xhost: 3 signed response samples")
        for smp in samples:
            check(mac_valid(smp["secret"], smp["term"], smp["value"], smp["sig"]), f"bft-xhost: response HMAC invalid for {smp.get('replica')}")
            check((smp["value"] or {}).get("head") == 2, f"bft-xhost: archived response head != 2 for {smp.get('replica')}")
        bft_runs += 1

    sqlite_runs = 0
    sq_path = evidence / "sqlite_demo.json"
    if sq_path.exists():
        sq = load(sq_path)
        check(sq.get("kind") == "sqlite_demo", "sqlite: wrong kind")
        check(sq.get("ok") is True and not sq.get("problems"), "sqlite: ok/problems not clean")
        st = sq["state"]
        accounts = st["accounts"]
        part_size = st["partition_accounts"]
        transfers = st["transfers_per_item"]
        max_items = accounts // part_size
        items = list(range(st["items"]))
        total_initial = sum(100_000 + (i * 37) % 1000 for i in range(accounts))
        check(st["initial_total"] == total_initial, "sqlite: initial total")
        check(bool(st.get("sqlite_version")), "sqlite: engine version recorded")

        def sq_oracle(item: int) -> dict:
            part = int(item) % max_items
            base = part * part_size
            balances = {i: 100_000 + (i * 37) % 1000 for i in range(base, base + part_size)}
            for k in range(transfers):
                h = hashlib.sha256(f"MITOSIS/SQLITE/v1/transfer/{item}/{k}".encode()).digest()
                src = base + int.from_bytes(h[0:4], "big") % part_size
                dst = base + int.from_bytes(h[4:8], "big") % part_size
                if src == dst:
                    dst = base + ((dst - base + 1) % part_size)
                amount = 1 + int.from_bytes(h[8:12], "big") % 500
                balances[src] -= amount
                balances[dst] += amount
            rows = sorted(balances.items())
            return {
                "item": int(item), "partition": base, "transfers": transfers,
                "partition_sum": sum(b for _, b in rows), "total_sum": total_initial,
                "digest": hashlib.sha256("".join(f"{i}:{b}\n" for i, b in rows).encode()).hexdigest(),
            }

        for item in items:
            expected = sq_oracle(item)
            check(sq["oracle"].get(str(item)) == expected, f"sqlite: archived oracle item {item}")
        run = sq["run"]
        check(run["workers"] == 4 and run["items"] == len(items), "sqlite: 4 workers x 12 items")
        check(len(run["results"]) == len(items), "sqlite: result count")
        for item, entry in zip(items, run["results"]):
            check(entry["value"] == sq_oracle(item), f"sqlite: result item {item} != oracle")
        ver = run["verification"]
        check(ver["checked"] == len(items) and ver["passed"] == len(items) and ver["failed"] == 0 and ver["ok"] is True, "sqlite: verification 12/12")
        proof = run["proof"]
        for key in ("markers_match", "boot_nonces_match", "warm_key_absent", "descendant_points", "all_workers_ok"):
            check(proof.get(key) is True, f"sqlite: proof.{key}")
        check(len(proof.get("descendants", [])) == 4, "sqlite: 4 descendant Points")
        wh = sq["warm"]["health"]
        check(wh.get("accounts") == accounts and wh.get("total_balance") == total_initial, "sqlite: warm DB initialized")
        check(wh.get("warm_key_on_disk") is False, "sqlite: warm key removed")
        for worker in run["per_worker"]:
            check(worker.get("error") is None, f"sqlite: worker {worker.get('worker')} error")
            check(worker["health"].get("accounts") == accounts and worker["health"].get("total_balance") == total_initial, f"sqlite: worker {worker.get('worker')} inherited DB")
            check(worker.get("marker") == proof.get("marker") and worker.get("boot_nonce") == proof.get("boot_nonce"), f"sqlite: worker {worker.get('worker')} same warm process")
            check(bool(worker.get("descendant_point")), f"sqlite: worker {worker.get('worker')} descendant")
        check(sq["teardown"].get("errors") == [], "sqlite: teardown errors")
        check(sq["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "sqlite: inventory clean")
        sqlite_runs += 1

    stamp_verified = False
    manifest_path = evidence / "MANIFEST.sha256"
    if manifest_path.exists():
        stamp_meta_path = evidence / "timestamp.json"
        tsq = evidence / "MANIFEST.tsq"
        tsr = evidence / "MANIFEST.tsr"
        check(stamp_meta_path.exists() and tsq.exists() and tsr.exists(), "timestamp: manifest stamp files present")
        entries = 0
        for line in manifest_path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            digest, rel = line.split(None, 1)
            rel = rel.strip()
            target = (ROOT / rel).resolve()
            check(target.is_file(), f"timestamp: manifest file missing: {rel}")
            if target.is_file():
                check(hashlib.sha256(target.read_bytes()).hexdigest() == digest, f"timestamp: manifest hash mismatch: {rel}")
                entries += 1
        check(entries > 0, "timestamp: empty manifest")
        if stamp_meta_path.exists():
            meta = load(stamp_meta_path)
            check(meta.get("kind") == "rfc3161_timestamp", "timestamp: wrong metadata kind")
            check(meta.get("manifest_sha256") == hashlib.sha256(manifest_path.read_bytes()).hexdigest(), "timestamp: metadata manifest hash")
            check(meta.get("response_sha256") == hashlib.sha256(tsr.read_bytes()).hexdigest(), "timestamp: metadata response hash")
            check(meta.get("manifest_files") == entries, "timestamp: manifest file count")
        if shutil.which("openssl"):
            ca_candidates = [os.environ.get("MITOSIS_CA_BUNDLE", ""), "/etc/ssl/cert.pem",
                             "/etc/ssl/certs/ca-certificates.crt", "/opt/homebrew/etc/openssl@3/cert.pem"]
            ca = next((c for c in ca_candidates if c and os.path.isfile(c)), None)
            cmd = ["openssl", "ts", "-verify", "-in", str(tsr), "-queryfile", str(tsq)]
            if ca:
                cmd += ["-CAfile", ca]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            stamp_verified = proc.returncode == 0 and "Verification: OK" in (proc.stdout + proc.stderr)
            check(stamp_verified, f"timestamp: RFC3161 verification failed: {(proc.stderr or proc.stdout)[:200]}")
            reply = subprocess.run(["openssl", "ts", "-reply", "-in", str(tsr), "-text"], capture_output=True, text=True).stdout
            check("Status: Granted" in reply, "timestamp: TSA status not Granted")
            check(re.search(r"Message data:\s*\n?\s*0000 - ", reply) is not None, "timestamp: TSA message imprint present")
        else:
            check(False, "timestamp: openssl CLI missing for verification")
    else:
        check(True, "timestamp: no manifest present (optional before stamping)")

    merge_runs = 0
    sm_path = evidence / "sqlite_merge_demo.json"
    if sm_path.exists():
        sm = load(sm_path)
        check(sm.get("kind") == "sqlite_merge_demo", "sqmerge: wrong kind")
        check(sm.get("ok") is True and not sm.get("problems"), "sqmerge: ok/problems not clean")
        accounts = 1024
        initial = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
        total0 = sum(initial.values())
        txns_a = [
            {"id": "A1", "transfers": [[1, 2, 500]]},
            {"id": "A2", "transfers": [[3, 4, 300]]},
            {"id": "A3", "transfers": [[5, 6, 700]]},
            {"id": "A4", "transfers": [[7, 8, 200]]},
        ]
        txns_b = [
            {"id": "B1", "transfers": [[5, 9, 400]]},
            {"id": "B2", "transfers": [[12, 13, 250]]},
        ]
        check(sm["txns_a"] == txns_a and sm["txns_b"] == txns_b, "sqmerge: txn specs")
        check(sm["state"]["accounts"] == accounts and sm["state"]["initial_total"] == total0, "sqmerge: initial state")

        def sm_digest(bal: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()

        def sm_apply(bal: dict[int, int], txns: list[dict]) -> dict[int, int]:
            out = dict(bal)
            for txn in txns:
                for src, dst, amount in txn["transfers"]:
                    out[src] -= amount
                    out[dst] += amount
            return out

        def sm_changes(bal: dict[int, int], txns: list[dict]) -> dict[str, dict[str, list[int]]]:
            out = {}
            cur = dict(bal)
            for txn in txns:
                before = dict(cur)
                cur = sm_apply(cur, [txn])
                touched = {i for tr in txn["transfers"] for i in tr[:2]}
                out[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
            return out

        a_after = sm_apply(initial, txns_a)
        b_after = sm_apply(initial, txns_b)
        v1_bal = sm_apply(initial, txns_a + [txns_b[1]])
        v2_bal = sm_apply(v1_bal, [txns_b[0]])
        digests = {"v0": sm_digest(initial), "v1": sm_digest(v1_bal), "v2": sm_digest(v2_bal)}
        for v in ("v0", "v1", "v2"):
            check(sm["state"]["oracle_digests"][v] == digests[v], f"sqmerge: oracle digest {v}")
            check(sm["state"]["oracle_totals"][v] == total0, f"sqmerge: oracle total {v}")
        check(len(sm["conflicts"]) == 1 and sm["conflicts"][0]["account"] == 5
              and sm["conflicts"][0]["left"]["txn"] == "A3" and sm["conflicts"][0]["right"]["txn"] == "B1", "sqmerge: conflict account 5 A3/B1")
        wh = sm["warm"]["health"]
        check(wh.get("accounts") == accounts and wh.get("total_balance") == total0 and wh.get("warm_key_on_disk") is False, "sqmerge: warm DB state")
        check(bool(sm["state"].get("sqlite_version")), "sqmerge: sqlite version")
        br = sm["branches"]
        check(br["a"]["value"]["digest"] == sm_digest(a_after) and br["a"]["value"]["total"] == total0, "sqmerge: branch A digest/total")
        check(br["b"]["value"]["digest"] == sm_digest(b_after) and br["b"]["value"]["total"] == total0, "sqmerge: branch B digest/total")
        for key, rec, txns in (("a", br["a"], txns_a), ("b", br["b"], txns_b)):
            check(rec["marker"] == wh.get("memory_marker") and rec["boot_nonce"] == wh.get("boot_nonce"), f"sqmerge: branch {key} same warm process")
            check(rec.get("point"), f"sqmerge: branch {key} descendant Point")
            expected = sm_changes(initial, txns)
            for got_txn in rec["value"]["txns"]:
                check(got_txn["changes"] == expected.get(got_txn["id"]), f"sqmerge: branch {key} txn {got_txn['id']} row changes")
        mv = sm["merge_v1"]
        check(mv["run"]["value"]["digest"] == digests["v1"] and mv["run"]["value"]["total"] == total0, "sqmerge: V1 merge digest/total")
        check(mv["applied_accounts"] == 10 and mv["nonconflicting_b_txns"] == ["B2"], "sqmerge: V1 merged rows/txns")
        check(mv["marker_ok"] is True and mv["run"]["marker"] == wh.get("memory_marker"), "sqmerge: merge V1 marker")
        rv = sm["rebase_v2"]
        check(rv["run"]["value"]["digest"] == digests["v2"] and rv["run"]["value"]["total"] == total0, "sqmerge: V2 rebase digest/total")
        check(rv["rebased_txns"] == ["B1"] and rv["marker_ok"] is True, "sqmerge: V2 rebased txn B1")
        check(rv["run"]["value"]["txns"][0]["changes"] == sm_changes(v1_bal, [txns_b[0]])["B1"], "sqmerge: rebased B1 changes on V1")
        ledger = sm["ledger"]
        check(ledger.get("head") == 2 and sorted(ledger["versions"]) == ["0", "1", "2"], "sqmerge: ledger versions")
        points = {}
        for ver, expected_digest, parents in ((0, digests["v0"], []), (1, digests["v1"], [0]), (2, digests["v2"], [1])):
            rec = ledger["versions"][str(ver)]
            points[ver] = rec["node"]["sqlite"]["point_id"]
            check(rec["parents"] == parents and rec["node"]["sqlite"]["digest"] == expected_digest, f"sqmerge: ledger v{ver}")
        check(mv["from_point"] == points[0] and rv["from_point"] == points[1], "sqmerge: point lineage merge/rebase")
        check(br["a"]["point"] != br["b"]["point"] and points[1] not in (br["a"]["point"], br["b"]["point"]), "sqmerge: distinct branch/version Points")
        for ver, expected_point in (("v1", points[1]), ("v2", points[2])):
            p = sm["probes"][ver]
            check(p["point"] == expected_point and p["digest_ok"] is True and p["total_ok"] is True and p["marker_ok"] is True and p["boot_nonce_ok"] is True, f"sqmerge: probe {ver}")
            check(p["state"]["digest"] == digests[ver], f"sqmerge: probe {ver} digest")
        check(sm["teardown"].get("errors") == [], "sqmerge: teardown errors")
        check(sm["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "sqmerge: inventory clean")
        merge_runs += 1

    hot_runs = 0
    hot_path = evidence / "hot_sqlite_demo.json"
    if hot_path.exists():
        hot = load(hot_path)
        check(hot.get("kind") == "hot_sqlite_demo", "hotfork: wrong kind")
        check(hot.get("ok") is True and not hot.get("problems"), "hotfork: ok/problems not clean")
        accounts = 1024
        total = sum(100_000 + (i * 37) % 1000 for i in range(accounts))
        check(hot["state"]["accounts"] == accounts and hot["state"]["initial_total"] == total, "hotfork: initial state")
        wh = hot["warm"]["health"]
        check(wh.get("accounts") == accounts and wh.get("total_balance") == total, "hotfork: warm DB state")
        check(wh.get("writer_alive") is True and (wh.get("journal_count") or 0) >= 1, "hotfork: warm writer active")
        check(wh.get("warm_key_on_disk") is False and bool(hot["state"].get("sqlite_version")), "hotfork: warm metadata")
        cap = hot["capture"]
        check(cap["writer_kept_writing"] is True and cap["journal_after"] > cap["journal_before"] >= 1, "hotfork: writer advanced during capture")
        check(bool(cap["point_id"]) and cap["capture_ms"] > 0, "hotfork: capture point/latency")
        clones = hot["clones"]
        check(len(clones) == 3 and all(c["clone"] == i for i, c in enumerate(clones)), "hotfork: 3 clones")
        for c in clones:
            for key in ("advanced", "integrity_ok", "contiguous", "zero_negative", "total_ok", "marker_ok", "boot_nonce_ok", "writer_alive"):
                check(c.get(key) is True, f"hotfork: clone {c['clone']} {key}")
            s1, s2 = c["status1"], c["status2"]
            check(s1["integrity"] == "ok" and s2["integrity"] == "ok", f"hotfork: clone {c['clone']} sqlite integrity_check")
            check(s2["journal_count"] > s1["journal_count"] >= 1, f"hotfork: clone {c['clone']} writer continues")
            for st in (s1, s2):
                check(st["contiguous"] is True and st["journal_min"] == 1 and st["journal_max"] == st["journal_count"], f"hotfork: clone {c['clone']} journal contiguous")
                check(st["negative_accounts"] == 0 and st["total"] == total and st["accounts"] == accounts, f"hotfork: clone {c['clone']} invariant")
            check(s1["marker"] == wh.get("memory_marker") and s2["marker"] == wh.get("memory_marker"), f"hotfork: clone {c['clone']} marker")
            check(s1["boot_nonce"] == wh.get("boot_nonce") and s2["boot_nonce"] == wh.get("boot_nonce"), f"hotfork: clone {c['clone']} boot nonce")
            check(c.get("descendant_point") and c.get("cleanup_errors") == [], f"hotfork: clone {c['clone']} descendant/cleanup")
        distinct = len({c["status2"]["digest"] for c in clones})
        check(hot["distinct_digests"] == distinct and distinct >= 2, "hotfork: clones diverged into distinct worlds")
        check(hot["clones_advanced_all"] is True, "hotfork: all clones advanced")
        check(hot["teardown"].get("errors") == [], "hotfork: teardown errors")
        check(hot["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "hotfork: inventory clean")
        hot_runs += 1

    whatif_runs = 0
    wi_path = evidence / "whatif_sqlite_demo.json"
    if wi_path.exists():
        wi = load(wi_path)
        check(wi.get("kind") == "whatif_sqlite_demo", "whatif: wrong kind")
        check(wi.get("ok") is True and not wi.get("problems"), "whatif: ok/problems not clean")
        accounts = 1024
        initial = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
        total0 = sum(initial.values())
        plans = {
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
        check(wi["plans"] == plans, "whatif: plan specs")
        check(wi["state"]["accounts"] == accounts and wi["state"]["initial_total"] == total0, "whatif: initial state")

        def wi_digest(bal: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()

        def wi_oracle(plan_id: str) -> dict:
            cur = dict(initial)
            changes = {}
            for txn in plans[plan_id]:
                before = dict(cur)
                for src, dst, amount in txn["transfers"]:
                    cur[src] -= amount
                    cur[dst] += amount
                touched = {i for tr in txn["transfers"] for i in tr[:2]}
                changes[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
            return {"digest": wi_digest(cur), "total": total0, "score": cur[0], "changes": changes}

        oracles = {pid: wi_oracle(pid) for pid in plans}
        scores = {pid: oracles[pid]["score"] for pid in plans}
        winner = max(scores, key=lambda p: (scores[p], p))
        check(len(set(scores.values())) == len(scores), "whatif: unique plan scores")
        check(wi["winner"] == winner == "P3" and wi["ranking"] == ["P3", "P2", "P1", "P4"], "whatif: winner/ranking")
        check(wi["score_metric"].startswith("balance of fee account 0"), "whatif: score metric")
        for pid, o in oracles.items():
            rec = wi["state"]["oracle"][pid]
            check(rec["digest"] == o["digest"] and rec["total"] == o["total"] and rec["score"] == o["score"], f"whatif: oracle plan {pid}")
            check(rec["changes"] == o["changes"], f"whatif: oracle changes {pid}")
        wh = wi["warm"]["health"]
        check(wh.get("accounts") == accounts and wh.get("total_balance") == total0 and wh.get("balance_0") == initial[0], "whatif: warm DB state")
        check(bool(wi["state"].get("sqlite_version")) and wh.get("warm_key_on_disk") is False, "whatif: warm metadata")
        branches = wi["branches"]
        check(sorted(branches) == ["P1", "P2", "P3", "P4"], "whatif: 4 branch records")
        for pid, b in branches.items():
            o = oracles[pid]
            v = b["value"]
            check(v.get("digest") == o["digest"] and v.get("total") == o["total"] and v.get("score") == o["score"], f"whatif: plan {pid} DB result")
            check(b["oracle_ok"] is True and b["txns_ok"] is True and b["marker_ok"] is True, f"whatif: plan {pid} checks")
            check(v.get("txns") and all(t.get("changes") == o["changes"].get(t.get("id")) for t in v["txns"]), f"whatif: plan {pid} txn changes")
            check(b.get("point"), f"whatif: plan {pid} descendant Point")
        points = [b["point"] for b in branches.values()]
        check(len(set(points)) == 4, "whatif: four distinct world Points")
        win = branches[winner]
        check(wi["winner_point"] == win["point"] and wi["winner_score"] == oracles[winner]["score"], "whatif: winner point/score")
        pr = wi["probe"]
        check(pr["point"] == win["point"] and pr["digest_ok"] is True and pr["total_ok"] is True and pr["score_ok"] is True and pr["marker_ok"] is True, "whatif: winner probe")
        check(pr["state"]["digest"] == oracles[winner]["digest"] and pr["state"]["score"] == oracles[winner]["score"], "whatif: winner probe state")
        ledger = wi["ledger"]
        check(ledger.get("head") == 1 and sorted(ledger["versions"]) == ["0", "1"], "whatif: ledger versions")
        v0p = ledger["versions"]["0"]["node"]["sqlite"]["point_id"]
        check(ledger["versions"]["0"]["node"]["sqlite"]["digest"] == wi_digest(initial), "whatif: ledger v0 digest")
        check(ledger["versions"]["1"]["node"]["sqlite"]["point_id"] == win["point"] and ledger["versions"]["1"]["node"]["sqlite"]["digest"] == oracles[winner]["digest"], "whatif: ledger V1 = winner")
        check(ledger["versions"]["1"]["parents"] == [0] and ledger["versions"]["1"]["selected_plan"] == winner and ledger["versions"]["1"]["candidates"] == wi["ranking"], "whatif: ledger selection metadata")
        check(v0p not in points, "whatif: V0 Point distinct from branch Points")
        check(wi["teardown"].get("errors") == [], "whatif: teardown errors")
        check(wi["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "whatif: inventory clean")
        whatif_runs += 1

    clu_runs = 0
    clu_path = evidence / "sqlite_cluster_demo.json"
    if clu_path.exists():
        cu = load(clu_path)
        check(cu.get("kind") == "sqlite_cluster_demo", "cluster: wrong kind")
        check(cu.get("ok") is True and not cu.get("problems"), "cluster: ok/problems not clean")
        accounts = 1024
        initial = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
        total0 = sum(initial.values())
        txn = {"id": "T1", "transfers": [[1, 2, 500], [3, 4, 300]]}
        after = dict(initial)
        for src, dst, amount in txn["transfers"]:
            after[src] -= amount
            after[dst] += amount
        exp_changes = {}
        for i in sorted({1, 2, 3, 4}):
            exp_changes[str(i)] = [initial[i], after[i]]
        check(cu["state"]["txn"] == txn, "cluster: txn spec")
        check(cu["state"]["expected_changes"] == exp_changes, "cluster: expected changes")

        def cl_digest(bal: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()

        v0d, v1d = cl_digest(initial), cl_digest(after)
        check(cu["state"]["oracle_digests"] == {"v0": v0d, "v1": v1d}, "cluster: oracle digests")
        check(cu["state"]["oracle_totals"] == {"v0": total0, "v1": sum(after.values())}, "cluster: oracle totals")
        for name in ("a", "b"):
            h = cu["nodes"][name]["health"]
            check(h.get("accounts") == accounts and h.get("total_balance") == total0 and h.get("pending") is None, f"cluster: node {name} warm state")
            check(bool(h.get("sqlite_version")) and h.get("warm_key_on_disk") is False, f"cluster: node {name} metadata")
        check(bool(cu["state"].get("sqlite_version")), "cluster: sqlite version recorded")
        v0p = cu["v0_points"]
        check(v0p.get("a") and v0p.get("b") and v0p["a"] != v0p["b"], "cluster: V0 pair Points")
        cr = cu["crash"]
        for side in ("a", "b"):
            prep = cr[f"prepared_{side}"]
            check(prep.get("pending") is True and prep.get("txn") == "T1", f"cluster: crash prepare {side} pending")
            check(prep["txns"][0]["changes"] == exp_changes, f"cluster: crash prepare {side} changes")
        check(cr["kill_a"]["signal"].startswith("SIGKILL") and cr["kill_a"]["errors"] == [], "cluster: node A SIGKILL")
        check(cr["abort_b"]["value"].get("pending") is False and cr["abort_b"]["value"].get("digest") == v0d, "cluster: B abort result")
        check(cr["b_state_after_abort"].get("digest") == v0d and cr["b_state_after_abort"].get("total") == total0 and cr["b_state_after_abort"].get("pending") is False, "cluster: B state after abort")
        check(cr["b_aborted_digest_ok"] is True and cr["b_total_ok"] is True and cr["pending_cleared"] is True, "cluster: crash flags")
        co = cu["commit"]
        for side in ("a", "b"):
            prep = co[f"prepare_{side}"]
            check(prep.get("pending") is True and prep["txns"][0]["changes"] == exp_changes, f"cluster: commit prepare {side}")
            cv = co[f"commit_{side}"]
            check(cv.get("pending") is False and cv.get("digest") == v1d and cv.get("total") == total0, f"cluster: commit {side} digest/total")
        check(co["a_digest_ok"] is True and co["b_digest_ok"] is True and co["markers_ok"] is True, "cluster: commit flags")
        v1p = co["v1_points"]
        check(v1p.get("a") and v1p.get("b") and v1p["a"] != v1p["b"] and set(v1p.values()).isdisjoint({v0p["a"], v0p["b"]}), "cluster: V1 pair Points distinct")
        for name in ("a", "b"):
            pr = cu["probes"][name]
            check(pr["point"] == v1p[name] and pr["digest_ok"] is True and pr["total_ok"] is True and pr["marker_ok"] is True, f"cluster: probe {name}")
            check(pr["state"]["digest"] == v1d and pr["state"]["total"] == total0, f"cluster: probe {name} state")
        ledger = cu["ledger"]
        check(ledger.get("head") == 1 and sorted(ledger["versions"]) == ["0", "1"], "cluster: ledger versions")
        check(ledger["versions"]["0"]["nodes"] == {"a": {"point_id": v0p["a"], "digest": v0d}, "b": {"point_id": v0p["b"], "digest": v0d}}, "cluster: ledger V0 pair")
        check(ledger["versions"]["1"]["nodes"] == {"a": {"point_id": v1p["a"], "digest": v1d}, "b": {"point_id": v1p["b"], "digest": v1d}}, "cluster: ledger V1 pair")
        check(ledger["versions"]["1"]["parents"] == [0] and ledger["versions"]["1"]["txn"] == "T1", "cluster: ledger V1 metadata")
        check(cu["teardown"].get("errors") == [], "cluster: teardown errors")
        check(cu["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "cluster: inventory clean")
        clu_runs += 1

    evo_runs = 0
    evo_path = evidence / "whatif_evolution_demo.json"
    if evo_path.exists():
        ev = load(evo_path)
        check(ev.get("kind") == "whatif_evolution_demo", "evolve: wrong kind")
        check(ev.get("ok") is True and not ev.get("problems"), "evolve: ok/problems not clean")
        accounts = 1024
        init = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
        total0 = sum(init.values())
        r1_plans = {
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
        r2_plans = {
            "Q1": [{"id": "Q1-1", "transfers": [[20, 21, 1000], [20, 0, 13]]},
                   {"id": "Q1-2", "transfers": [[22, 23, 500], [22, 0, 8]]}],
            "Q2": [{"id": "Q2-1", "transfers": [[24, 25, 1200], [24, 0, 34]]},
                   {"id": "Q2-2", "transfers": [[26, 27, 700], [26, 0, 19]]},
                   {"id": "Q2-3", "transfers": [[28, 29, 600], [28, 0, 12]]}],
            "Q3": [{"id": "Q3-1", "transfers": [[30, 31, 900], [30, 0, 41]]},
                   {"id": "Q3-2", "transfers": [[32, 33, 800], [32, 0, 39]]}],
            "Q4": [{"id": "Q4-1", "transfers": [[34, 35, 400], [34, 0, 7]]}],
        }
        check(ev["round1"]["plans"] == r1_plans and ev["round2"]["plans"] == r2_plans, "evolve: plan specs")

        def ev_digest(bal: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()

        def ev_oracles(start: dict[int, int], plans: dict) -> dict:
            out = {}
            for pid, txns in plans.items():
                cur = dict(start)
                changes = {}
                for txn in txns:
                    before = dict(cur)
                    for src, dst, amount in txn["transfers"]:
                        cur[src] -= amount
                        cur[dst] += amount
                    touched = {i for tr in txn["transfers"] for i in tr[:2]}
                    changes[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
                out[pid] = {"digest": ev_digest(cur), "total": sum(cur.values()), "score": cur[0], "changes": changes, "final": cur}
            return out

        o1 = ev_oracles(init, r1_plans)
        v1_bal = o1["P3"]["final"]
        o2 = ev_oracles(v1_bal, r2_plans)
        v2_bal = o2["Q3"]["final"]
        check(ev["round1"]["winner"] == "P3" and ev["round1"]["ranking"] == ["P3", "P2", "P1", "P4"], "evolve: round1 winner/ranking")
        check(ev["round1"]["scores"] == {k: o1[k]["score"] for k in r1_plans}, "evolve: round1 scores")
        check(ev["round2"]["winner"] == "Q3" and ev["round2"]["ranking"] == ["Q3", "Q2", "Q1", "Q4"], "evolve: round2 winner/ranking")
        check(ev["round2"]["scores"] == {k: o2[k]["score"] for k in r2_plans}, "evolve: round2 scores")
        check(ev["state"]["v1_digest"] == ev_digest(v1_bal) and ev["state"]["v2_digest"] == ev_digest(v2_bal), "evolve: V1/V2 oracle digests")
        check(ev["state"]["v1_total"] == total0 and ev["state"]["v2_total"] == total0, "evolve: totals conserved")
        for rnd, branches, round_oracle, plans in (("r1", ev["r1_branches"], o1, r1_plans), ("r2", ev["r2_branches"], o2, r2_plans)):
            check(sorted(branches) == sorted(plans), f"evolve: {rnd} 4 branch records")
            for pid, b in branches.items():
                v = b["value"]
                o = round_oracle[pid]
                check(v.get("digest") == o["digest"] and v.get("total") == o["total"] and v.get("score") == o["score"], f"evolve: {rnd} {pid} result")
                check(b["oracle_ok"] is True and b["txns_ok"] is True and b["marker_ok"] is True, f"evolve: {rnd} {pid} checks")
                check(v.get("txns") and all(t.get("changes") == o["changes"].get(t.get("id")) for t in v["txns"]), f"evolve: {rnd} {pid} changes")
                check(b.get("point"), f"evolve: {rnd} {pid} Point")
        pts1 = [b["point"] for b in ev["r1_branches"].values()]
        pts2 = [b["point"] for b in ev["r2_branches"].values()]
        check(len(set(pts1)) == 4 and len(set(pts2)) == 4 and set(pts1).isdisjoint(pts2), "evolve: distinct Points across branches/generations")
        check(ev["v1_point"] == ev["r1_branches"]["P3"]["point"] and ev["v2_point"] == ev["r2_branches"]["Q3"]["point"], "evolve: generation links")
        check(ev["probe"]["point"] == ev["v2_point"] and all(ev["probe"].get(k) is True for k in ("digest_ok", "total_ok", "score_ok", "marker_ok")), "evolve: V2 probe")
        check(ev["probe"]["state"]["digest"] == ev_digest(v2_bal) and ev["probe"]["state"]["score"] == o2["Q3"]["score"], "evolve: V2 probe state")
        ledger = ev["ledger"]
        check(ledger.get("head") == 2 and sorted(ledger["versions"]) == ["0", "1", "2"], "evolve: ledger versions")
        v0p = ledger["versions"]["0"]["node"]["sqlite"]["point_id"]
        check(v0p not in pts1 and ledger["versions"]["0"]["node"]["sqlite"]["digest"] == ev_digest(init), "evolve: ledger V0")
        check(ledger["versions"]["1"]["node"]["sqlite"]["point_id"] == ev["v1_point"] and ledger["versions"]["1"]["node"]["sqlite"]["digest"] == ev_digest(v1_bal), "evolve: ledger V1")
        check(ledger["versions"]["1"]["parents"] == [0] and ledger["versions"]["1"]["selected_plan"] == "P3" and ledger["versions"]["1"]["candidates"] == ["P3", "P2", "P1", "P4"], "evolve: ledger V1 selection")
        check(ledger["versions"]["2"]["node"]["sqlite"]["point_id"] == ev["v2_point"] and ledger["versions"]["2"]["node"]["sqlite"]["digest"] == ev_digest(v2_bal), "evolve: ledger V2")
        check(ledger["versions"]["2"]["parents"] == [1] and ledger["versions"]["2"]["selected_plan"] == "Q3" and ledger["versions"]["2"]["candidates"] == ["Q3", "Q2", "Q1", "Q4"], "evolve: ledger V2 selection")
        check(ev["teardown"].get("errors") == [], "evolve: teardown errors")
        check(ev["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "evolve: inventory clean")
        evo_runs += 1

    cfork_runs = 0
    cf_path = evidence / "sqlite_cluster_fork_demo.json"
    if cf_path.exists():
        cf = load(cf_path)
        check(cf.get("kind") == "sqlite_cluster_fork_demo", "cluster-fork: wrong kind")
        check(cf.get("ok") is True and not cf.get("problems"), "cluster-fork: ok/problems not clean")
        accounts = 1024
        initial = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
        total0 = sum(initial.values())
        txns = {
            "T1": {"id": "T1", "transfers": [[1, 2, 500], [3, 4, 300]]},
            "T2": {"id": "T2", "transfers": [[5, 6, 700], [7, 8, 200]]},
        }
        check(cf["state"]["txns"] == txns, "cluster-fork: txn specs")

        def cf_digest(bal: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()

        def cf_changes(txn: dict) -> dict[str, list[int]]:
            cur = dict(initial)
            for src, dst, amount in txn["transfers"]:
                cur[src] -= amount
                cur[dst] += amount
            touched = sorted({i for tr in txn["transfers"] for i in tr[:2]})
            return {str(i): [initial[i], cur[i]] for i in touched if initial[i] != cur[i]}

        v0d = cf_digest(initial)
        check(cf["state"]["oracle"]["v0"] == {"digest": v0d, "total": total0}, "cluster-fork: v0 oracle")
        for key, txn in txns.items():
            cur = dict(initial)
            for src, dst, amount in txn["transfers"]:
                cur[src] -= amount
                cur[dst] += amount
            check(cf["state"]["oracle"][key] == {"digest": cf_digest(cur), "total": total0, "changes": cf_changes(txn)}, f"cluster-fork: oracle {key}")
        for name in ("a", "b"):
            h = cf["nodes"][name]["health"]
            check(h.get("accounts") == accounts and h.get("total_balance") == total0 and h.get("pending") is None, f"cluster-fork: node {name} warm state")
            check(bool(h.get("sqlite_version")) and h.get("warm_key_on_disk") is False, f"cluster-fork: node {name} metadata")
        v0p = cf["v0_points"]
        check(v0p.get("a") and v0p.get("b") and v0p["a"] != v0p["b"], "cluster-fork: V0 pair Points")
        all_v1 = []
        for key, txn in txns.items():
            b = cf["branches"][key]
            check(b["prepare_ok"] is True and b["commit_ok"] is True and b["markers_ok"] is True, f"cluster-fork: branch {key} flags")
            for side in ("a", "b"):
                prep = b["prepare"][side]
                check(prep.get("pending") is True and prep.get("txn") == key and prep["txns"][0]["changes"] == cf_changes(txn), f"cluster-fork: {key} prepare {side}")
                cv = b["commit"][side]
                cur = dict(initial)
                for src, dst, amount in txn["transfers"]:
                    cur[src] -= amount
                    cur[dst] += amount
                check(cv.get("pending") is False and cv.get("digest") == cf_digest(cur) and cv.get("total") == total0, f"cluster-fork: {key} commit {side}")
            v1p = b["v1_points"]
            check(v1p.get("a") and v1p.get("b") and v1p["a"] != v1p["b"], f"cluster-fork: {key} V1 pair Points")
            all_v1.extend([v1p["a"], v1p["b"]])
        check(len(set(all_v1)) == 4 and set(all_v1).isdisjoint({v0p["a"], v0p["b"]}), "cluster-fork: four distinct V1 Points")
        for key, txn in txns.items():
            cur = dict(initial)
            for src, dst, amount in txn["transfers"]:
                cur[src] -= amount
                cur[dst] += amount
            d = cf_digest(cur)
            for side in ("a", "b"):
                pr = cf["probes"][key][side]
                check(pr["point"] == cf["branches"][key]["v1_points"][side], f"cluster-fork: probe {key}/{side} point")
                check(pr["digest_ok"] is True and pr["total_ok"] is True and pr["marker_ok"] is True, f"cluster-fork: probe {key}/{side} flags")
                check(pr["state"]["digest"] == d and pr["state"]["total"] == total0, f"cluster-fork: probe {key}/{side} state")
        ledger = cf["ledger"]
        check(sorted(ledger["versions"]) == ["0", "branch-T1", "branch-T2"], "cluster-fork: ledger versions")
        check(ledger["versions"]["0"]["nodes"] == {"a": {"point_id": v0p["a"], "digest": v0d}, "b": {"point_id": v0p["b"], "digest": v0d}}, "cluster-fork: ledger V0")
        for key, txn in txns.items():
            cur = dict(initial)
            for src, dst, amount in txn["transfers"]:
                cur[src] -= amount
                cur[dst] += amount
            d = cf_digest(cur)
            rec = ledger["versions"][f"branch-{key}"]
            check(rec["parents"] == [0] and rec["txn"] == txns[key] and rec["branch"] == key, f"cluster-fork: ledger {key} metadata")
            check(rec["nodes"] == {"a": {"point_id": cf["branches"][key]["v1_points"]["a"], "digest": d}, "b": {"point_id": cf["branches"][key]["v1_points"]["b"], "digest": d}}, f"cluster-fork: ledger {key} pair")
        check(cf["teardown"].get("errors") == [], "cluster-fork: teardown errors")
        check(cf["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "cluster-fork: inventory clean")
        cfork_runs += 1

    realmeiosis_runs = 0
    rm_path = evidence / "sqlite_meiosis_demo.json"
    if rm_path.exists():
        rm = load(rm_path)
        check(rm.get("kind") == "sqlite_meiosis_demo", "real-meiosis: wrong kind")
        check(rm.get("ok") is True and not rm.get("problems"), "real-meiosis: ok/problems not clean")
        nodes = ("a", "b")
        honest = ("honest1", "honest2", "honest3")
        accounts = 1024
        columns = {"balance": "additive", "tier": "opaque"}

        def rm_init(i: int) -> list:
            return [100_000 + (i * 37) % 1000, "gold" if i % 7 == 0 else "standard"]

        v0_rows = {i: rm_init(i) for i in range(accounts)}
        total0 = sum(b for b, _ in v0_rows.values())
        withdraw_c, withdraw_d = int(rm_init(20)[0] * 0.6), int(rm_init(20)[0] * 0.5)
        txns = {
            "A1": {"id": "A1", "transfers": [[1, 2, 500]]},
            "A2": {"id": "A2", "transfers": [[5, 6, 700]], "tiers": [[5, "gold"]]},
            "B1": {"id": "B1", "transfers": [[5, 9, 400]], "tiers": [[5, "frozen"]]},
            "B2": {"id": "B2", "transfers": [[7, 8, 200]]},
            "C1": {"id": "C1", "transfers": [[20, 30, withdraw_c]]},
            "D1": {"id": "D1", "transfers": [[20, 40, withdraw_d]]},
        }
        branches = {"A": ["A1", "A2"], "B": ["B1", "B2"], "C": ["C1"], "D": ["D1"]}
        versions = {"A": 1, "B": 2, "C": 4, "D": 5}

        def rm_apply(rows: dict, txn: dict) -> dict:
            out = {i: list(v) for i, v in rows.items()}
            for src, dst, amount in txn["transfers"]:
                out[src][0] -= amount
                out[dst][0] += amount
            for account, tier in txn.get("tiers", []):
                out[account][1] = tier
            return out

        def rm_changes(before: dict, txn: dict) -> dict:
            after = rm_apply(before, txn)
            touched = sorted({int(i) for tr in txn["transfers"] for i in tr[:2]} | {int(i) for i, _ in txn.get("tiers", [])})
            return {str(i): {"balance": [before[i][0], after[i][0]], "tier": [before[i][1], after[i][1]]} for i in touched if before[i] != after[i]}

        def rm_digest(rows: dict) -> str:
            return hashlib.sha256("".join(f"{i}:{rows[i][0]}:{rows[i][1]}\n" for i in sorted(rows)).encode()).hexdigest()

        def rm_image(rows: dict) -> dict:
            return {str(i): {"balance": b, "tier": t} for i, (b, t) in rows.items()}

        states = {"v0": v0_rows}
        for key in branches:
            rows = v0_rows
            for tid in branches[key]:
                rows = rm_apply(rows, txns[tid])
            states[key] = rows
        states["child"] = rm_apply(rm_apply(states["A"], txns["B1"]), txns["B2"])
        digests = {k: rm_digest(v) for k, v in states.items()}
        check(rm["state"]["columns"] == columns and rm["state"]["policy"] == "theirs", "real-meiosis: columns/policy")
        check(rm["state"]["txns"] == txns and rm["state"]["branches"] == branches, "real-meiosis: transaction specs")
        check(rm["state"]["oracle_digests"] == digests, "real-meiosis: oracle digests")
        check(rm["state"]["accounts"] == accounts and rm["state"]["initial_total"] == total0, "real-meiosis: state size")
        check(bool(rm["state"].get("sqlite_version")), "real-meiosis: sqlite version recorded")
        for n in nodes:
            h = rm["nodes"][n]["health"]
            check(h.get("accounts") == accounts and h.get("total_balance") == total0 and h.get("pending") is None, f"real-meiosis: node {n} warm state")
            check(h.get("warm_key_on_disk") is False and bool(h.get("sqlite_version")), f"real-meiosis: node {n} metadata")
        v0p = rm["v0_points"]
        check(v0p.get("a") and v0p.get("b") and v0p["a"] != v0p["b"], "real-meiosis: V0 pair of Points")
        registry = rm["registry"]
        check(registry.get("majority") == 3 and [r["id"] for r in registry.get("replicas", [])] == list(honest) + ["byzantine"], "real-meiosis: 4-replica signed registry")
        check([r["role"] for r in registry.get("replicas", [])] == ["honest"] * 3 + ["byzantine"], "real-meiosis: replica roles")
        check(registry["byzantine"].get("fake_term") == 999 and registry["byzantine"].get("fake_head") == 666, "real-meiosis: Byzantine parameters")
        fw = rm["forged_write"]
        check(fw.get("no_signature_status") == 403 and fw.get("garbage_signature_status") == 403, "real-meiosis: forged writes must be 403")
        all_points = [v0p[n] for n in nodes]
        for key, ver in versions.items():
            b = rm["branches"][key]
            check(b.get("version") == ver and b.get("parents") == [0] and b.get("outcome") == "committed", f"real-meiosis: branch {key} version/parents/outcome")
            check(b.get("digests") == {n: digests[key] for n in nodes}, f"real-meiosis: branch {key} digests != oracle")
            check(all(b.get("points", {}).get(n) for n in nodes) and b["points"]["a"] != b["points"]["b"], f"real-meiosis: branch {key} Point pair")
            all_points += [b["points"][n] for n in nodes]
            check(b.get("honest_heads") == {h: ver for h in honest}, f"real-meiosis: branch {key} honest heads")
            if b.get("crash") is None:
                rows = v0_rows
                for tid, changes in zip(branches[key], (b.get("stages", {}).get("a") or {}).get("txn_changes", [])):
                    check(changes == rm_changes(rows, txns[tid]), f"real-meiosis: {key}/{tid} row changes != oracle")
                    rows = rm_apply(rows, txns[tid])
                for n in nodes:
                    stage = b["stages"][n]
                    check(stage.get("digest_ok") is True and stage.get("marker_ok") is True and stage.get("boot_nonce_ok") is True, f"real-meiosis: branch {key} stage {n}")
            else:
                c = b["crash"]
                check(c.get("failpoint") == "after_publish" and c["commit_child"].get("signal") == 9, f"real-meiosis: branch {key} after_publish SIGKILL")
                check(c["recovery_process"].get("returncode") == 0 and c["recovery_result"].get("outcome") == "already-committed" and c.get("head_after") == ver, f"real-meiosis: branch {key} recovery")
        mg = rm["merge"]
        for label, key in (("base", "v0"), ("left", "A"), ("right", "B")):
            image_sha = hashlib.sha256(json.dumps(rm_image(states[key]), sort_keys=True).encode()).hexdigest()
            check(mg["inputs"][label]["sha256"] == image_sha, f"real-meiosis: {label} image read from the live world != oracle image")
            check(all(v > 0 for v in mg["inputs"][label]["ready_ms"].values()), f"real-meiosis: {label} read timings")
        merged = merge3(rm_image(states["v0"]), rm_image(states["A"]), rm_image(states["B"]), columns=columns, policy="theirs")
        check(merged["ok"] and not merged["deletes"], "real-meiosis: merge of A and B should succeed")
        check(mg.get("summary") == merged["summary"], "real-meiosis: merge summary")
        check(mg.get("decisions") == [d for d in merged["decisions"] if d["kind"] != "unchanged"], "real-meiosis: merge decisions")
        check(mg.get("conflicts") == merged["conflicts"], "real-meiosis: conflicts")
        kinds = {(d["key"], d["column"]): d["kind"] for d in mg.get("decisions", [])}
        check(kinds.get(("5", "balance")) == "delta-compose" and kinds.get(("5", "tier")) == "conflict-theirs", "real-meiosis: account 5 must compose the balance and conflict on the tier")
        check(len(mg.get("conflicts", [])) == 2, "real-meiosis: expected exactly two conflicts")
        check(mg.get("merged_digest") == digests["child"] == mg.get("oracle_digest"), "real-meiosis: merged image != serial oracle")
        check(rm_digest({int(k): [v["balance"], v["tier"]] for k, v in merged["rows"].items()}) == digests["child"], "real-meiosis: merge algebra output != serial oracle")
        updates, expect = child_patch(merged, rm_image(states["v0"]))
        check(mg.get("patch") == {"updates": updates, "expect": expect}, "real-meiosis: child patch != base + merged diff")
        touched = sorted(updates, key=int)
        check(mg.get("touched") == [int(x) for x in touched], "real-meiosis: touched rows")
        for label, key in (("base", "v0"), ("left", "A"), ("right", "B")):
            check(mg["images"][label] == {i: rm_image(states[key])[i] for i in touched}, f"real-meiosis: {label} touched images")
        child = rm["child"]
        check(child.get("version") == 3 and child.get("parents") == [1, 2] and child.get("committed_by") == "recovery", "real-meiosis: child version/parents/committed_by")
        check(child.get("digests") == {n: digests["child"] for n in nodes} and child["points"]["a"] != child["points"]["b"], "real-meiosis: child Point pair/digests")
        check(child.get("head_after") == 3 and child.get("honest_heads") == {h: 3 for h in honest}, "real-meiosis: heads after the child")
        all_points += [child["points"][n] for n in nodes]
        check(len(set(all_points)) == 12, "real-meiosis: 12 distinct Points (V0 + 4 branches + child)")
        expected_crash = [
            ("A-sigkill-after-first-stage", "after_stage_a", "preparing", "rolled-back", 2, 2, [0, 1, 2]),
            ("B-sigkill-after-prepared", "after_prepared", "prepared", "rolled-forward", 2, 3, [0, 1, 2, 3]),
        ]
        check(len(rm.get("crash", [])) == 2, "real-meiosis: expected 2 controller SIGKILL scenarios")
        for sc, (name, failpoint, status, outcome, head_before, head_after, version_list) in zip(rm.get("crash", []), expected_crash):
            commit_child, recovery_process, recovery_result = sc["commit_child"], sc["recovery_process"], sc["recovery_result"]
            check(sc.get("name") == name and sc.get("failpoint") == failpoint, f"real-meiosis: crash {sc.get('name')}")
            check(commit_child.get("returncode") == -9 and commit_child.get("signal") == 9 and commit_child.get("terminated_by_signal") is True, f"real-meiosis: {name} commit child not SIGKILLed")
            check((sc.get("intent_before_recovery") or {}).get("status") == status, f"real-meiosis: {name} intent status")
            check(recovery_process.get("returncode") == 0 and recovery_result.get("outcome") == outcome, f"real-meiosis: {name} recovery outcome {recovery_result.get('outcome')}")
            check(sc.get("head_before") == head_before and sc.get("head_after") == {"head": head_after, "versions": version_list}, f"real-meiosis: {name} heads")
            if outcome == "rolled-back":
                check(sorted((sc["intent_before_recovery"].get("staged") or {})) == ["a"], f"real-meiosis: {name} staged nodes")
                check(len(recovery_result.get("removed_points", [])) == 1 and all(x.get("exists") is False for x in sc.get("staged_point_check", [])), f"real-meiosis: {name} staged Point still exists")
            else:
                rec = recovery_result.get("version_record") or {}
                check(recovery_result.get("version") == 3 and rec.get("parents") == [1, 2] and rec.get("committed_by") == "recovery", f"real-meiosis: {name} rolled-forward record")
                check(all(p.get("ready") is True for p in recovery_result.get("points", {}).values()), f"real-meiosis: {name} staged Points not ready")
        for n in nodes:
            pr = rm["probes"][n]
            check(pr.get("digest_ok") is True and pr.get("total_ok") is True and pr.get("integrity_ok") is True and pr.get("marker_ok") is True, f"real-meiosis: child probe {n}")
            check(pr["state"].get("digest") == digests["child"] and pr["state"].get("integrity") == "ok", f"real-meiosis: child probe {n} state")
        semantic = rm["semantic_conflict"]
        second = merge3(rm_image(states["v0"]), rm_image(states["C"]), rm_image(states["D"]), columns=columns, policy="theirs")
        bal20 = next((d for d in second["decisions"] if d["key"] == "20" and d["column"] == "balance"), {})
        composed = v0_rows[20][0] - withdraw_c - withdraw_d
        check(second["ok"] and bal20.get("kind") == "delta-compose" and bal20.get("merged") == composed < 0, "real-meiosis: C+D must compose an impossible balance")
        check(semantic.get("merged_balance_20") == composed, "real-meiosis: composed balance")
        check(semantic.get("balances_20") == {"base": v0_rows[20][0], "valid_alone": {"C": v0_rows[20][0] - withdraw_c, "D": v0_rows[20][0] - withdraw_d}, "composed": composed}, "real-meiosis: balances of account 20")
        check(semantic.get("decisions") == [d for d in second["decisions"] if d["kind"] != "unchanged"], "real-meiosis: second merge decisions")
        commit, rejected = semantic["commit"], semantic["commit"]["rejected"]
        check(commit.get("outcome") == "db-rejected" and commit.get("version") == 6 and rejected.get("rejected") is True, "real-meiosis: impossible merge must be db-rejected")
        check("CHECK constraint failed: balance >= 0" in (rejected.get("error") or ""), "real-meiosis: SQLite veto error")
        check(rejected.get("digest_after") == digests["v0"] and rejected.get("integrity") == "ok" and rejected.get("total") == total0, "real-meiosis: rejected merge changed the database")
        check(semantic.get("head_before") == 5 and semantic.get("head_after") == 5 and semantic.get("intent_after") is None, "real-meiosis: rejected merge changed the registry")
        check((commit.get("rollback") or {}).get("removed_points") == [] and (commit.get("rollback") or {}).get("errors") == [], "real-meiosis: rejected merge rollback")
        check(commit["stages"]["b"].get("point_id") is None, "real-meiosis: rejected merge staged a second node")
        check(rm["gc"].get("removed") == [] and rm["gc"].get("errors") == [], "real-meiosis: orphan staged Points")
        calls = registry.get("byzantine_calls") or {}
        check(all(calls.get(k, 0) > 0 for k in ("get", "put", "delete")), "real-meiosis: Byzantine replica did not participate")
        pub = rm.get("controller_public_key")
        records = rm.get("signed_records") or []
        check(bool(pub) and "PUBLIC KEY" in pub and len(records) >= 4, "real-meiosis: controller key/records archived")
        for rec in records:
            check(verify_bytes(pub, write_message(rec["key"], rec["term"], rec["value"]), rec.get("sig") or ""), f"real-meiosis: controller signature invalid on {rec.get('key')}")
        samples = registry.get("stored_records") or []
        check(len(samples) == 6, "real-meiosis: 6 stored records sampled from the honest replicas")
        for smp in samples:
            check(mac_valid(smp["secret"], smp["term"], smp["value"], smp["sig"]), f"real-meiosis: response HMAC invalid for {smp.get('replica')}/{smp.get('key')}")
            check(verify_bytes(pub, write_message(smp["key"], smp["term"], smp["value"]), smp.get("write_sig") or ""), f"real-meiosis: stored record not controller-signed ({smp.get('replica')}/{smp.get('key')})")
            check((smp["value"] or {}).get("head") == 5 if smp["key"] == "versions" else smp["value"] is None, f"real-meiosis: stored {smp['key']} on {smp.get('replica')}")
            durable = load(evidence / "sqlite_meiosis_registry" / smp["replica"] / f"{smp['key']}.json")
            check((durable.get("term"), durable.get("value"), durable.get("write_sig")) == (smp["term"], smp["value"], smp.get("write_sig")), f"real-meiosis: durable record differs on {smp.get('replica')}/{smp['key']}")
        final = registry.get("final_versions") or {}
        check(final.get("head") == 5 and sorted(final.get("versions", {})) == ["0", "1", "2", "3", "4", "5"], "real-meiosis: final registry")
        for ver, key in (("0", "v0"), ("1", "A"), ("2", "B"), ("3", "child"), ("4", "C"), ("5", "D")):
            rec = final["versions"].get(ver) or {}
            check(rec.get("protocol") == "karyogamy-2pc" and {n: rec["nodes"][n]["digest"] for n in nodes} == {n: digests[key] for n in nodes}, f"real-meiosis: registry v{ver} digests")
        check(final["versions"]["3"].get("parents") == [1, 2] and "6" not in final["versions"], "real-meiosis: child parents / no rejected version")
        check(rm["teardown"].get("errors") == [], "real-meiosis: teardown errors")
        check(rm["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "real-meiosis: inventory clean")
        check(rm["bytes"]["ratio"] < 0.05, "real-meiosis: patch bytes ratio")
        realmeiosis_runs += 1

    precog_runs = 0
    pc_path = evidence / "precog_demo.json"
    if pc_path.exists():
        pc = load(pc_path)
        check(pc.get("kind") == "precog_demo", "precog: wrong kind")
        check(pc.get("ok") is True and not pc.get("problems"), "precog: ok/problems not clean")
        accounts, transfers = 1024, 40_000
        total0 = sum(100_000 + (i * 37) % 1000 for i in range(accounts))
        check(pc["state"]["accounts"] == accounts and pc["state"]["transfers_per_batch"] == transfers and pc["state"]["initial_total"] == total0, "precog: state")
        check(bool(pc["state"].get("sqlite_version")), "precog: sqlite version recorded")
        spec = {"skewed": (30, 12, 20261226), "uniform": (14, 5000, 20261226)}
        check(sorted(pc["runs"]) == sorted(spec), "precog: runs")

        def pc_oracle(trace: list[int]) -> list[dict]:
            balances = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
            out = []
            for req in trace:
                for k in range(transfers):
                    h = hashlib.sha256(f"MITOSIS/PRECOG/v1/{req}/{k}".encode()).digest()
                    src = int.from_bytes(h[0:2], "big") % (accounts - 1) + 1
                    dst = int.from_bytes(h[2:4], "big") % (accounts - 1) + 1
                    if src == dst:
                        dst = (dst % (accounts - 1)) + 1
                    amount = 1 + int.from_bytes(h[4:6], "big") % 20
                    balances[src] -= amount
                    balances[dst] += amount
                buckets = [sum(balances[i] for i in range(b * 32, (b + 1) * 32)) for b in range(32)]
                out.append({
                    "digest": hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest(),
                    "report": hashlib.sha256(",".join(str(x) for x in buckets).encode()).hexdigest(),
                })
            return out

        for name, (steps, space, seed) in spec.items():
            trace = make_trace(name, steps, seed, space)
            run = pc["runs"][name]
            rec = pc["state"]["traces"][name]
            check(rec.get("requests") == trace and rec.get("steps") == steps and rec.get("space") == space and rec.get("seed") == seed, f"precog {name}: trace is not the seeded trace")
            check(rec.get("sha256") == trace_sha256(trace) == run.get("trace_sha256"), f"precog {name}: trace hash")
            expected = pc_oracle(trace)
            check(run.get("oracle") == expected, f"precog {name}: archived oracle")
            check(run.get("predictor") == {"kind": "LFU over the recent past", "window": 8, "k": 4, "sees_future": False}, f"precog {name}: predictor")
            health = run["warm"]["health"]
            check(health.get("accounts") == accounts and health.get("total_balance") == total0 and health.get("seq") == 0 and health.get("warm_key_on_disk") is False, f"precog {name}: warm state")
            predictor = LFUPredictor(window=8, k=4)
            chain = longest = hits = discarded = 0
            served_hit, served_miss, batch, spec_ms = [], [], [], []
            check(len(run.get("steps", [])) == steps, f"precog {name}: step count")
            for i, (req, st) in enumerate(zip(trace, run.get("steps", []))):
                predicted = predictor.predict()
                hit = req in predicted
                check(st.get("step") == i and st.get("req") == req and st.get("predicted") == predicted, f"precog {name} step {i}: predictions not re-derivable from the past")
                check(st.get("hit") is hit, f"precog {name} step {i}: hit flag")
                check(st.get("digest") == expected[i]["digest"] and all(st.get(k) is True for k in ("digest_ok", "report_ok", "seq_ok")), f"precog {name} step {i}: state != sequential oracle")
                check(st.get("seq") == i + 1 and st.get("total") == total0 and st.get("integrity") == "ok", f"precog {name} step {i}: invariants")
                chain = chain + 1 if hit else 0
                longest = max(longest, chain)
                hits += 1 if hit else 0
                discarded += len(predicted) - (1 if hit else 0)
                check(st.get("chain") == chain and st.get("discarded") == len(predicted) - (1 if hit else 0), f"precog {name} step {i}: chain/discarded")
                if hit:
                    check(st.get("primary") == f"universe s{i}", f"precog {name} step {i}: the guessing universe was not promoted")
                    check(st["served_ms"] < st["batch_ms"], f"precog {name} step {i}: a hit was served slower than executing the batch")
                    served_hit.append(st["served_ms"])
                else:
                    served_miss.append(st["served_ms"])
                check(st.get("served_ms", 0) > 0 and st.get("spec_ms", 0) > 0 and st.get("batch_ms", 0) > 0, f"precog {name} step {i}: timings")
                batch.append(st["batch_ms"])
                spec_ms.append(st["spec_ms"])
                predictor.observe(req)
            served = served_hit + served_miss
            s = run.get("summary") or {}
            check(s.get("steps") == steps and s.get("hits") == hits and s.get("misses") == steps - hits and s.get("hit_rate") == round(hits / steps, 4), f"precog {name}: hits/misses")
            check(s.get("served_ms_on_hit") == stats(served_hit) and s.get("served_ms_on_miss") == stats(served_miss), f"precog {name}: served latency stats")
            check(s.get("batch_execution_ms") == stats(batch) and s.get("speculation_ms") == stats(spec_ms), f"precog {name}: batch/speculation stats")
            check(s.get("ready_within_ms") == {str(th): sum(1 for x in spec_ms if x <= th) for th in (1000, 2000, 3000, 5000)}, f"precog {name}: ready-within counts")
            check(s.get("longest_promoted_chain") == longest and s.get("universes_promoted") == hits and s.get("universes_discarded") == discarded, f"precog {name}: chain/promoted/discarded")
            check(s.get("baseline_served_ms_if_nothing_predicted") == round(sum(batch), 2) and s.get("actual_served_ms") == round(sum(served), 2) and s.get("time_in_future_ms") == round(sum(spec_ms), 2), f"precog {name}: totals")
            if name == "uniform":
                check(hits == 0, "precog: the unpredictable control stream must not be predicted")
            else:
                check(0 < hits < steps, "precog: the skewed stream must be partly, not fully, predicted")
        check(pc["teardown"].get("errors") == [], "precog: teardown errors")
        check(pc["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "precog: inventory clean")
        precog_runs += 1

    sentinel_runs = 0
    sn_path = evidence / "sentinel_demo.json"
    if sn_path.exists():
        sn = load(sn_path)
        check(sn.get("kind") == "sentinel_demo" and sn.get("version") == 20, "sentinel: wrong kind")
        check(sn.get("ok") is True and not sn.get("problems"), "sentinel: ok/problems not clean")
        accounts, transfers, floor = 1024, 1500, 50_000
        bombs, mints, latent = {6, 21, 33}, {11, 27}, 19
        trace = list(range(1, 41))
        total0 = sum(100_000 + (i * 37) % 1000 for i in range(accounts))

        def sn_kind(req: int) -> str:
            return "bomb" if req in bombs else "mint" if req in mints else "latent" if req == latent else "transfer"

        def sn_transfers(req: int) -> list[list[int]]:
            if sn_kind(req) == "bomb":
                return []
            if sn_kind(req) == "latent":
                return [[314, 777, 60_000], [120, 121, 300]]
            out = []
            for k in range(transfers):
                h = hashlib.sha256(f"MITOSIS/SENTINEL/v1/{req}/{k}".encode()).digest()
                src = int.from_bytes(h[0:2], "big") % (accounts - 1) + 1
                dst = int.from_bytes(h[2:4], "big") % (accounts - 1) + 1
                if src == dst:
                    dst = (dst % (accounts - 1)) + 1
                out.append([src, dst, 1 + int.from_bytes(h[4:6], "big") % 40])
            return out

        def sn_replay(requests: list[int], skip: tuple[int, ...] = ()) -> dict[int, int]:
            balances = {i: 100_000 + (i * 37) % 1000 for i in range(accounts)}
            for req in requests:
                if req in skip:
                    continue
                for src, dst, amount in sn_transfers(req):
                    balances[src] -= amount
                    balances[dst] += amount
                if sn_kind(req) == "mint":
                    balances[900] += 25_000
            return balances

        def sn_digest(balances: dict[int, int]) -> str:
            return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest()

        st = sn["state"]
        check(st["accounts"] == accounts and st["transfers_per_request"] == transfers and st["initial_total"] == total0 and st["floor"] == floor, "sentinel: state")
        check(st["trace"] == trace and st["kinds"] == {str(r): sn_kind(r) for r in trace}, "sentinel: trace and request kinds")
        guard = sn["guard"]
        steps, commits, promoted = guard["steps"], guard["commits"], guard["promoted"]
        check(len(steps) == 40 and [s["req"] for s in steps] == trace, "sentinel: one guarded step per request")
        seen: list[int] = []
        for s in steps:
            req = s["req"]
            check(s["kind"] == sn_kind(req) and s["inherited"] is True, f"sentinel step {s['step']}: kind/inheritance")
            check(s["commit"] == len(seen) and s["point"] == commits[len(seen)]["point"], f"sentinel step {s['step']}: forked from the commit of the state it guarded")
            if sn_kind(req) in ("bomb", "mint"):
                expected_why = "crashed" if sn_kind(req) == "bomb" else "corrupt"
                check(s["outcome"] == "discarded" and s.get("why") == expected_why and s.get("reality_untouched") is True, f"sentinel step {s['step']}: a {sn_kind(req)} must be discarded, reality untouched")
                if expected_why == "crashed":
                    check(bool(s.get("error")) and s.get("future_answers_after") is False and not s.get("future"), f"sentinel step {s['step']}: the future really died")
                else:
                    check(s["future"]["total"] == total0 + 25_000 and s["future"]["stores_consistent"] is True and any("not conserved" in r for r in s["verdict"]["reasons"]), f"sentinel step {s['step']}: the mint is consistent and still rejected")
            else:
                seen.append(req)
                check(s["outcome"] == "promoted" and s["verdict"]["healthy"] is True, f"sentinel step {s['step']}: a healthy future is promoted")
                check(s["future"]["digest"] == sn_digest(sn_replay(seen)), f"sentinel step {s['step']}: the future equals the oracle")
            check(s["reality"]["digest"] == sn_digest(sn_replay(seen)) and s["reality"]["total"] == total0 and s["digest_ok"] is True and s["reality"]["stores_consistent"] is True and s["reality"]["processed"] == len(seen), f"sentinel step {s['step']}: reality equals the sequential oracle")
        check(promoted == seen == [r for r in trace if sn_kind(r) in ("transfer", "latent")], "sentinel: exactly the healthy requests were promoted")
        check(len(commits) == len(promoted) + 1 and len({c["point"] for c in commits}) == len(commits), "sentinel: one distinct Point per commit")
        for k, c in enumerate(commits):
            check(c["after"] == k and c["digest"] == sn_digest(sn_replay(promoted[:k])), f"sentinel commit {k}: equals the oracle")
        summ = guard["summary"]
        crashed = [s for s in steps if s.get("why") == "crashed"]
        corrupt = [s for s in steps if s.get("why") == "corrupt"]
        check(summ["requests"] == 40 and summ["promoted"] == len(promoted) and summ["discarded_crashed"] == 3 and summ["discarded_corrupt"] == 2 and summ["commits"] == len(commits), "sentinel: guard counts")
        check(summ["guard_ms"] == stats([s["guard_ms"] for s in steps]) and summ["future_ms"] == stats([s["future_ms"] for s in steps]) and summ["ready_ms"] == stats([s["ready_ms"] for s in steps]), "sentinel: guard latency stats")
        check(summ["reality_equals_oracle"] is True and summ["discards_left_reality_untouched"] is True, "sentinel: guard summary flags")
        history = [sn_replay(promoted[:k]) for k in range(len(promoted) + 1)]
        mins = [min(b.values()) for b in history]
        flags = [x < floor for x in mins]
        check(flags == sorted(flags) and not flags[0] and flags[-1], "sentinel: the audit rule is monotone over the real history")
        audit = sn["audit"]
        check(audit["min_balance"] == mins[-1] < floor and audit["passed"] is False and audit["commit"] == len(commits) - 1 and audit["digest"] == sn_digest(history[-1]), "sentinel: audit at HEAD finds the violation")
        bi = sn["bisect"]
        lo, hi, probes = 0, len(promoted), []
        while lo < hi:
            mid = (lo + hi) // 2
            bad = flags[mid]
            probes.append({"lo": lo, "hi": hi, "mid": mid, "bad": bad})
            hi, lo = (mid, lo) if bad else (hi, mid + 1)
        check(bi["probes"] == probes and bi["first_bad"] == lo and len(probes) <= 6, "sentinel: bisect trace re-derived from the oracle")
        check(bi["culprit"] == promoted[lo - 1] == latent and bi["kind"] == "latent" and bi["commits"] == len(commits) and bi["linear_scan_would_need_up_to"] == len(commits) - 2, "sentinel: bisect lands on the latent request")
        for pd in bi["probes_detail"]:
            check(pd["oracle_ok"] is True and pd["min_balance"] == mins[pd["commit"]] and pd["digest"] == sn_digest(history[pd["commit"]]), f"sentinel: probe of commit {pd['commit']} equals the oracle")
        bl = sn["blame"]
        before, after = history[lo - 1], history[lo]
        rows = [{"account": a, "before": before[a], "after": after[a], "delta": after[a] - before[a]} for a in sorted(set(before) | set(after)) if before.get(a) != after.get(a)]
        rows.sort(key=lambda r: (-abs(r["delta"]), r["account"]))
        check(bl["rows"] == rows and bl["rows_changed"] == len(rows) and bl["matches_oracle"] is True and bl["culprit"] == latent and bl["from_commit"] == lo - 1 and bl["to_commit"] == lo, "sentinel: blame is the exact row difference")
        check(bl["largest"]["account"] == 314 and bl["largest"]["delta"] == -60_000 and sum(r["delta"] for r in rows) == 0, "sentinel: blame shows the drain and nothing vanished")
        healed = sn_replay(promoted, (latent,))
        he = sn["heal"]
        check(he["replayed"] == promoted[lo:] and he["from_commit"] == lo - 1 and he["skipped"] == latent, "sentinel: heal replays the history after the culprit")
        check(he["state"]["digest"] == sn_digest(healed) and he["state"]["min_balance"] == min(healed.values()) >= floor and he["state"]["total"] == total0 and he["state"]["processed"] == len(promoted) - 1, "sentinel: healed history equals the oracle without the culprit")
        check(he["equals_oracle"] is True and he["passes_audit"] is True and bool(he["point"]), "sentinel: heal passes the audit")
        ctl = sn["control"]
        check(ctl["as_deployed"]["request"] == min(bombs) and ctl["as_deployed"]["kind"] == "bomb" and ctl["as_deployed"]["requests_survived"] == min(bombs) - 1 and ctl["as_deployed"]["state_after"] is False, "sentinel: the unprotected service dies at the first bomb")
        quiet = ctl["if_crashes_were_patched_out"]
        quiet_hist = [r for r in trace if sn_kind(r) != "bomb"]
        check(quiet["digest"] == sn_digest(sn_replay(quiet_hist)) and quiet["equals_oracle"] is True and quiet["minted"] == 50_000 and quiet["processed"] == 37, "sentinel: patched control equals the oracle and shows the minted money")
        check(quiet["stores_consistent"] is True and quiet["integrity"] == "ok" and quiet["audit"]["passed"] is False and quiet["guard_verdict"]["healthy"] is False, "sentinel: patched control is consistent, corrupt and would have been caught by the guard")
        check(sn["teardown"].get("errors") == [], "sentinel: teardown errors")
        check(sn["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "sentinel: inventory clean")
        sentinel_runs += 1

    evolve_genetic_runs = 0
    eg_path = evidence / "evolve_genetic_demo.json"
    if eg_path.exists():
        eg = load(eg_path)
        check(eg.get("kind") == "evolve_demo" and eg.get("version") == 21, "evolve: wrong kind")
        check(eg.get("ok") is True and not eg.get("problems"), "evolve: ok/problems not clean")
        st = eg["state"]
        gens, pop = 8, 8
        check(st["accounts"] == 1024 and st["gene_accounts"] == 128 and st["genes"] == 8 and st["floor"] == 30_000
              and st["amount_range"] == [10_000, 60_000] and st["fee_rate_range"] == [0.01, 0.2]
              and st["generations"] == gens and st["population"] == pop and st["budget_per_arm"] == gens * pop, "evolve: state")
        base0 = {i: (0 if i == 0 else 100_000 + (i * 37) % 1000) for i in range(1024)}
        check(st["initial_total"] == sum(base0.values()), "evolve: initial total (the house starts empty)")
        check(bool(st.get("sqlite_version")), "evolve: sqlite version recorded")
        # Replay the whole experiment with the oracle in place of the 128 machines.
        search = Search(st["seed"], generations=gens, population=pop)
        batch = search.next_batch()
        while batch:
            batch = search.next_batch([verdict_of(base0, ind) for ind in batch])
        replay = search.individuals
        inds = eg["individuals"]
        check(len(inds) == len(replay) == 2 * gens * pop, "evolve: one recorded individual per evaluation")

        def eg_rows(balances: dict) -> dict:
            return {str(k): {"balance": int(v)} for k, v in sorted(balances.items())}

        images = {x["id"]: verdict_of(base0, x)["balances"] for x in replay if x["valid"]}
        composed = 0
        replayed = {x["id"]: x for x in replay}

        def by_id_genome(i: int) -> list:
            return replayed[i]["genome"]

        for rec, exp in zip(inds, replay):
            tag = f"evolve #{exp['id']} {exp['kind']} gen {exp['generation']}"
            live = rec.get("live") or {}
            check(rec["id"] == exp["id"] and rec["kind"] == exp["kind"] and rec["generation"] == exp["generation"], f"{tag}: identity")
            check(rec["genome"] == exp["genome"] and rec.get("parents") == exp.get("parents") and rec.get("inherited_from_a") == exp.get("inherited_from_a")
                  and rec.get("zygote") == exp.get("zygote") and rec.get("mutation") == exp.get("mutation"), f"{tag}: genome, parents, mask and mutation as drawn by the seeded replay")
            check(rec["valid"] == exp["valid"] and rec["lethal"] == exp["lethal"] and rec["fitness"] == exp["fitness"], f"{tag}: live verdict equals the oracle")
            check(live.get("matches_oracle") is True and live.get("inherited") is True and "error" not in live and live.get("digest_ok", True) is True, f"{tag}: live checks")
            check((live.get("destroyed") or {}).get("errors") == [], f"{tag}: destroyed cleanly")
            seen = live.get("live") or {}
            if exp["lethal"] == "database":
                check(live.get("vetoed_by") == "SQLite CHECK constraint" and "CHECK constraint" in (rec.get("reason") or ""), f"{tag}: refused by the database")
            elif exp["lethal"] == "floor":
                check(live.get("vetoed_by") == "solvency floor" and (seen.get("below_floor") or 0) >= 1, f"{tag}: refused by the floor")
            else:
                check(exp["valid"] is True and live.get("vetoed_by") is None and seen.get("house") == exp["fitness"] and seen.get("below_floor") == 0 and seen.get("integrity") == "ok", f"{tag}: viable with the oracle's fitness")
            if exp["kind"] == "child":
                pa, pb = exp["parents"]
                mask = exp["inherited_from_a"]
                merged = merge3(eg_rows(base0), eg_rows(gamete(images[pa], by_id_genome(pa), mask)),
                                eg_rows(gamete(images[pb], by_id_genome(pb), [not x for x in mask])), columns={"balance": "additive"})
                updates, _ = child_patch(merged, eg_rows(base0))
                check(merged["ok"] and live.get("merge") == merged["summary"] and live.get("patch_rows") == len(updates) > 0
                      and "merge3" in (live.get("birth") or {}).get("how", ""), f"{tag}: born from the three-way merge of two gametes")
                composed += merged["summary"].get("delta-compose", 0)
        s, es = eg["summary"], search.summary()
        check(all(s.get(k) == es[k] for k in ("seed", "generations", "population", "genes", "evaluated", "champion", "random_search_best", "lethal", "viable", "per_generation")), "evolve: summary equals the replay")
        check(s.get("fitness_by_generation") == [g["best_fitness"] for g in es["per_generation"]]
              and s.get("improvement_vs_first_generation") == es["champion"]["fitness"] - es["per_generation"][0]["best_fitness"]
              and s.get("evolved_beats_random") is (es["champion"]["fitness"] > es["random_search_best"]["fitness"]), "evolve: progress and the comparison with random search")
        check(s.get("crossover_births") == (gens - 1) * pop and s.get("delta_composed_cells") == composed and s.get("organisms") == 2 * gens * pop
              and s.get("organism_ready_ms") == stats([x["live"]["ready_ms"] for x in inds]), "evolve: births, composed cells, ready times")
        sweep = offline_sweep(400)
        check(all(eg["offline_sweep"].get(k) == v for k, v in sweep.items()), "evolve: the offline sweep re-derived")
        check(eg["teardown"].get("errors") == [], "evolve: teardown errors")
        check(eg["inventory_after"] == {"machines": 0, "points": 0, "networks": 0, "disks": 0}, "evolve: inventory clean")
        evolve_genetic_runs += 1

    baseline = evidence / "cold_baseline.json"
    if baseline.exists():
        cold = load(baseline)
        check(cold["kind"] == "cold_baseline", "cold_baseline: wrong kind")
        for rec in cold["records"]:
            check("error" not in rec, f"cold_baseline: worker {rec['worker']} error")
            check(rec["value"] == job.solve(oracle, cold["item"]), f"cold_baseline: worker {rec['worker']} oracle mismatch")
        check(cold["median_ready_ms"] > 0, "cold_baseline: missing median")

    print(f"RFC3161 evidence stamp: {'verified' if stamp_verified else 'not stamped'}")
    print(f"MITOSIS evidence check: {len(runs)} runs, {lineage_count} lineage nodes, {plasma_nodes} cluster nodes, {karyo_versions} cluster versions, {sigkill_scenarios} SIGKILL scenarios, {meiosis_child} meiosis child, {ledger_runs} ledger run, {quorum_runs} quorum run, {repeat_sets} repeat sets, {crosshost_runs} cross-host quorum run, {sql_runs} SQL run, {bft_runs} Byzantine BFT runs, {sqlite_runs} SQLite real-workload run, {merge_runs} SQLite merge run, {hot_runs} hot-fork SQLite run, {whatif_runs} what-if SQLite run, {clu_runs} cluster SQLite 2PC run, {evo_runs} what-if evolution run, {cfork_runs} cluster fork run, {realmeiosis_runs} real SQLite three-way merge run, {precog_runs} PRECOG speculative-futures run, {sentinel_runs} SENTINEL guard-and-bisect run, {evolve_genetic_runs} EVOLVE genetic-search run, {CHECKS} assertions")
    if FAILURES:
        for failure in FAILURES:
            print("FAIL:", failure)
        print(f"FAILED: {len(FAILURES)} assertion(s)")
        return 1
    print("OK: oracle, proof, lineage, descendant check and cold baseline all verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
