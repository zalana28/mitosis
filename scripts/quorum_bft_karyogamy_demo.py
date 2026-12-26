"""Live KARYOGAMY over a 4-replica Byzantine-tolerant signed quorum.

3 honest replica processes + 1 Byzantine replica (valid own HMAC, higher-term
fake versions/intent + fake acks). Karyogamy 2PC commits V1 and V2 through the
signed 3-of-4 quorum; forged unsigned writes are rejected 403; every honest
replica's head and staged state are verified; losing one honest replica makes
reads fail closed (never return the liar's value).
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("SYNGAMY_CELLS", "1024")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "4096")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.karyogamy import Karyogamy  # noqa: E402
from mitosis.ledger_crypto import mac, make_keypair  # noqa: E402
from mitosis.plasmogamy import Plasmogamy  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger, QuorumUnavailable  # noqa: E402

NODES = ("a", "b")
REPL_DIR = ROOT / "evidence" / "quorum_bft_replicas"
REPLICA_SCRIPT = ROOT / "scripts" / "ledger_replica.py"
TOKEN = "bft-evidence-token"
TXNS = {"tx-1": {"a": [1], "b": [2]}, "tx-2": {"a": [3], "b": [4]}}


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


def get_json(url: str, token: str | None = None):
    headers = {"X-Ledger-Token": token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode())


def http_json(url: str, method: str, payload: dict, token: str | None = TOKEN) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Ledger-Token"] = token
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


class ByzantineHandler(BaseHTTPRequestHandler):
    secret = "s4"
    fake_term = 999
    fake_versions = {"head": 666, "versions": {"666": {"byzantine": True}}}
    fake_intent = {"version": 666, "status": "forged", "staged": {}}
    calls = {"get": 0, "put": 0, "delete": 0}

    def log_message(self, *args):
        pass

    def _reply(self, status: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drain(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        if n:
            self.rfile.read(n)

    def _authed(self) -> bool:
        if self.headers.get("X-Ledger-Token") != TOKEN:
            self._reply(401, {"error": "token"})
            return False
        return True

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._reply(200, {"ok": True})
        if not self._authed():
            return
        if self.path.startswith("/data/"):
            self.calls["get"] += 1
            value = self.fake_versions if self.path.endswith("/versions") else self.fake_intent
            term = self.fake_term
            return self._reply(200, {"term": term, "value": value, "sig": mac(self.secret, term, value)})
        return self._reply(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        self._drain()
        if not self._authed():
            return
        self.calls["put"] += 1
        return self._reply(200, {"term": self.fake_term})  # fake ack, never stores

    def do_DELETE(self):  # noqa: N802
        self._drain()
        if not self._authed():
            return
        self.calls["delete"] += 1
        return self._reply(200, {"term": self.fake_term})


def main() -> int:
    started = time.perf_counter()
    oracle = {f"v{v}": {n: digest(build_arena(n, order)) for n in NODES}
              for v, order in {0: [], 1: ["tx-1"], 2: ["tx-1", "tx-2"]}.items()}
    problems: list[str] = []
    evidence: dict = {
        "kind": "quorum_bft_karyogamy",
        "started_unix": time.time(),
        "topology": {
            "replicas": 4, "honest": 3, "byzantine": 1,
            "quorum": "3f+1 (f=1): signed 3-of-4 agreement, strict majority",
            "record_signing": "RSA-SHA256 controller signatures; replicas verify with public key",
            "response_signing": "per-replica HMAC-SHA256 over (term, value)",
            "auth": "X-Ledger-Token",
        },
        "nodes": list(NODES), "txns": TXNS,
        "state": {"cells_per_node": job.CELLS, "cell_bytes": job.CELL_BYTES, "oracle_digests": oracle},
        "byzantine": {
            "fake_term": ByzantineHandler.fake_term,
            "fake_versions": ByzantineHandler.fake_versions,
            "fake_intent": ByzantineHandler.fake_intent,
            "behavior": "signs lies with its own valid replica secret, returns fake 200 acks",
        },
        "replicas": [], "commits": {}, "fencing": {}, "one_honest_down": None,
    }
    if REPL_DIR.exists():
        shutil.rmtree(REPL_DIR)
    procs: list[subprocess.Popen] = []
    urls: list[str] = []
    secrets: dict[str, str] = {}
    tmp_keys = pathlib.Path(os.environ.get("MITOSIS_KEYS_DIR", "/tmp/mitosis-bft-keys"))
    if tmp_keys.exists():
        shutil.rmtree(tmp_keys)
    priv, pub = make_keypair(tmp_keys)
    byz = None
    p = Plasmogamy(name="quorumbft")
    try:
        for i in (1, 2, 3):
            port = free_port()
            d = REPL_DIR / f"honest{i}"
            d.mkdir(parents=True, exist_ok=True)
            secret = f"s{i}"
            proc = subprocess.Popen(
                [sys.executable, str(REPLICA_SCRIPT), "--port", str(port), "--dir", str(d),
                 "--secret", secret, "--pubkey", pub, "--token", TOKEN],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            urls.append(url)
            secrets[url] = secret
            for _ in range(120):
                try:
                    if get_json(url + "/health").get("ok"):
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(0.05)
            else:
                raise RuntimeError(f"replica {i} did not start")
            evidence["replicas"].append({"id": f"honest{i}", "url": url, "has_secret_sign": True})
        byz_port = free_port()
        byz = ThreadingHTTPServer(("127.0.0.1", byz_port), ByzantineHandler)
        threading.Thread(target=byz.serve_forever, daemon=True).start()
        byz_url = f"http://127.0.0.1:{byz_port}"
        urls.append(byz_url)
        secrets[byz_url] = "s4"
        evidence["replicas"].append({"id": "byzantine", "url": byz_url, "behavior": "lying replica, valid own HMAC"})

        q = QuorumLedger(urls, secrets=secrets, signing_key=priv, token=TOKEN)
        evidence["majority"] = q.majority
        # Forged write without controller key must be rejected by honest replicas.
        forged_plain, _ = http_json(urls[0] + "/data/versions", "PUT", {"term": 77777, "value": {"head": 999}})
        forged_bad, _ = http_json(urls[0] + "/data/versions", "PUT", {"term": 77777, "value": {"head": 999}, "sig": "00" * 32})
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
            for i, url in enumerate(urls[:3]):
                try:
                    rec = get_json(url + "/data/versions", token=TOKEN)
                    out[f"honest{i+1}"] = (rec.get("value") or {}).get("head")
                except Exception as exc:  # noqa: BLE001
                    out[f"honest{i+1}"] = f"error: {exc}"
            return out

        patches1 = apply(k.state_of(0), "tx-1")
        res1 = k.commit(0, patches1, version=1, expect=oracle["v1"])
        heads1 = honest_heads()
        evidence["commits"]["v1"] = {"outcome": res1.get("outcome"), "term": q.term, "head": k.head().get("head"),
                                     "honest_heads": heads1,
                                     "state_digests": {n: k.state_of(1)[n]["digest"] for n in NODES}}
        if res1.get("outcome") != "committed" or k.head().get("head") != 1 or any(v != 1 for v in heads1.values()):
            problems.append(f"V1 signed quorum commit failed: {res1} {heads1}")

        patches2 = apply(k.state_of(1), "tx-2")
        res2 = k.commit(1, patches2, version=2, expect=oracle["v2"])
        heads2 = honest_heads()
        evidence["commits"]["v2"] = {"outcome": res2.get("outcome"), "term": q.term, "head": k.head().get("head"),
                                     "honest_heads": heads2,
                                     "state_digests": {n: k.state_of(2)[n]["digest"] for n in NODES}}
        if res2.get("outcome") != "committed" or k.head().get("head") != 2 or any(v != 2 for v in heads2.values()):
            problems.append(f"V2 signed quorum commit failed: {res2} {heads2}")
        evidence["byzantine_calls"] = dict(ByzantineHandler.calls)
        evidence["byzantine_ignored"] = (heads2 == {"honest1": 2, "honest2": 2, "honest3": 2} and k.head().get("head") == 2)
        if not evidence["byzantine_ignored"]:
            problems.append("Byzantine liar affected quorum reads")

        # Stale term fencing still applies on signed replicas (validly signed but old term).
        from mitosis.ledger_crypto import sign_bytes, write_message
        stale_term = 1
        stale_payload = {"term": stale_term, "value": {"head": 999, "versions": {}},
                         "sig": sign_bytes(priv, write_message("versions", stale_term, {"head": 999, "versions": {}}))}
        stale_status, stale_body = http_json(urls[0] + "/data/versions", "PUT", stale_payload)
        evidence["fencing"] = {"stale_term": stale_term, "status": stale_status, "body": stale_body,
                               "head_after": k.head().get("head")}
        if stale_status != 409 or k.head().get("head") != 2:
            problems.append(f"fencing failed: {stale_status} {stale_body}")

        # Archive controller-signed records + per-replica signed responses before the kill.
        evidence["controller_public_key"] = (tmp_keys / "controller.pub").read_text()
        evidence["ephemeral_demo_secrets_note"] = "demo-only per-replica HMAC secrets generated and destroyed per run; included so the offline verifier can check archived responses"
        evidence["signed_records"] = list(q.trace)
        samples = []
        for i, url in enumerate(urls[:3]):
            rec = get_json(url + "/data/versions", token=TOKEN)
            samples.append({"replica": f"honest{i+1}", "secret": f"s{i+1}", "term": rec["term"], "value": rec["value"], "sig": rec["sig"]})
        evidence["response_signing_samples"] = samples
        # One honest replica dies: 2 honest + 1 Byzantine = 2 faulty (> f=1) -> fail closed.
        procs[2].kill(); procs[2].wait(timeout=5)
        try:
            q.load_versions()
            evidence["one_honest_down"] = "WRONG: returned a value"
        except QuorumUnavailable as exc:
            evidence["one_honest_down"] = {"result": "QuorumUnavailable", "error": str(exc), "honest_heads": honest_heads()}
        if not isinstance(evidence["one_honest_down"], dict) or evidence["one_honest_down"].get("result") != "QuorumUnavailable":
            problems.append(f"fail-closed read failed: {evidence['one_honest_down']}")
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    finally:
        if byz is not None:
            byz.shutdown(); byz.server_close()
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                try: proc.wait(timeout=5)
                except Exception: pass
        evidence["teardown"] = p.teardown()
        p.close()
        if tmp_keys.exists():
            shutil.rmtree(tmp_keys)
    out = ROOT / "evidence" / "quorum_bft_karyogamy_demo.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"),
                      "forged_write": evidence.get("forged_write"), "bootstrap": evidence.get("bootstrap"),
                      "commits": evidence.get("commits"), "byzantine_calls": evidence.get("byzantine_calls"),
                      "fencing": evidence.get("fencing"), "one_honest_down": evidence.get("one_honest_down"),
                      "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
