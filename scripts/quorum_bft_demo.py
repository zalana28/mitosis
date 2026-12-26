"""Live evidence: 4-replica Byzantine-tolerant signed ledger (3f+1, f=1).

Topology: 3 honest replica processes + 1 Byzantine replica (HTTP server that
signs its own lies with its valid replica key and returns fake acks without
storing). Proves:
  * controller-signed writes are required (raw/forged PUT rejected 403)
  * a Byzantine replica with a HIGHER term and valid own HMAC cannot change a
    read: client returns the 3-of-4 honest signed bucket
  * writes committed through the quorum survive the liar
  * when one honest replica is lost, reads fail closed (QuorumUnavailable),
    never return the liar's value.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.ledger_crypto import mac, make_keypair  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger, QuorumUnavailable  # noqa: E402

REPLICA = ROOT / "scripts" / "ledger_replica.py"
TOKEN = "bft-demo-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_health(url: str) -> None:
    for _ in range(120):
        try:
            req = urllib.request.Request(url + "/health")
            with urllib.request.urlopen(req, timeout=1) as r:
                if json.loads(r.read().decode()).get("ok"):
                    return
        except Exception:  # noqa: BLE001
            time.sleep(0.05)
    raise RuntimeError(f"replica {url} did not come up")


def raw_put(url: str, key: str, payload: dict) -> int:
    req = urllib.request.Request(
        f"{url}/data/{key}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Ledger-Token": TOKEN}, method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


class ByzantineHandler(BaseHTTPRequestHandler):
    secret = "s4"
    fake_value = {"head": 666, "versions": {"666": {"byzantine": True}}}
    fake_term = 999
    calls = {"get": 0, "put": 0}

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

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._reply(200, {"ok": True})
        if self.headers.get("X-Ledger-Token") != TOKEN:
            return self._reply(401, {"error": "token"})
        if self.path.startswith("/data/"):
            self.calls["get"] += 1
            value = self.fake_value if self.path.endswith("/versions") else {"prepared": "forged"}
            term = self.fake_term
            return self._reply(200, {"term": term, "value": value, "sig": mac(self.secret, term, value)})
        return self._reply(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        self._drain()
        if self.headers.get("X-Ledger-Token") != TOKEN:
            return self._reply(401, {"error": "token"})
        self.calls["put"] += 1
        return self._reply(200, {"term": self.fake_term})  # fake ack, never stores

    def do_DELETE(self):  # noqa: N802
        self._drain()
        if self.headers.get("X-Ledger-Token") != TOKEN:
            return self._reply(401, {"error": "token"})
        return self._reply(200, {"term": self.fake_term})


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    priv, pub = make_keypair(base / "keys")
    procs: list[subprocess.Popen] = []
    urls: list[str] = []
    secrets: dict[str, str] = {}
    for i in range(3):
        port = free_port()
        d = base / f"honest{i+1}"
        d.mkdir()
        secret = f"s{i+1}"
        proc = subprocess.Popen(
            [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(d),
             "--secret", secret, "--pubkey", pub, "--token", TOKEN],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        procs.append(proc)
        url = f"http://127.0.0.1:{port}"
        urls.append(url)
        secrets[url] = secret
        wait_health(url)
    byz_port = free_port()
    byz = ThreadingHTTPServer(("127.0.0.1", byz_port), ByzantineHandler)
    threading.Thread(target=byz.serve_forever, daemon=True).start()
    byz_url = f"http://127.0.0.1:{byz_port}"
    urls.append(byz_url)
    secrets[byz_url] = "s4"

    q = QuorumLedger(urls, secrets=secrets, signing_key=priv, token=TOKEN)
    out: dict = {
        "kind": "quorum_bft",
        "topology": {
            "replicas": 4, "honest": 3, "byzantine": 1,
            "quorum": "3f+1 with f=1, signed 3-of-4 agreement",
            "majority": q.majority,
            "record_signing": "RSA-SHA256 controller signature (openssl), replicas verify with public key",
            "response_signing": "per-replica HMAC-SHA256 over (term, value)",
            "auth": "X-Ledger-Token on /data",
        },
        "byzantine": {
            "behavior": "returns higher-term (999) fake versions signed with its own valid secret s4 + fake 200 acks",
            "fake_term": ByzantineHandler.fake_term, "fake_value": ByzantineHandler.fake_value,
        },
        "checks": {},
    }
    c = out["checks"]
    try:
        # 1. controller-signed write required
        c["forged_write_no_signature_status"] = raw_put(urls[0], "versions", {"term": 5000, "value": {"head": 9999, "versions": {}}})
        c["forged_write_garbage_signature_status"] = raw_put(urls[0], "versions", {"term": 5000, "value": {"head": 9999, "versions": {}}, "sig": "00" * 16})
        # 2. real commit through quorum with Byzantine present
        q.save_versions({"head": 0, "versions": {"0": {"state": "genesis"}}})
        c["head_after_write_0"] = q.load_versions()["head"]
        q.save_intent({"version": 1, "status": "prepared", "staged": {"a": {"ok": True}}})
        c["intent_read_status"] = q.load_intent()["status"]
        # 3. next write succeeds despite liar; reads stay honest
        q.save_versions({"head": 1, "versions": {"0": {"state": "genesis"}, "1": {"state": "committed"}}})
        v1 = q.load_versions()
        c["head_after_write_1"] = v1["head"]
        c["versions_1_state"] = v1["versions"].get("1", {}).get("state")
        c["honest_term_used"] = q.term
        c["byzantine_gets_served"] = ByzantineHandler.calls["get"]
        c["byzantine_puts_fake_acked"] = ByzantineHandler.calls["put"]
        c["byzantine_ignored"] = (v1["head"] == 1 and c["byzantine_puts_fake_acked"] >= 1)
        # 4. intent clear + tombstone read
        q.clear_intent()
        c["intent_after_clear"] = q.load_intent()
        # Archive controller-signed records and per-replica signed responses for
        # cryptographic offline replay. Secrets below are ephemeral demo keys.
        out["controller_public_key"] = Path(pub).read_text()
        out["ephemeral_demo_secrets_note"] = "demo-only per-replica HMAC secrets generated and destroyed per run; included so the offline verifier can check archived responses"
        out["signed_records"] = list(q.trace)
        samples = []
        for i, url in enumerate(urls[:3]):
            req = urllib.request.Request(url + "/data/versions", headers={"X-Ledger-Token": TOKEN})
            with urllib.request.urlopen(req, timeout=3) as r:
                rec = json.loads(r.read().decode())
            samples.append({"replica": f"honest{i+1}", "secret": f"s{i+1}", "term": rec["term"], "value": rec["value"], "sig": rec["sig"]})
        out["response_signing_samples"] = samples
        # 5. lose one honest replica: 2 honest + 1 liar => fail closed, never fake value
        procs[0].kill(); procs[0].wait(timeout=5)
        try:
            q.load_versions()
            c["one_honest_down"] = "WRONG: returned a value"
        except QuorumUnavailable as exc:
            c["one_honest_down"] = "QuorumUnavailable"
            c["one_honest_down_error"] = str(exc)
        c["pass"] = (
            c["forged_write_no_signature_status"] == 403
            and c["forged_write_garbage_signature_status"] == 403
            and c["head_after_write_0"] == 0
            and c["intent_read_status"] == "prepared"
            and c["head_after_write_1"] == 1
            and c["versions_1_state"] == "committed"
            and c["byzantine_ignored"] is True
            and c["intent_after_clear"] is None
            and c["one_honest_down"] == "QuorumUnavailable"
        )
    finally:
        byz.shutdown()
        byz.server_close()
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        tmp.cleanup()
    dest = ROOT / "evidence" / "quorum_bft_demo.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))
    return 0 if out["checks"]["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
