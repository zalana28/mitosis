"""Cross-host quorum demo: 3 ledger replicas on 3 separate Boxd machines over HTTPS.

Failure is injected through each replica's /admin/offline endpoint (a replica that
returns 503 for every request) - the same semantics as a crashed remote replica.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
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
URLS = [u for u in os.environ.get("QUORUM_URLS", "").split(",") if u]
TXNS = {"tx-1": {"a": [1], "b": [2]}, "tx-2": {"a": [3], "b": [4]}, "tx-3": {"a": [5], "b": [6]}, "tx-orphan": {"a": [7], "b": [8]}}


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


ADMIN_TOKEN = os.environ.get("QUORUM_ADMIN_TOKEN")
DATA_TOKEN = os.environ.get("QUORUM_TOKEN")


def _headers(token):
    return {"X-Ledger-Token": token} if token else {}


def get_url(url: str, timeout: float = 8.0):
    try:
        req = urllib.request.Request(url, headers=_headers(ADMIN_TOKEN))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}


def http_json(url: str, method: str, payload: dict, timeout: float = 8.0):
    hdr = {"Content-Type": "application/json", **_headers(DATA_TOKEN or ADMIN_TOKEN)}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=hdr, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}


import urllib.error  # noqa: E402

def main() -> int:
    started = time.perf_counter()
    oracle = {f"v{v}": {n: digest(build_arena(n, order)) for n in NODES} for v, order in {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"], 3: ["tx-1", "tx-2", "tx-3"]}.items()}
    problems: list[str] = []
    evidence: dict = {"kind": "quorum_crosshost_demo", "started_unix": time.time(), "nodes": list(NODES), "txns": TXNS, "replica_urls": URLS, "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "oracle_digests": oracle}, "kills": [], "fencing": None, "gc": None, "noquorum": None}
    p = Plasmogamy(name="qx")
    try:
        if len(URLS) != 3:
            raise SystemExit("QUORUM_URLS must list 3 replica URLs")
        q = QuorumLedger(URLS, token=DATA_TOKEN)
        evidence["replica_health_before"] = [{ "url": u, **get_url(u + "/health")[1]} for u in URLS]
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
        evidence["commit_v1"] = {"outcome": res1.get("outcome"), "term": q.term, "head": k.head()["head"]}
        if res1.get("outcome") != "committed" or k.head()["head"] != 1:
            problems.append("V1 cross-host commit failed")
        evidence["heads_v1"] = {u: (get_url(u + "/data/versions")[1] or {}).get("value", {}).get("head") for u in URLS}

        # Host 3 offline -> commit V2 with 2/3 hosts.
        evidence["offline_r3"] = get_url(URLS[2] + "/admin/offline")
        patches2 = apply(k.state_of(1), "tx-2")
        res2 = k.commit(1, patches2, version=2, expect=oracle["v2"])
        evidence["commit_v2"] = {"outcome": res2.get("outcome"), "term": q.term, "head": k.head()["head"]}
        if res2.get("outcome") != "committed" or k.head()["head"] != 2:
            problems.append("V2 cross-host commit with 2/3 failed")
        evidence["heads_v2"] = {u: (get_url(u + "/data/versions")[1] or {}).get("value", {}).get("head") for u in URLS}

        # Fencing across hosts.
        stale_status, stale_body = http_json(URLS[0] + "/data/versions", "PUT", {"term": 1, "value": {"head": 999, "versions": {}}})
        evidence["fencing"] = {"url": URLS[0], "stale_term": 1, "status": stale_status, "body": stale_body, "head_after": q.load_versions().get("head")}
        if stale_status != 409 or stale_body.get("error") != "stale-term" or evidence["fencing"]["head_after"] != 2:
            problems.append(f"fencing failed: {stale_status} {stale_body}")

        # Orphan staged Point GC.
        patches_orphan = apply(k.state_of(2), "tx-orphan")
        orphan = k._stage_node("a", k.state_of(2)["a"]["point_id"], patches_orphan["a"], 99, None)
        orphan_id = orphan.get("point_id")
        gc = k.gc_orphans()
        gone = False
        if orphan_id:
            try:
                p.client.point.get(orphan_id); gone = False
            except Exception:  # noqa: BLE001
                gone = True
        evidence["gc"] = {"orphan_point": orphan_id, "removed": gc.get("removed"), "kept_count": len(gc.get("kept", [])), "errors": gc.get("errors"), "orphan_gone": gone}
        if not orphan_id or orphan_id not in gc.get("removed", []) or not gone:
            problems.append(f"orphan GC failed: {gc}")

        # Host 2 offline -> 1/3 reachable: commit must fail before staging.
        patches3 = apply(k.state_of(2), "tx-3")
        evidence["offline_r2"] = get_url(URLS[1] + "/admin/offline")
        err = None
        try:
            k.commit(2, patches3, version=3, expect=oracle["v3"])
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        r1_versions = get_url(URLS[0] + "/data/versions")
        r1_intent = get_url(URLS[0] + "/data/intent")
        read_err = None
        try:
            q.load_versions()
        except Exception as exc:  # noqa: BLE001
            read_err = f"{type(exc).__name__}: {exc}"
        evidence["noquorum"] = {"commit_error": err, "read_error": read_err, "r1_versions_head": (r1_versions[1] or {}).get("value", {}).get("head"), "r1_intent": r1_intent[1], "reachable": len(q._reachable())}
        if err is None or "QuorumUnavailable" not in err or read_err is None or evidence["noquorum"]["r1_versions_head"] != 2 or (evidence["noquorum"]["r1_intent"] or {}).get("value") is not None:
            problems.append(f"no-quorum behavior wrong: {evidence['noquorum']}")
        # Bring hosts back online (cleanup for next demos).
        evidence["online_r3"] = get_url(URLS[2] + "/admin/online")
        evidence["online_r2"] = get_url(URLS[1] + "/admin/online")
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    finally:
        evidence["teardown"] = p.teardown()
        p.close()
    out = ROOT / "evidence" / "quorum_crosshost_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"), "replica_urls": URLS, "commit_v1": evidence.get("commit_v1"), "heads_v1": evidence.get("heads_v1"), "commit_v2": evidence.get("commit_v2"), "heads_v2": evidence.get("heads_v2"), "fencing": evidence.get("fencing"), "gc": evidence.get("gc"), "noquorum": evidence.get("noquorum"), "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
