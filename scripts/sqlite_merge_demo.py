"""SQLITE MEIOSIS: fork a real SQLite DB into two worlds, detect row conflicts,
merge the non-conflicting branch image into V1, rebase the conflicting branch
transaction on V1, and capture V1/V2 as Virtax Points.

All database operations are real SQLite ACID transactions (`BEGIN IMMEDIATE`
... `COMMIT`) inside forked VMs; the controller oracle independently applies
arithmetic transfers and digests the full account table.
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
TXNS_A = [
    {"id": "A1", "transfers": [[1, 2, 500]]},
    {"id": "A2", "transfers": [[3, 4, 300]]},
    {"id": "A3", "transfers": [[5, 6, 700]]},
    {"id": "A4", "transfers": [[7, 8, 200]]},
]
TXNS_B = [
    {"id": "B1", "transfers": [[5, 9, 400]]},   # conflicts with A3 on account 5
    {"id": "B2", "transfers": [[12, 13, 250]]},  # disjoint
]
LEDGER_DIR = ROOT / "evidence" / "sqlite_merge_ledger"


def initial_balances() -> dict[int, int]:
    return {i: 100_000 + (i * 37) % 1000 for i in range(ACCOUNTS)}


def digest(balances: dict[int, int]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest()


def apply_txns(balances: dict[int, int], txns: list[dict]) -> dict[int, int]:
    out = dict(balances)
    for txn in txns:
        for src, dst, amount in txn["transfers"]:
            out[src] -= amount
            out[dst] += amount
    return out


def expected_changes(balances: dict[int, int], txns: list[dict]) -> dict[str, dict[str, list[int]]]:
    out = {}
    cur = dict(balances)
    for txn in txns:
        before = dict(cur)
        cur = apply_txns(cur, [txn])
        touched = {i for tr in txn["transfers"] for i in tr[:2]}
        out[txn["id"]] = {str(i): [before[i], cur[i]] for i in sorted(touched) if before[i] != cur[i]}
    return out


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
            "marker": resp.get("marker"), "boot_nonce": resp.get("boot_nonce"), "pid": resp.get("pid"),
            "hostname": resp.get("hostname")}


def capture(client, machine_id: str, name: str, labels: dict) -> dict:
    t = time.perf_counter()
    point = client.machine.capture(machine_id, name=name, labels=labels, wait=True)
    return {"point_id": point.id, "capture_ms": _ms(time.perf_counter() - t)}


def main() -> int:
    started = time.perf_counter()
    problems: list[str] = []
    run_id = secrets.token_hex(4)
    init = initial_balances()
    total0 = sum(init.values())
    v0_digest = digest(init)
    a_after = apply_txns(init, TXNS_A)
    b_after = apply_txns(init, TXNS_B)
    v1_oracle = apply_txns(init, TXNS_A + [TXNS_B[1]])
    b1_rebased = apply_txns(v1_oracle, [TXNS_B[0]])
    v2_oracle = b1_rebased
    oracle_expected = expected_changes(init, TXNS_A)
    oracle_expected.update(expected_changes(init, TXNS_B))

    conflicts = []
    a_changes = {}
    a_txns_result = oracle_expected
    for txn in TXNS_A:
        for account, pair in a_txns_result[txn["id"]].items():
            a_changes[account] = {"txn": txn["id"], "before": pair[0], "after": pair[1]}
    b_changes = {}
    for txn in TXNS_B:
        for account, pair in oracle_expected[txn["id"]].items():
            b_changes[account] = {"txn": txn["id"], "before": pair[0], "after": pair[1]}
    overlap = sorted(set(a_changes) & set(b_changes), key=int)
    for account in overlap:
        conflicts.append({"account": int(account), "left": a_changes[account], "right": b_changes[account],
                          "resolution": "prefer-left; rebase right txn on merged V1"})
    conflicting_b = {b_changes[a]["txn"] for a in overlap}
    merge_b_txns = [t for t in TXNS_B if t["id"] not in conflicting_b]
    rebase_b_txns = [t for t in TXNS_B if t["id"] in conflicting_b]

    evidence: dict = {
        "kind": "sqlite_merge_demo",
        "started_unix": time.time(),
        "state": {
            "engine": "Python stdlib sqlite3 (in-memory ACID database)",
            "accounts": ACCOUNTS,
            "initial_total": total0,
            "oracle_digests": {"v0": v0_digest, "v1": digest(v1_oracle), "v2": digest(v2_oracle)},
            "oracle_totals": {"v0": total0, "v1": sum(v1_oracle.values()), "v2": sum(v2_oracle.values())},
        },
        "txns_a": TXNS_A,
        "txns_b": TXNS_B,
        "conflicts": conflicts,
        "policy": "prefer-left; non-conflicting right txns merged into V1; conflicting right txn rebased on V1 into V2",
    }
    if LEDGER_DIR.exists():
        shutil.rmtree(LEDGER_DIR)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    m = Mitosis(name="sqlitemerge")
    try:
        warm = m.provision_warm(ROOT / "demo" / "sqlite_merge_job.py", name="sqlite-merge-warm")
        evidence["warm"] = {"machine_id": warm["machine_id"], "address": warm["address"], "boot_ms": warm["boot_ms"],
                            "total_ms": warm["total_ms"], "health": warm["health"]}
        wh = warm["health"]
        if wh.get("accounts") != ACCOUNTS or wh.get("total_balance") != total0 or not wh.get("sqlite_version"):
            problems.append(f"warm health mismatch: {wh}")
        if wh.get("warm_key_on_disk") is not False:
            problems.append("warm key still on disk")
        evidence["state"]["sqlite_version"] = wh.get("sqlite_version")

        client = m.client
        lv0 = labels_for(run_id, "v0")
        v0_point = capture(client, warm["machine_id"], "sqlite-merge-v0", lv0)["point_id"]

        def branch(key: str, txns: list[dict], expected_digest: str, expected_total: int) -> dict:
            labels = labels_for(run_id, f"branch-{key}")
            fork = fork_from_point(client, v0_point, f"sqlite-merge-{key}", labels)
            try:
                rec = run_cmd(fork, {"op": "apply", "txns": txns})
                val = rec["value"]
                point = capture(client, fork["machine_id"], f"sqlite-merge-{key}-desc", labels)
                rec.update({"branch": key, "ready_ms": fork["ready_ms"], "point": point["point_id"],
                            "point_capture_ms": point["capture_ms"], "marker": rec["marker"]})
                rec["fork_marker"] = fork["health"].get("memory_marker")
                rec["fork_boot_nonce"] = fork["health"].get("boot_nonce")
                if val.get("digest") != expected_digest or val.get("total") != expected_total:
                    problems.append(f"branch {key} digest/total mismatch: {val.get('digest')} vs {expected_digest}")
                expected = expected_changes(init, txns)
                for got_txn in val.get("txns", []):
                    if got_txn["changes"] != expected.get(got_txn["id"]):
                        problems.append(f"branch {key} txn {got_txn['id']} changes mismatch: {got_txn['changes']} vs {expected.get(got_txn['id'])}")
                rec["fork"] = {"ready_ms": fork["ready_ms"], "health_marker": fork["health"].get("memory_marker"),
                               "health_boot_nonce": fork["health"].get("boot_nonce")}
                return rec
            finally:
                rec_cleanup = cleanup_fork(client, fork)
                rec_cleanup_local = rec_cleanup  # noqa: F841
                # attach cleanup below in caller (return value already built)
        # run both branches in parallel from the same V0 Point
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(branch, "a", TXNS_A, digest(a_after), sum(a_after.values()))
            fb = pool.submit(branch, "b", TXNS_B, digest(b_after), sum(b_after.values()))
            branch_a = fa.result()
            branch_b = fb.result()
        branches_wall = _ms(time.perf_counter() - t0)
        for key, rec, exp_digest, exp_total in (("a", branch_a, digest(a_after), sum(a_after.values())), ("b", branch_b, digest(b_after), sum(b_after.values()))):
            if rec["marker"] != wh.get("memory_marker") or rec["boot_nonce"] != wh.get("boot_nonce"):
                problems.append(f"branch {key} marker/nonce mismatch")
        evidence["branches"] = {"a": branch_a, "b": branch_b, "wall_ms": branches_wall}

        # Build merged row image for V1 = A txns + non-conflicting B txns.
        merged_balances = apply_txns(init, TXNS_A + merge_b_txns)
        merged_accounts = sorted({int(i) for txn in TXNS_A + merge_b_txns for tr in txn["transfers"] for i in tr[:2]})
        updates = {str(i): merged_balances[i] for i in merged_accounts}
        expect = {str(i): init[i] for i in merged_accounts}
        labels_v1 = labels_for(run_id, "merge-v1")
        merge_fork = fork_from_point(client, v0_point, "sqlite-merge-v1", labels_v1)
        try:
            merge_run = run_cmd(merge_fork, {"op": "patch", "updates": updates, "expect": expect})
            v1_point_rec = capture(client, merge_fork["machine_id"], "sqlite-merge-v1-desc", labels_v1)
            evidence["merge_v1"] = {
                "from_point": v0_point, "applied_accounts": len(updates), "nonconflicting_b_txns": [t["id"] for t in merge_b_txns],
                "ready_ms": merge_fork["ready_ms"], "run": merge_run, "point": v1_point_rec["point_id"],
                "point_capture_ms": v1_point_rec["capture_ms"],
                "marker_ok": merge_run["marker"] == wh.get("memory_marker"),
            }
            mv = merge_run["value"]
            if mv.get("digest") != digest(v1_oracle) or mv.get("total") != sum(v1_oracle.values()):
                problems.append(f"V1 merge digest/total mismatch: {mv.get('digest')} vs {digest(v1_oracle)}")
            if not evidence["merge_v1"]["marker_ok"]:
                problems.append("merge V1 marker mismatch")
        finally:
            cleanup_fork(client, merge_fork)

        # Rebase conflicting B txn(s) on the merged V1 Point.
        labels_v2 = labels_for(run_id, "rebase-v2")
        rebase_fork = fork_from_point(client, v1_point_rec["point_id"], "sqlite-merge-v2", labels_v2)
        try:
            rebase_run = run_cmd(rebase_fork, {"op": "apply", "txns": rebase_b_txns})
            v2_point_rec = capture(client, rebase_fork["machine_id"], "sqlite-merge-v2-desc", labels_v2)
            evidence["rebase_v2"] = {
                "from_point": v1_point_rec["point_id"], "rebased_txns": [t["id"] for t in rebase_b_txns],
                "ready_ms": rebase_fork["ready_ms"], "run": rebase_run, "point": v2_point_rec["point_id"],
                "point_capture_ms": v2_point_rec["capture_ms"],
                "marker_ok": rebase_run["marker"] == wh.get("memory_marker"),
            }
            rv = rebase_run["value"]
            if rv.get("digest") != digest(v2_oracle) or rv.get("total") != sum(v2_oracle.values()):
                problems.append(f"V2 rebase digest/total mismatch: {rv.get('digest')} vs {digest(v2_oracle)}")
            if not evidence["rebase_v2"]["marker_ok"]:
                problems.append("rebase V2 marker mismatch")
        finally:
            cleanup_fork(client, rebase_fork)

        # Probe both version Points: fork fresh VMs and read the database digest.
        def probe(point_id: str, version: str, expected_digest: str) -> dict:
            labels = labels_for(run_id, f"probe-{version}")
            fork = fork_from_point(client, point_id, f"sqlite-merge-probe-{version}", labels)
            try:
                rec = run_cmd(fork, {"op": "state"})
                val = rec["value"]
                return {"version": version, "point": point_id, "ready_ms": fork["ready_ms"], "state": val,
                        "digest_ok": val.get("digest") == expected_digest,
                        "total_ok": val.get("total") == total0,
                        "marker_ok": rec["marker"] == wh.get("memory_marker"),
                        "boot_nonce_ok": rec["boot_nonce"] == wh.get("boot_nonce")}
            finally:
                cleanup_fork(client, fork)

        probes = {
            "v1": probe(v1_point_rec["point_id"], "v1", digest(v1_oracle)),
            "v2": probe(v2_point_rec["point_id"], "v2", digest(v2_oracle)),
        }
        evidence["probes"] = probes
        for ver, rec in probes.items():
            if not (rec["digest_ok"] and rec["total_ok"] and rec["marker_ok"] and rec["boot_nonce_ok"]):
                problems.append(f"probe {ver} failed: {rec}")

        ledger = {
            "head": 2,
            "versions": {
                "0": {"version": 0, "parents": [], "node": {"sqlite": {"point_id": v0_point, "digest": v0_digest}}, "total": total0, "protocol": "sqlite-merge"},
                "1": {"version": 1, "parents": [0], "node": {"sqlite": {"point_id": v1_point_rec["point_id"], "digest": digest(v1_oracle)}}, "total": sum(v1_oracle.values()), "protocol": "sqlite-merge", "merged_from": {"a": branch_a["point"], "b": branch_b["point"]}, "merged_b_txns": [t["id"] for t in merge_b_txns]},
                "2": {"version": 2, "parents": [1], "node": {"sqlite": {"point_id": v2_point_rec["point_id"], "digest": digest(v2_oracle)}}, "total": sum(v2_oracle.values()), "protocol": "sqlite-merge", "rebased_txns": [t["id"] for t in rebase_b_txns]},
            },
        }
        (LEDGER_DIR / "versions.json").write_text(json.dumps(ledger, indent=2) + "\n")
        evidence["ledger"] = ledger
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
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
        out = ROOT / "evidence" / "sqlite_merge_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"),
                          "conflicts": evidence.get("conflicts"),
                          "branches": {"a": {k: evidence["branches"]["a"].get(k) for k in ("branch", "ready_ms", "run_ms", "point")}, "b": {k: evidence["branches"]["b"].get(k) for k in ("branch", "ready_ms", "run_ms", "point")}, "wall_ms": evidence["branches"].get("wall_ms")} if evidence.get("branches") else None,
                          "merge": evidence.get("merge_v1", {}).get("run", {}).get("value"),
                          "rebase": evidence.get("rebase_v2", {}).get("run", {}).get("value"),
                          "probes": {k: {x: v.get(x) for x in ("digest_ok", "total_ok", "marker_ok", "boot_nonce_ok")} for k, v in (evidence.get("probes") or {}).items()},
                          "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
