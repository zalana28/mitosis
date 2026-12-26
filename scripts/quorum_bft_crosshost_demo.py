"""KARYOGAMY 2PC over 3 honest + 1 Byzantine replicas on 4 separate Boxd hosts.

Expects env:
  BFT_URLS         comma-separated 4 HTTPS URLs: honest1, honest2, honest3, byzantine
  BFT_SECRETS      comma-separated 4 per-replica HMAC secrets (s1,s2,s3,s4)
  BFT_TOKEN        data token for /data and /stats
  BFT_ADMIN_TOKEN  admin token for /admin/offline|online
  BFT_SIGNING_KEY  controller RSA private key path
  BFT_PUBKEY       controller RSA public key path
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

os.environ.setdefault("SYNGAMY_CELLS", "1024")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.ledger_crypto import sign_bytes, write_message  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger, QuorumUnavailable  # noqa: E402

NODES = ("a", "b")
URLS = [u.rstrip("/") for u in os.environ.get("BFT_URLS", "").split(",") if u]
SECRETS = [s for s in os.environ.get("BFT_SECRETS", "").split(",") if s]
TOKEN = os.environ.get("BFT_TOKEN")
ADMIN_TOKEN = os.environ.get("BFT_ADMIN_TOKEN")
PRIV = os.environ.get("BFT_SIGNING_KEY")
PUB = os.environ.get("BFT_PUBKEY")
TXNS = {"tx-1": {"a": [1], "b": [2]}, "tx-2": {"a": [3], "b": [4]}}
EVIDENCE = ROOT / "evidence" / "quorum_bft_crosshost_demo.json"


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


def _request(url: str, *, method: str = "GET", payload: dict | None = None, token: str | None = None, timeout: float = 15.0):
    headers = {}
    if token:
        headers["X-Ledger-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode() or "{}")
        except Exception:  # noqa: BLE001
            body = {}
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}


def get_data(url: str, key: str):
    return _request(f"{url}/data/{key}", token=TOKEN)


def get_health(url: str):
    return _request(f"{url}/health")


def http_json(url: str, method: str, payload: dict):
    return _request(url, method=method, payload=payload, token=TOKEN)


def main() -> int:
    started = time.perf_counter()
    if not (len(URLS) == 4 and len(SECRETS) == 4 and TOKEN and ADMIN_TOKEN and PRIV and PUB):
        raise SystemExit("need BFT_URLS/BFT_SECRETS (4 each), BFT_TOKEN, BFT_ADMIN_TOKEN, BFT_SIGNING_KEY, BFT_PUBKEY")
    oracle = {f"v{v}": {n: digest(build_arena(n, order)) for n in NODES}
              for v, order in {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"]}.items()}
    problems: list[str] = []
    evidence: dict = {
        "kind": "quorum_bft_crosshost_demo",
        "started_unix": time.time(),
        "topology": {
            "deployment": "four separate Boxd machines over HTTPS Boxd edge proxies",
            "replicas": 4, "honest": 3, "byzantine": 1,
            "quorum": "3f+1 (f=1): signed 3-of-4 agreement, strict majority",
            "record_signing": "RSA-SHA256 controller signatures; replicas verify with public key",
            "response_signing": "per-replica HMAC-SHA256 over (term, value)",
            "auth": "X-Ledger-Token + separate admin token; HTTPS edge proxies",
            "urls": URLS,
        },
        "nodes": list(NODES), "txns": TXNS,
        "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "oracle_digests": oracle},
        "replicas": [{"id": f"honest{i+1}", "url": URLS[i], "role": "honest"} for i in range(3)]
        + [{"id": "byzantine", "url": URLS[3], "role": "byzantine liar"}],
        "commits": {}, "fencing": {}, "forged_write": {},
    }
    p = Plasmogamy(name="qbftx")
    try:
        evidence["replica_health_before"] = [
            {"id": rid, "url": u, **get_health(u)[1]} for rid, u in
            [(f"honest{i+1}", URLS[i]) for i in range(3)] + [("byzantine", URLS[3])]
        ]
        if not all(h.get("ok") is True for h in evidence["replica_health_before"]):
            problems.append("replica health failed before start")

        q = QuorumLedger(URLS, secrets=dict(zip(URLS, SECRETS)), signing_key=PRIV, token=TOKEN, timeout=15)
        evidence["majority"] = q.majority
        evidence["byzantine"] = {
            "behavior": "returns higher-term fake signed versions/intent and fake 200 write acks without storing",
            "stats_before": _request(URLS[3] + "/stats", token=TOKEN)[1],
        }
        # Forged write without controller signature must be rejected by honest hosts.
        forged_plain, _ = http_json(URLS[0] + "/data/versions", "PUT", {"term": 77777, "value": {"head": 999}})
        forged_bad, _ = http_json(URLS[0] + "/data/versions", "PUT", {"term": 77777, "value": {"head": 999}, "sig": "00" * 32})
        evidence["forged_write"] = {"no_signature_status": forged_plain, "garbage_signature_status": forged_bad}
        if forged_plain != 403 or forged_bad != 403:
            problems.append(f"forged write not rejected: {forged_plain}/{forged_bad}")

        state0 = p.provision_cluster(str(ROOT / "demo" / "arena_job.py"), nodes=NODES,
                                     env={"SYNGAMY_CELLS": str(job.CELLS), "SYNGAMY_CELL_BYTES": str(job.CELL_BYTES)})
        state0.pop("_wall_ms", None)
        v0 = p.capture_state(0); v0.pop("capture_wall_ms", None)
        for n in NODES:
            if v0[n]["digest"] != oracle["v0"][n]:
                problems.append(f"V0 digest {n} mismatch")
        k = Karyogamy(p, q)
        k.bootstrap(v0, 0)
        evidence["bootstrap"] = {"head": k.head(), "term": q.term}

        def apply(base_state, tid):
            run = p.apply_transaction(base_state, tid, TXNS[tid])
            for n in NODES:
                rec = run["nodes"][n]
                if rec.get("error") or sorted(rec.get("changed_cells", [])) != sorted(TXNS[tid].get(n, [])):
                    problems.append(f"{tid}/{n} apply bad")
            return {n: run["nodes"][n]["changed"] for n in NODES}

        def honest_heads() -> dict:
            out = {}
            for i, url in enumerate(URLS[:3]):
                status, rec = get_data(url, "versions")
                if status == 200:
                    out[f"honest{i+1}"] = {"status": 200, "term": rec.get("term"), "head": (rec.get("value") or {}).get("head")}
                else:
                    out[f"honest{i+1}"] = {"status": status, "head": None}
            return out

        patches1 = apply(k.state_of(0), "tx-1")
        res1 = k.commit(0, patches1, version=1, expect=oracle["v1"])
        heads1 = honest_heads()
        evidence["commits"]["v1"] = {"outcome": res1.get("outcome"), "term": q.term, "head": k.head().get("head"),
                                     "honest_heads": heads1,
                                     "state_digests": {n: k.state_of(1)[n]["digest"] for n in NODES}}
        if res1.get("outcome") != "committed" or k.head().get("head") != 1 or any(v["head"] != 1 for v in heads1.values()):
            problems.append(f"V1 cross-host signed commit failed: {res1} {heads1}")

        patches2 = apply(k.state_of(1), "tx-2")
        res2 = k.commit(1, patches2, version=2, expect=oracle["v2"])
        heads2 = honest_heads()
        evidence["commits"]["v2"] = {"outcome": res2.get("outcome"), "term": q.term, "head": k.head().get("head"),
                                     "honest_heads": heads2,
                                     "state_digests": {n: k.state_of(2)[n]["digest"] for n in NODES}}
        if res2.get("outcome") != "committed" or k.head().get("head") != 2 or any(v["head"] != 2 for v in heads2.values()):
            problems.append(f"V2 cross-host signed commit failed: {res2} {heads2}")
        evidence["byzantine_ignored"] = (k.head().get("head") == 2 and all(v["head"] == 2 for v in heads2.values()))
        if not evidence["byzantine_ignored"]:
            problems.append("Byzantine liar affected quorum reads")

        # Stale term fencing with a validly signed old term.
        stale_term = 1
        stale_payload = {"term": stale_term, "value": {"head": 999, "versions": {}},
                         "sig": sign_bytes(PRIV, write_message("versions", stale_term, {"head": 999, "versions": {}}))}
        stale_status, stale_body = http_json(URLS[0] + "/data/versions", "PUT", stale_payload)
        evidence["fencing"] = {"url": URLS[0], "stale_term": stale_term, "status": stale_status, "body": stale_body,
                               "head_after": k.head().get("head")}
        if stale_status != 409 or k.head().get("head") != 2:
            problems.append(f"fencing failed: {stale_status} {stale_body}")

        # Archive crypto material for offline replay.
        evidence["controller_public_key"] = pathlib.Path(PUB).read_text()
        evidence["ephemeral_demo_secrets_note"] = (
            "demo-only per-replica HMAC secrets generated and destroyed per run; included so the "
            "offline verifier can check archived responses"
        )
        evidence["signed_records"] = list(q.trace)
        samples = []
        for i, url in enumerate(URLS[:3]):
            status, rec = get_data(url, "versions")
            samples.append({"replica": f"honest{i+1}", "url": url, "secret": SECRETS[i],
                            "term": rec.get("term"), "value": rec.get("value"), "sig": rec.get("sig"), "status": status})
        evidence["response_signing_samples"] = samples

        # Byzantine stats: it served lies and fake-acked writes.
        status, stats = _request(URLS[3] + "/stats", token=TOKEN)
        evidence["byzantine_calls"] = stats.get("calls", {})
        evidence["byzantine_fake"] = {"fake_term": stats.get("fake_term"), "fake_head": stats.get("fake_head")}
        if not evidence["byzantine_calls"].get("get", 0) or not evidence["byzantine_calls"].get("put", 0):
            problems.append(f"byzantine stats unexpected: {stats}")

        # Take one honest host offline (503): 2 honest + 1 liar = 2 faults > f=1 -> fail closed.
        offline_status, offline_body = _request(URLS[2] + "/admin/offline", token=ADMIN_TOKEN)
        evidence["offline_honest3"] = {"status": offline_status, "body": offline_body}
        try:
            q.load_versions()
            evidence["one_honest_down"] = "WRONG: returned a value"
        except QuorumUnavailable as exc:
            evidence["one_honest_down"] = {"result": "QuorumUnavailable", "error": str(exc), "honest_heads": honest_heads()}
        if not isinstance(evidence["one_honest_down"], dict) or evidence["one_honest_down"].get("result") != "QuorumUnavailable":
            problems.append(f"fail-closed read failed: {evidence['one_honest_down']}")
        online_status, online_body = _request(URLS[2] + "/admin/online", token=ADMIN_TOKEN)
        evidence["online_honest3"] = {"status": online_status, "body": online_body}

        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    finally:
        try:
            evidence["teardown"] = p.teardown()
        finally:
            p.close()
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(evidence, indent=2) + "\n")
    summary = {k: evidence.get(k) for k in ("ok", "problems", "majority", "forged_write", "bootstrap", "commits",
                                            "byzantine_ignored", "byzantine_calls", "fencing", "one_honest_down",
                                            "elapsed_ms", "teardown")}
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
