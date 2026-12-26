"""CLUSTER MULTIVERSE: fork a two-node SQLite cluster into two isolated clusters.

A cluster version is a pair of Virtax Points (node A, node B). From the V0 pair
we fork two independent 2-node clusters; cluster T1 commits 2PC transaction T1,
cluster T2 commits 2PC transaction T2 (different real SQLite state). Each
branch captures its own V1 pair of Points, and all four Points are re-probed
from fresh forks. Both worlds stay alive as paired Points.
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
TXNS = {
    "T1": {"id": "T1", "transfers": [[1, 2, 500], [3, 4, 300]]},
    "T2": {"id": "T2", "transfers": [[5, 6, 700], [7, 8, 200]]},
}
LEDGER_DIR = ROOT / "evidence" / "sqlite_cluster_fork_ledger"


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
    v0_digest = digest(init)
    finals = {k: apply_txn(init, txn) for k, txn in TXNS.items()}
    oracle = {
        "v0": {"digest": v0_digest, "total": total0},
        **{k: {"digest": digest(v), "total": sum(v.values()), "changes": expected_changes(init, TXNS[k])} for k, v in finals.items()},
    }
    evidence: dict = {
        "kind": "sqlite_cluster_fork_demo",
        "started_unix": time.time(),
        "state": {"engine": "two-node replicated in-memory SQLite clusters", "accounts": ACCOUNTS, "initial_total": total0,
                  "oracle": oracle, "txns": TXNS},
    }
    if LEDGER_DIR.exists():
        shutil.rmtree(LEDGER_DIR)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    ma = Mitosis(name="cf-a")
    mb = Mitosis(name="cf-b")
    try:
        wa = ma.provision_warm(ROOT / "demo" / "sqlite_cluster_job.py", name="clusterfork-a")
        wb = mb.provision_warm(ROOT / "demo" / "sqlite_cluster_job.py", name="clusterfork-b")
        ha, hb = wa["health"], wb["health"]
        evidence["nodes"] = {
            "a": {"machine_id": wa["machine_id"], "address": wa["address"], "boot_ms": wa["boot_ms"], "health": ha},
            "b": {"machine_id": wb["machine_id"], "address": wb["address"], "boot_ms": wb["boot_ms"], "health": hb},
        }
        for name, h in (("a", ha), ("b", hb)):
            if h.get("accounts") != ACCOUNTS or h.get("total_balance") != total0 or h.get("pending") is not None:
                problems.append(f"node {name} warm health mismatch: {h}")
            if h.get("warm_key_on_disk") is not False or not h.get("sqlite_version"):
                problems.append(f"node {name} metadata bad")
        evidence["state"]["sqlite_version"] = ha.get("sqlite_version")
        la, lb = ma.client, mb.client
        v0a = capture(la, wa["machine_id"], "clusterfork-v0-a", labels_for(run_id, "v0-a"))
        v0b = capture(lb, wb["machine_id"], "clusterfork-v0-b", labels_for(run_id, "v0-b"))
        evidence["v0_points"] = {"a": v0a, "b": v0b}

        def fork_pair(phase: str) -> dict:
            fa = fork_from_point(la, v0a, f"clusterfork-{phase}-a", labels_for(run_id, f"{phase}-a"))
            fb = fork_from_point(lb, v0b, f"clusterfork-{phase}-b", labels_for(run_id, f"{phase}-b"))
            return {"a": fa, "b": fb}

        def run_branch(key: str) -> dict:
            txn = TXNS[key]
            pair = fork_pair(key)
            rec: dict = {"txn": key, "ready_ms": {"a": pair["a"]["ready_ms"], "b": pair["b"]["ready_ms"]}}
            try:
                pa = run_cmd(pair["a"], {"op": "prepare", "id": key, "txns": [txn]})
                pb = run_cmd(pair["b"], {"op": "prepare", "id": key, "txns": [txn]})
                ca = run_cmd(pair["a"], {"op": "commit"})
                cb = run_cmd(pair["b"], {"op": "commit"})
                va, vb = ca["value"], cb["value"]
                v1a = capture(la, pair["a"]["machine_id"], f"clusterfork-{key}-v1-a", labels_for(run_id, f"{key}-v1-a"))
                v1b = capture(lb, pair["b"]["machine_id"], f"clusterfork-{key}-v1-b", labels_for(run_id, f"{key}-v1-b"))
                exp = oracle[key]
                ok_prep = (pa["value"]["txns"][0]["changes"] == exp["changes"] and pb["value"]["txns"][0]["changes"] == exp["changes"]
                           and pa["value"].get("pending") is True and pb["value"].get("pending") is True)
                ok_commit = (va.get("digest") == exp["digest"] and vb.get("digest") == exp["digest"]
                             and va.get("total") == total0 and vb.get("total") == total0
                             and va.get("pending") is False and vb.get("pending") is False)
                markers = (ca["marker"] == ha.get("memory_marker") and cb["marker"] == hb.get("memory_marker")
                           and ca["boot_nonce"] == ha.get("boot_nonce") and cb["boot_nonce"] == hb.get("boot_nonce"))
                if not (ok_prep and ok_commit and markers):
                    problems.append(f"branch {key} failed: prep={ok_prep} commit={ok_commit} markers={markers}")
                rec.update({"prepare_ok": ok_prep, "commit_ok": ok_commit, "markers_ok": markers,
                            "prepare": {"a": pa["value"], "b": pb["value"]}, "commit": {"a": va, "b": vb},
                            "v1_points": {"a": v1a, "b": v1b}})
                return rec
            finally:
                cleanup_fork(la, pair["a"])
                cleanup_fork(lb, pair["b"])

        branches = {"T1": run_branch("T1"), "T2": run_branch("T2")}
        evidence["branches"] = branches
        pts = [p for b in branches.values() for p in b["v1_points"].values()]
        if len(set(pts)) != 4 or any(p in (v0a, v0b) for p in pts):
            problems.append("V1 Points not distinct from each other/V0")

        probes = {}
        for key, branch in branches.items():
            probes[key] = {}
            for name, client, point, health in (("a", la, branch["v1_points"]["a"], ha), ("b", lb, branch["v1_points"]["b"], hb)):
                phase = f"probe-{key}-{name}"
                fork = fork_from_point(client, point, f"clusterfork-{phase}", labels_for(run_id, phase))
                try:
                    st = run_cmd(fork, {"op": "state"})
                    v = st["value"]
                    exp = oracle[key]
                    pr = {"point": point, "ready_ms": fork["ready_ms"], "state": v,
                          "digest_ok": v.get("digest") == exp["digest"],
                          "total_ok": v.get("total") == total0,
                          "marker_ok": st["marker"] == health.get("memory_marker") and st["boot_nonce"] == health.get("boot_nonce")}
                    probes[key][name] = pr
                    if not (pr["digest_ok"] and pr["total_ok"] and pr["marker_ok"]):
                        problems.append(f"probe {phase} failed: {pr}")
                finally:
                    cleanup_fork(client, fork)
        evidence["probes"] = probes

        ledger = {
            "base": 0,
            "versions": {
                "0": {"version": 0, "parents": [], "nodes": {"a": {"point_id": v0a, "digest": v0_digest}, "b": {"point_id": v0b, "digest": v0_digest}}, "total": total0},
                "branch-T1": {"version": 1, "parents": [0], "branch": "T1", "txn": TXNS["T1"], "nodes": {"a": {"point_id": branches["T1"]["v1_points"]["a"], "digest": oracle["T1"]["digest"]}, "b": {"point_id": branches["T1"]["v1_points"]["b"], "digest": oracle["T1"]["digest"]}}, "total": total0},
                "branch-T2": {"version": 1, "parents": [0], "branch": "T2", "txn": TXNS["T2"], "nodes": {"a": {"point_id": branches["T2"]["v1_points"]["a"], "digest": oracle["T2"]["digest"]}, "b": {"point_id": branches["T2"]["v1_points"]["b"], "digest": oracle["T2"]["digest"]}}, "total": total0},
            },
        }
        (LEDGER_DIR / "versions.json").write_text(json.dumps(ledger, indent=2) + "\n")
        evidence["ledger"] = ledger
        evidence["ok"] = not problems
        evidence["problems"] = problems
    finally:
        try:
            evidence["teardown"] = ma.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        try:
            evidence["inventory_after"] = ma.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        mb.close()
        ma.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        out = ROOT / "evidence" / "sqlite_cluster_fork_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        summary = {
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "v0_points": evidence.get("v0_points"),
            "branches": {k: {"prepare_ok": b.get("prepare_ok"), "commit_ok": b.get("commit_ok"), "markers_ok": b.get("markers_ok"), "v1_points": b.get("v1_points"), "digest": b.get("commit", {}).get("a", {}).get("digest")} for k, b in (evidence.get("branches") or {}).items()},
            "probes": {k: {n: {x: p.get(x) for x in ("digest_ok", "total_ok", "marker_ok")} for n, p in v.items()} for k, v in (evidence.get("probes") or {}).items()},
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
        }
        print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
