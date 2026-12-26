"""Two-node replicated SQLite cluster on Virtax: paired Points + 2PC + SIGKILL.

Two warm VMs each hold a full in-memory SQLite replica. V0 is a pair of Points.
A paired fork runs prepare on both; one node is SIGKILLed while prepared, the
survivor aborts (no partial state). A fresh pair forked from V0 then commits the
transaction with 2PC, capturing V1 as a pair of Points which is re-probed from
fresh forks.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import secrets
import shutil
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import virtax  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms, _post_json, machine_address, wait_health  # noqa: E402

ACCOUNTS = 1024
TXN = {"id": "T1", "transfers": [[1, 2, 500], [3, 4, 300]]}
LEDGER_DIR = ROOT / "evidence" / "sqlite_cluster_ledger"


def initial_balances() -> dict[int, int]:
    return {i: 100_000 + (i * 37) % 1000 for i in range(ACCOUNTS)}


def digest(bal: dict[int, int]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(bal.items())).encode()).hexdigest()


def apply_txn(bal: dict[int, int], txn: dict) -> dict[int, int]:
    out = dict(bal)
    for src, dst, amount in txn["transfers"]:
        out[src] -= amount
        out[dst] += amount
    return out


def expected_changes(bal: dict[int, int], txn: dict) -> dict[str, list[int]]:
    cur = apply_txn(bal, txn)
    touched = sorted({i for tr in txn["transfers"] for i in tr[:2]})
    return {str(i): [bal[i], cur[i]] for i in touched if bal[i] != cur[i]}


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


def kill_fork(client, fork: dict) -> dict:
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
    return {"signal": "SIGKILL (force stop + remove)", "kill_ms": _ms(time.perf_counter() - t), "errors": errors}


def run_cmd(fork: dict, cmd: dict) -> dict:
    t = time.perf_counter()
    resp = _post_json(fork["address"], 8000, "/run", {"work": [{"index": 0, "item": cmd}]})
    value = resp["results"][0]["value"]
    return {"value": value, "run_ms": _ms(time.perf_counter() - t), "response_ms": resp["ms"],
            "marker": resp.get("marker"), "boot_nonce": resp.get("boot_nonce")}


def capture(client, machine_id: str, name: str, labels: dict) -> str:
    return client.machine.capture(machine_id, name=name, labels=labels, wait=True).id


def main() -> int:
    started = time.perf_counter()
    problems: list[str] = []
    run_id = secrets.token_hex(4)
    init = initial_balances()
    total0 = sum(init.values())
    after = apply_txn(init, TXN)
    v0_digest = digest(init)
    v1_digest = digest(after)
    exp_changes = expected_changes(init, TXN)
    evidence: dict = {
        "kind": "sqlite_cluster_demo",
        "started_unix": time.time(),
        "state": {"engine": "two replicated in-memory SQLite nodes", "accounts": ACCOUNTS, "initial_total": total0,
                  "oracle_digests": {"v0": v0_digest, "v1": v1_digest}, "oracle_totals": {"v0": total0, "v1": sum(after.values())},
                  "txn": TXN,
                  "expected_changes": exp_changes},
    }
    if LEDGER_DIR.exists():
        shutil.rmtree(LEDGER_DIR)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    ma = Mitosis(name="cluster-a")
    mb = Mitosis(name="cluster-b")
    try:
        wa = ma.provision_warm(ROOT / "demo" / "sqlite_cluster_job.py", name="sqlite-cluster-a")
        wb = mb.provision_warm(ROOT / "demo" / "sqlite_cluster_job.py", name="sqlite-cluster-b")
        ha, hb = wa["health"], wb["health"]
        evidence["nodes"] = {
            "a": {"machine_id": wa["machine_id"], "address": wa["address"], "boot_ms": wa["boot_ms"], "health": ha},
            "b": {"machine_id": wb["machine_id"], "address": wb["address"], "boot_ms": wb["boot_ms"], "health": hb},
        }
        for name, h in (("a", ha), ("b", hb)):
            if h.get("accounts") != ACCOUNTS or h.get("total_balance") != total0 or h.get("pending") is not None:
                problems.append(f"node {name} warm health mismatch: {h}")
            if h.get("warm_key_on_disk") is not False or not h.get("sqlite_version"):
                problems.append(f"node {name} warm metadata bad")
        evidence["state"]["sqlite_version"] = ha.get("sqlite_version")
        la, lb = ma.client, mb.client
        v0a = capture(la, wa["machine_id"], "sqlite-cluster-v0-a", labels_for(run_id, "v0-a"))
        v0b = capture(lb, wb["machine_id"], "sqlite-cluster-v0-b", labels_for(run_id, "v0-b"))
        evidence["v0_points"] = {"a": v0a, "b": v0b}
        for name, client, fork in (("a", la, None), ("b", lb, None)):
            pass

        def fork_pair(points: dict, phase: str) -> dict:
            labels_a = labels_for(run_id, f"{phase}-a")
            labels_b = labels_for(run_id, f"{phase}-b")
            fa = fork_from_point(la, points["a"], f"sqlite-cluster-{phase}-a", labels_a)
            fb = fork_from_point(lb, points["b"], f"sqlite-cluster-{phase}-b", labels_b)
            return {"a": fa, "b": fb, "labels_a": labels_a, "labels_b": labels_b}

        def prepare_pair(pair: dict) -> tuple[dict, dict]:
            pa = run_cmd(pair["a"], {"op": "prepare", "id": TXN["id"], "txns": [TXN]})
            pb = run_cmd(pair["b"], {"op": "prepare", "id": TXN["id"], "txns": [TXN]})
            return pa, pb

        def check_prepare(rec: dict, label: str) -> None:
            v = rec["value"]
            if v.get("txns", [{}])[0].get("id") != TXN["id"] or v.get("txns", [{}])[0].get("changes") != exp_changes:
                problems.append(f"{label} prepare changes mismatch: {v.get('txns')}")
            if v.get("pending") is not True or v.get("txn") != TXN["id"]:
                problems.append(f"{label} prepare state bad: {v}")

        # 1) Prepare both, SIGKILL node A while both are prepared, survivor B aborts.
        crash_pair = fork_pair(evidence["v0_points"], "crash")
        try:
            pa, pb = prepare_pair(crash_pair)
            check_prepare(pa, "crash-A")
            check_prepare(pb, "crash-B")
            killed = kill_fork(la, crash_pair["a"])
            abort_b = run_cmd(crash_pair["b"], {"op": "abort"})
            b_after_abort = run_cmd(crash_pair["b"], {"op": "state"})
            evidence["crash"] = {
                "prepared_a": pa["value"], "prepared_b": pb["value"],
                "kill_a": killed, "abort_b": abort_b,
                "b_state_after_abort": b_after_abort["value"],
                "b_aborted_digest_ok": b_after_abort["value"].get("digest") == v0_digest,
                "b_total_ok": b_after_abort["value"].get("total") == total0,
                "pending_cleared": b_after_abort["value"].get("pending") is False,
            }
            if not (evidence["crash"]["b_aborted_digest_ok"] and evidence["crash"]["b_total_ok"] and evidence["crash"]["pending_cleared"]):
                problems.append(f"crash abort state wrong: {evidence['crash']}")
        finally:
            cleanup_fork(lb, crash_pair["b"])

        # 2) Fresh pair from V0 commits the same transaction (prepare → commit on both).
        retry_pair = fork_pair(evidence["v0_points"], "commit")
        try:
            pa, pb = prepare_pair(retry_pair)
            check_prepare(pa, "commit-A")
            check_prepare(pb, "commit-B")
            ca = run_cmd(retry_pair["a"], {"op": "commit"})
            cb = run_cmd(retry_pair["b"], {"op": "commit"})
            va, vb = ca["value"], cb["value"]
            v1a = capture(la, retry_pair["a"]["machine_id"], "sqlite-cluster-v1-a", labels_for(run_id, "v1-a"))
            v1b = capture(lb, retry_pair["b"]["machine_id"], "sqlite-cluster-v1-b", labels_for(run_id, "v1-b"))
            evidence["commit"] = {
                "prepare_a": pa["value"], "prepare_b": pb["value"],
                "commit_a": va, "commit_b": vb,
                "v1_points": {"a": v1a, "b": v1b},
                "a_digest_ok": va.get("digest") == v1_digest and va.get("total") == total0,
                "b_digest_ok": vb.get("digest") == v1_digest and vb.get("total") == total0,
                "markers_ok": ca["marker"] == ha.get("memory_marker") and cb["marker"] == hb.get("memory_marker")
                              and ca["boot_nonce"] == ha.get("boot_nonce") and cb["boot_nonce"] == hb.get("boot_nonce"),
            }
            if not (evidence["commit"]["a_digest_ok"] and evidence["commit"]["b_digest_ok"] and evidence["commit"]["markers_ok"]):
                problems.append(f"commit pair failed: {evidence['commit']}")
        finally:
            cleanup_fork(la, retry_pair["a"])
            cleanup_fork(lb, retry_pair["b"])

        # 3) Probe fresh forks from the V1 Point pair.
        probes = {}
        for name, client, point, warm_health in (("a", la, evidence["commit"]["v1_points"]["a"], ha),
                                                  ("b", lb, evidence["commit"]["v1_points"]["b"], hb)):
            probe_labels = labels_for(run_id, f"probe-{name}")
            fork = fork_from_point(client, point, f"sqlite-cluster-probe-{name}", probe_labels)
            try:
                st = run_cmd(fork, {"op": "state"})
                val = st["value"]
                probes[name] = {"point": point, "ready_ms": fork["ready_ms"], "state": val,
                                "digest_ok": val.get("digest") == v1_digest, "total_ok": val.get("total") == total0,
                                "marker_ok": st["marker"] == warm_health.get("memory_marker") and st["boot_nonce"] == warm_health.get("boot_nonce")}
                if not (probes[name]["digest_ok"] and probes[name]["total_ok"] and probes[name]["marker_ok"]):
                    problems.append(f"probe {name} failed: {probes[name]}")
            finally:
                cleanup_fork(client, fork)
        evidence["probes"] = probes

        ledger = {
            "head": 1,
            "versions": {
                "0": {"version": 0, "parents": [], "nodes": {"a": {"point_id": v0a, "digest": v0_digest}, "b": {"point_id": v0b, "digest": v0_digest}}, "total": total0, "protocol": "sqlite-cluster-2pc"},
                "1": {"version": 1, "parents": [0], "nodes": {"a": {"point_id": evidence["commit"]["v1_points"]["a"], "digest": v1_digest}, "b": {"point_id": evidence["commit"]["v1_points"]["b"], "digest": v1_digest}}, "total": total0, "protocol": "sqlite-cluster-2pc", "txn": TXN["id"]},
            },
        }
        (LEDGER_DIR / "versions.json").write_text(json.dumps(ledger, indent=2) + "\n")
        evidence["ledger"] = ledger
        evidence["ok"] = not problems
        evidence["problems"] = problems
    finally:
        try:
            teardown = ma.teardown()
        except Exception as exc:  # noqa: BLE001
            teardown = {"errors": [f"{type(exc).__name__}: {exc}"]}
        evidence["teardown"] = teardown
        try:
            evidence["inventory_after"] = ma.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        mb.close()
        ma.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        out = ROOT / "evidence" / "sqlite_cluster_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        summary = {
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "v0_points": evidence.get("v0_points"),
            "crash": {"b_aborted_digest_ok": evidence.get("crash", {}).get("b_aborted_digest_ok"),
                      "b_total_ok": evidence.get("crash", {}).get("b_total_ok"),
                      "pending_cleared": evidence.get("crash", {}).get("pending_cleared"),
                      "kill_signal": evidence.get("crash", {}).get("kill_a", {}).get("signal")},
            "commit": {"a_digest_ok": evidence.get("commit", {}).get("a_digest_ok"),
                       "b_digest_ok": evidence.get("commit", {}).get("b_digest_ok"),
                       "markers_ok": evidence.get("commit", {}).get("markers_ok"),
                       "v1_points": evidence.get("commit", {}).get("v1_points")},
            "probes": {k: {x: v.get(x) for x in ("digest_ok", "total_ok", "marker_ok")} for k, v in (evidence.get("probes") or {}).items()},
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
        }
        print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
