"""Quorum KARYOGAMY demo: 3 replica ledger, kill 1 -> commit with 2/3, fencing,
orphan staged-Point GC, kill 2 -> quorum unavailable."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

os.environ.setdefault("SYNGAMY_CELLS", "1024")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger, QuorumUnavailable  # noqa: E402

NODES = ("a", "b")
REPL_DIR = ROOT / "evidence" / "quorum_replicas"
REPLICA_SCRIPT = ROOT / "scripts" / "ledger_replica.py"
TXNS = {"tx-1": {"a": [1], "b": [2]}, "tx-2": {"a": [3], "b": [4]}, "tx-3": {"a": [5], "b": [6]}, "tx-orphan": {"a": [7], "b": [8]}}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def build_arena(node: str, order: list[str]) -> bytearray:
    arena = bytearray(job.CELLS * job.CELL_BYTES)
    cb = job.CELL_BYTES
    for i in range(job.CELLS):
        arena[i * cb:(i + 1) * cb] = job.initial_cell(i)
    for tid in order:
        for c in TXNS[tid].get(node, []):
            arena[c * cb:(c + 1) * cb] = job.make_cell(c, tid)
    return arena


def digest(arena: bytearray) -> str:
    return hashlib.sha256(arena).hexdigest()


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=4) as r:
        return json.loads(r.read().decode())


def http_json(url: str, method: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


import urllib.error  # noqa: E402

def main() -> int:
    started = time.perf_counter()
    oracle = {f"v{v}": {n: digest(build_arena(n, order)) for n in NODES} for v, order in {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"], 3: ["tx-1", "tx-2", "tx-3"]}.items()}
    problems: list[str] = []
    evidence: dict = {"kind": "quorum_demo", "started_unix": time.time(), "nodes": list(NODES), "txns": TXNS, "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "oracle_digests": oracle}, "replicas": [], "kills": [], "fencing": None, "gc": None, "noquorum": None}
    if REPL_DIR.exists():
        import shutil
        shutil.rmtree(REPL_DIR)
    procs: list[subprocess.Popen] = []
    urls: list[str] = []
    p = Plasmogamy(name="quorum")
    try:
        for i in (1, 2, 3):
            port = free_port()
            d = REPL_DIR / f"r{i}"
            d.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen([sys.executable, str(REPLICA_SCRIPT), "--port", str(port), "--dir", str(d)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            urls.append(url)
            for _ in range(100):
                try:
                    if get_json(url + "/health").get("ok"):
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(0.05)
            else:
                raise RuntimeError(f"replica {i} did not start")
            evidence["replicas"].append({"id": f"r{i}", "url": url, "dir": str(d)})
        q = QuorumLedger(urls)
        state0 = p.provision_cluster(str(ROOT / "demo" / "arena_job.py"), nodes=NODES, env={"SYNGAMY_CELLS": str(job.CELLS), "SYNGAMY_CELL_BYTES": str(job.CELL_BYTES)})
        state0.pop("_wall_ms", None)
        v0 = p.capture_state(0); v0.pop("capture_wall_ms", None)
        for n in NODES:
            if v0[n]["digest"] != oracle["v0"][n]:
                problems.append(f"V0 digest {n} mismatch")
        k = Karyogamy(p, q)
        k.bootstrap(v0, 0)

        def apply(base_state, tid):
            run = p.apply_transaction(base_state, tid, TXNS[tid])
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error") or sorted(rec.get("changed_cells", [])) != sorted(TXNS[tid].get(n, [])):
                    problems.append(f"{tid}/{n} apply bad")
            return {n: run["nodes"][n]["changed"] for n in NODES}

        patches1 = apply(k.state_of(0), "tx-1")
        res1 = k.commit(0, patches1, version=1, expect=oracle["v1"])
        evidence["commit_v1"] = {"outcome": res1.get("outcome"), "term": q.term, "head": k.head()}
        if res1.get("outcome") != "committed" or k.head()["head"] != 1:
            problems.append("V1 quorum commit failed")
        evidence["replica_heads_after_v1"] = {f"r{i+1}": (get_json(urls[i] + "/data/versions").get("value", {}).get("head")) for i in range(3)}

        # Kill one replica -> commit V2 with 2/3.
        procs[2].kill(); procs[2].wait(timeout=5)
        evidence["kills"].append({"replica": "r3", "action": "SIGKILL", "returncode": procs[2].returncode})
        patches2 = apply(k.state_of(1), "tx-2")
        res2 = k.commit(1, patches2, version=2, expect=oracle["v2"])
        evidence["commit_v2"] = {"outcome": res2.get("outcome"), "term": q.term, "head": k.head()}
        if res2.get("outcome") != "committed" or k.head()["head"] != 2:
            problems.append("V2 quorum commit with 2/3 failed")
        evidence["replica_heads_after_v2"] = {f"r{i+1}": (get_json(urls[i] + "/data/versions").get("value", {}).get("head")) for i in range(2)}

        # Fencing: a stale term must be rejected by the replica.
        stale_status, stale_body = http_json(urls[0] + "/data/versions", "PUT", {"term": 1, "value": {"head": 999, "versions": {}}})
        evidence["fencing"] = {"url": urls[0], "stale_term": 1, "status": stale_status, "body": stale_body, "head_after": q.load_versions().get("head")}
        if stale_status != 409 or stale_body.get("error") != "stale-term" or evidence["fencing"]["head_after"] != 2:
            problems.append(f"fencing failed: {stale_status} {stale_body}")

        # Orphan GC: stage a Point without an intent, GC must remove it and keep committed points.
        patches_orphan = apply(k.state_of(2), "tx-orphan")
        orphan = k._stage_node("a", k.state_of(2)["a"]["point_id"], patches_orphan["a"], 99, None)
        orphan_id = orphan.get("point_id")
        if not orphan_id:
            problems.append(f"orphan stage failed: {orphan.get('error')}")
        gc = k.gc_orphans()
        gone = False
        if orphan_id:
            try:
                p.client.point.get(orphan_id); gone = False
            except Exception:  # noqa: BLE001
                gone = True
        evidence["gc"] = {"orphan_point": orphan_id, "removed": gc.get("removed"), "kept_count": len(gc.get("kept", [])), "errors": gc.get("errors"), "orphan_gone": gone}
        if orphan_id not in gc.get("removed", []) or not gone:
            problems.append(f"orphan GC failed: {gc}")

        # Prepare the next transaction while quorum is still available; then kill
        # the second replica so only 1/3 is alive and the commit must fail.
        patches3 = apply(k.state_of(2), "tx-3")
        procs[1].kill(); procs[1].wait(timeout=5)
        evidence["kills"].append({"replica": "r2", "action": "SIGKILL", "returncode": procs[1].returncode})
        err = None
        try:
            k.commit(2, patches3, version=3, expect=oracle["v3"])
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        r1_versions = get_json(urls[0] + "/data/versions")
        try:
            r1_intent = get_json(urls[0] + "/data/intent")
        except Exception:  # noqa: BLE001
            r1_intent = None
        read_err = None
        try:
            q.load_versions()
        except Exception as exc:  # noqa: BLE001
            read_err = f"{type(exc).__name__}: {exc}"
        evidence["noquorum"] = {"commit_error": err, "read_error": read_err, "r1_versions_head": (r1_versions or {}).get("value", {}).get("head"), "r1_intent": r1_intent, "reachable": len(q._reachable())}
        if err is None or "QuorumUnavailable" not in (err or "") or read_err is None or (r1_versions or {}).get("value", {}).get("head") != 2:
            problems.append(f"no-quorum behavior wrong: {evidence['noquorum']}")
        if (r1_intent or {}).get("value") is not None:
            problems.append("intent was written on a single replica")
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                try: proc.wait(timeout=5)
                except Exception: pass
        evidence["teardown"] = p.teardown()
        p.close()
    out = ROOT / "evidence" / "quorum_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"), "commit_v1": evidence.get("commit_v1"), "replica_heads_after_v1": evidence.get("replica_heads_after_v1"), "commit_v2": evidence.get("commit_v2"), "replica_heads_after_v2": evidence.get("replica_heads_after_v2"), "fencing": evidence.get("fencing"), "gc": evidence.get("gc"), "kills": evidence.get("kills"), "noquorum": evidence.get("noquorum"), "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
