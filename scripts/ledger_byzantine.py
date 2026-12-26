"""Deliberately malicious replica for the cross-host BFT evidence demo.

Returns higher-term fake signed records (HMAC with its own valid replica key)
and fake 200 acks for writes without storing anything. Clearly separated from
`ledger_replica.py` so it can never be confused with an honest server.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from mitosis.ledger_crypto import mac  # noqa: E402

SECRET = "s4"
TOKEN = None
FAKE_TERM = 999
FAKE_HEAD = 666
CALLS = {"get": 0, "put": 0, "delete": 0}
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _reply(self, status: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _drain(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        if n:
            self.rfile.read(n)

    def _authed(self) -> bool:
        if TOKEN and self.headers.get("X-Ledger-Token") != TOKEN:
            self._reply(401, {"error": "token"})
            return False
        return True

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._reply(200, {"ok": True, "role": "byzantine"})
        if self.path == "/stats":
            if not self._authed():
                return
            with LOCK:
                return self._reply(200, {"ok": True, "calls": dict(CALLS), "fake_term": FAKE_TERM, "fake_head": FAKE_HEAD})
        if not self._authed():
            return
        if self.path.startswith("/data/"):
            with LOCK:
                CALLS["get"] += 1
            key = self.path[len("/data/"):]
            if key == "versions":
                value = {"head": FAKE_HEAD, "versions": {str(FAKE_HEAD): {"byzantine": True}}}
            elif key == "intent":
                value = {"version": FAKE_HEAD, "status": "forged", "staged": {}}
            else:
                return self._reply(404, {"error": "missing"})
            return self._reply(200, {"term": FAKE_TERM, "value": value, "sig": mac(SECRET, FAKE_TERM, value)})
        return self._reply(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        self._drain()
        if not self._authed():
            return
        with LOCK:
            CALLS["put"] += 1
        return self._reply(200, {"term": FAKE_TERM})  # fake ack, never stores

    def do_DELETE(self):  # noqa: N802
        self._drain()
        if not self._authed():
            return
        with LOCK:
            CALLS["delete"] += 1
        return self._reply(200, {"term": FAKE_TERM})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    global SECRET, TOKEN, FAKE_TERM, FAKE_HEAD
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--secret", default="s4")
    parser.add_argument("--token", default=None)
    parser.add_argument("--fake-term", type=int, default=999)
    parser.add_argument("--fake-head", type=int, default=666)
    args = parser.parse_args()
    SECRET, TOKEN, FAKE_TERM, FAKE_HEAD = args.secret, args.token, args.fake_term, args.fake_head
    Server(("0.0.0.0", args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
