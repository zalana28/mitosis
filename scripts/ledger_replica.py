"""Tiny HTTP replica for the KARYOGAMY quorum ledger (stdlib only).

Stores each key as an atomically renamed JSON file {term, value}; PUT/DELETE
require term > stored term (monotonic fencing), GET returns {term, value}.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import ssl
import threading
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from mitosis.ledger_crypto import mac, verify_bytes, write_message

DATA = pathlib.Path()
LOCK = threading.Lock()
OFFLINE = False
TOKEN = None
ADMIN_TOKEN = None
SECRET = None
PUBKEY = None


def load(key: str):
    path = DATA / f"{key}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def save(key: str, record: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"{key}.json"
    tmp = DATA / f".{key}.json.tmp.{os.getpid()}"
    payload = json.dumps(record).encode()
    with open(tmp, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(DATA, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")

    def _authorized(self, admin: bool = False) -> bool:
        required = ADMIN_TOKEN if (admin and ADMIN_TOKEN) else (TOKEN or ADMIN_TOKEN)
        if required and self.headers.get("X-Ledger-Token") != required:
            self._json(401, {"error": "missing or bad X-Ledger-Token"})
            return False
        return True

    def _offline_check(self) -> bool:
        global OFFLINE
        if self.path in ("/admin/offline", "/admin/online"):
            if not self._authorized(admin=True):
                return True
            OFFLINE = self.path == "/admin/offline"
            self._json(200, {"offline": OFFLINE})
            return True
        if OFFLINE:
            self._json(503, {"error": "offline"})
            return True
        return False

    def do_GET(self):  # noqa: N802
        if self._offline_check():
            return
        if self.path == "/health":
            keys = sorted(p.stem for p in DATA.glob("*.json") if not p.name.startswith(".")) if DATA.exists() else []
            return self._json(200, {"ok": True, "keys": keys, "now": time.time()})
        if self.path.startswith("/data/"):
            if not self._authorized():
                return
            key = self.path[len("/data/") :]
            with LOCK:
                record = load(key)
            if record is None:
                return self._json(404, {"error": "missing"})
            out = dict(record)
            if SECRET:
                out["sig"] = mac(SECRET, int(out.get("term", 0)), out.get("value"))
            return self._json(200, out)
        return self._json(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        if self._offline_check():
            return
        if not self.path.startswith("/data/"):
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            return
        key = self.path[len("/data/") :]
        try:
            body = self._body()
            term = int(body["term"])
            value = body["value"]
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})
        if PUBKEY and not verify_bytes(PUBKEY, write_message(key, term, value), str(body.get("sig", ""))):
            return self._json(403, {"error": "bad controller signature"})
        with LOCK:
            current = load(key)
            if current is not None and term <= int(current.get("term", 0)):
                return self._json(409, {"error": "stale-term", "term": int(current.get("term", 0))})
            # Keep the verified controller signature with the record, so an offline
            # auditor can re-verify writes made by *any* controller process.
            save(key, {"term": term, "value": value, "write_sig": body.get("sig")})
        return self._json(200, {"term": term})

    def do_DELETE(self):  # noqa: N802
        if self._offline_check():
            return
        if not self.path.startswith("/data/"):
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            return
        key = self.path[len("/data/") :]
        try:
            body = self._body()
            term = int(body["term"])
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})
        if PUBKEY and not verify_bytes(PUBKEY, write_message(key, term, None), str(body.get("sig", ""))):
            return self._json(403, {"error": "bad controller signature"})
        with LOCK:
            current = load(key)
            if current is not None and term <= int(current.get("term", 0)):
                return self._json(409, {"error": "stale-term", "term": int(current.get("term", 0))})
            # A tombstone with a higher term keeps fencing monotonic; value is None.
            save(key, {"term": term, "value": None, "write_sig": body.get("sig")})
        return self._json(200, {"term": term})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    global DATA, TOKEN, ADMIN_TOKEN
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--dir", required=True)
    parser.add_argument("--token", default=None, help="require X-Ledger-Token on /data and /admin")
    parser.add_argument("--admin-token", default=None, help="separate X-Ledger-Token for /admin/*")
    parser.add_argument("--tls-cert", default=None)
    parser.add_argument("--tls-key", default=None)
    parser.add_argument("--secret", default=None, help="HMAC secret used to sign GET responses")
    parser.add_argument("--pubkey", default=None, help="controller RSA public key to verify writes")
    args = parser.parse_args()
    global SECRET, PUBKEY
    TOKEN = args.token
    ADMIN_TOKEN = args.admin_token
    SECRET = args.secret
    PUBKEY = args.pubkey
    DATA = pathlib.Path(args.dir)
    DATA.mkdir(parents=True, exist_ok=True)
    server = Server(("0.0.0.0", args.port), Handler)
    if args.tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(args.tls_cert, args.tls_key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
