"""Local tests for the 3-replica quorum ledger (no Virtax cluster needed)."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.ledger_crypto import mac, make_keypair  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger, QuorumUnavailable  # noqa: E402

REPLICA = ROOT / "scripts" / "ledger_replica.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_health(url: str) -> None:
    for _ in range(100):
        try:
            with urllib.request.urlopen(url + "/health", timeout=1) as r:
                if json.loads(r.read().decode()).get("ok"):
                    return
        except Exception:  # noqa: BLE001
            time.sleep(0.05)
    raise RuntimeError(f"replica {url} did not come up")


def put(url: str, path: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        code, body = exc.code, json.loads(exc.read().decode() or "{}")
        exc.close()                                        # the error object owns the response's file pointer
        return code, body


class QuorumTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.procs = []
        self.urls = []
        for i in range(3):
            port = free_port()
            d = Path(self.tmp.name) / f"r{i+1}"
            d.mkdir()
            proc = subprocess.Popen(
                [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(d)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self.procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            self.urls.append(url)
            wait_health(url)

    def tearDown(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        self.tmp.cleanup()

    def test_majority_write_and_kill(self) -> None:
        q = QuorumLedger(self.urls)
        self.assertEqual(q.load_versions(), {"head": None, "versions": {}})
        q.save_versions({"head": 0, "versions": {"0": {"x": 1}}})
        self.assertEqual(q.load_versions()["head"], 0)

        # Kill one replica: 2/3 majority still commits and reads.
        self.procs[2].kill(); self.procs[2].wait(timeout=5)
        q.save_versions({"head": 1, "versions": {"0": {}, "1": {}}})
        self.assertEqual(q.load_versions()["head"], 1)

        # Kill a second: only 1/3 alive -> writes and reads must fail.
        self.procs[1].kill(); self.procs[1].wait(timeout=5)
        with self.assertRaises(QuorumUnavailable):
            q.save_versions({"head": 2, "versions": {}})
        with self.assertRaises(QuorumUnavailable):
            q.load_versions()

    def test_stale_writer_is_fenced_and_minority_write_is_ignored(self) -> None:
        q = QuorumLedger(self.urls)
        q.save_versions({"head": 0, "versions": {}})
        # Learn the stored term from one replica.
        with urllib.request.urlopen(self.urls[0] + "/data/versions", timeout=2) as r:
            stored = json.loads(r.read().decode())
        term = stored["term"] + 1
        # First writer wins the term on one replica only ...
        status, _ = put(self.urls[0], "/data/versions", {"term": term, "value": {"head": 99, "versions": {}}})
        self.assertEqual(status, 200)
        # ... a second writer using the same term is rejected (fencing) ...
        status, body = put(self.urls[0], "/data/versions", {"term": term, "value": {"head": 100, "versions": {}}})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "stale-term")
        # ... and the minority value (one replica, higher term) is not quorum: reads return head 0.
        self.assertEqual(q.load_versions()["head"], 0)
        self.assertEqual(q.load_intent(), None)

    def test_intent_roundtrip_and_clear(self) -> None:
        q = QuorumLedger(self.urls)
        q.save_intent({"version": 3, "status": "prepared", "staged": {"a": {"point_id": "pnt_a"}}})
        self.assertEqual(q.load_intent()["status"], "prepared")
        q.clear_intent()
        self.assertIsNone(q.load_intent())
        # Term stays monotonic after the tombstone: a stale write is still rejected.
        with urllib.request.urlopen(self.urls[0] + "/data/intent", timeout=2) as r:
            tomb = json.loads(r.read().decode())
        self.assertIsNone(tomb["value"])
        status, body = put(self.urls[0], "/data/intent", {"term": tomb["term"], "value": {"stale": True}})
        self.assertEqual(status, 409)



    def test_replica_token_auth_and_admin_token(self) -> None:
        port = free_port()
        d = Path(self.tmp.name) / "auth"
        d.mkdir()
        proc = subprocess.Popen(
            [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(d),
             "--token", "data-secret", "--admin-token", "admin-secret"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.procs.append(proc)
        url = f"http://127.0.0.1:{port}"
        wait_health(url)
        # /health is public
        with urllib.request.urlopen(url + "/health", timeout=2) as r:
            self.assertEqual(r.status, 200)
        # /data without token -> 401
        req = urllib.request.Request(url + "/data/versions", method="PUT", data=b'{"term":1,"value":{}}',
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=2)
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()
        # with token -> 200 and readable with token
        req.add_header("X-Ledger-Token", "data-secret")
        with urllib.request.urlopen(req, timeout=2) as r:
            self.assertEqual(r.status, 200)
        req = urllib.request.Request(url + "/data/versions", headers={"X-Ledger-Token": "data-secret"})
        with urllib.request.urlopen(req, timeout=2) as r:
            self.assertEqual(r.status, 200)
        # admin offline requires admin token (data token is not enough)
        req = urllib.request.Request(url + "/admin/offline", headers={"X-Ledger-Token": "data-secret"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=2)
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()
        req = urllib.request.Request(url + "/admin/offline", headers={"X-Ledger-Token": "admin-secret"})
        with urllib.request.urlopen(req, timeout=2) as r:
            self.assertEqual(r.status, 200)

    def test_quorum_client_with_token_and_tls(self) -> None:
        cert = Path(self.tmp.name) / "cert.pem"
        key = Path(self.tmp.name) / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
             "-out", str(cert), "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"],
            check=True, capture_output=True,
        )
        port = free_port()
        d = Path(self.tmp.name) / "tls"
        d.mkdir()
        proc = subprocess.Popen(
            [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(d),
             "--token", "tls-secret", "--tls-cert", str(cert), "--tls-key", str(key)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.procs.append(proc)
        url = f"https://127.0.0.1:{port}"
        for _ in range(100):
            try:
                ctx = __import__("ssl").create_default_context(cafile=str(cert))
                with urllib.request.urlopen(url + "/health", timeout=1, context=ctx) as r:
                    if json.loads(r.read().decode()).get("ok"):
                        break
            except Exception:
                time.sleep(0.05)
        q = QuorumLedger([url], token="tls-secret", ca_file=str(cert))
        q.save_versions({"head": 7, "versions": {"7": {}}})
        self.assertEqual(q.load_versions()["head"], 7)
        with self.assertRaises(QuorumUnavailable):
            q2 = QuorumLedger([url], token="wrong", ca_file=str(cert))
            q2.load_versions()


class _ByzantineHandler(BaseHTTPRequestHandler):
    """A compromised replica: valid HMAC for its own secret, but lies about the value."""

    secret = "s4"
    fake_value = {"head": 666, "versions": {}}

    def log_message(self, *args):
        pass

    def _reply(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drain(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._reply(200, {"ok": True})
        if self.path.startswith("/data/"):
            term = 999
            return self._reply(200, {"term": term, "value": self.fake_value, "sig": mac(self.secret, term, self.fake_value)})
        return self._reply(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        self._drain()
        return self._reply(200, {"term": 999})  # fake ack, never stores

    def do_DELETE(self):  # noqa: N802
        self._drain()
        return self._reply(200, {"term": 999})


class ByzantineQuorumTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.procs = []
        self.urls = []
        self.secrets = {}
        priv, pub = make_keypair(Path(self.tmp.name) / "keys")
        self.priv, self.pub = priv, pub
        for i in range(3):
            port = free_port()
            d = Path(self.tmp.name) / f"honest{i+1}"
            d.mkdir()
            secret = f"s{i+1}"
            proc = subprocess.Popen(
                [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(d),
                 "--secret", secret, "--pubkey", pub],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self.procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            self.urls.append(url)
            self.secrets[url] = secret
            wait_health(url)
        # 4th replica is Byzantine.
        self.byz_port = free_port()
        self.byz = ThreadingHTTPServer(("127.0.0.1", self.byz_port), _ByzantineHandler)
        self.byz_thread = threading.Thread(target=self.byz.serve_forever, daemon=True)
        self.byz_thread.start()
        self.byz_url = f"http://127.0.0.1:{self.byz_port}"
        self.urls.append(self.byz_url)
        self.secrets[self.byz_url] = "s4"

    def tearDown(self) -> None:
        self.byz.shutdown()
        self.byz.server_close()
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        self.tmp.cleanup()

    def test_four_replica_quorum_tolerates_byzantine_liar_and_forged_writes(self) -> None:
        q = QuorumLedger(self.urls, secrets=self.secrets, signing_key=self.priv)
        self.assertEqual(q.majority, 3)
        # Forged raw write without controller signature is rejected by honest replicas.
        status, _ = put(self.urls[0], "/data/versions", {"term": 50, "value": {"head": 50}})
        self.assertEqual(status, 403)
        # Normal commit succeeds with 3 honest replicas (+ fake acks).
        q.save_versions({"head": 0, "versions": {}})
        # The Byzantine replica answers with a HIGHER term and a valid signature for
        # its own key, but only 1 of 4 agrees with that bucket: client returns honest 0.
        self.assertEqual(q.load_versions()["head"], 0)
        # Next commit still works and reads honest majority despite the liar.
        q.save_versions({"head": 1, "versions": {"0": {}, "1": {}}})
        self.assertEqual(q.load_versions()["head"], 1)
        # Losing one honest replica leaves 2 honest + 1 Byzantine liar: no signed
        # 3-of-4 bucket exists -> fail closed (QuorumUnavailable), never a wrong value.
        self.procs[0].kill(); self.procs[0].wait(timeout=5)
        with self.assertRaises(QuorumUnavailable):
            q.load_versions()


if __name__ == "__main__":
    unittest.main()
