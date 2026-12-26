"""MITOSIS warm-worker agent.

Runs inside a Virtax machine. Loads a job module, builds its expensive in-memory
state once, then serves the state over HTTP. When the machine is captured as a
Virtax Point and cloned, every clone resumes this exact process and can serve
its own slice of work from the inherited, copy-on-write memory.

Protocol
--------
GET  /health  -> identity + memory marker + warm-state metadata
POST /run     -> {"work": [{"index": int, "item": any}, ...]}
              <- {"results": [{"index": int, "value": any, "ms": float}],
                  "ms": float, "marker": str, "boot_nonce": str, "pid": int}

Stdlib only: this file is uploaded into a bare python:slim OCI machine.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = None
JOB = None
JOB_PATH = os.environ.get("MITOSIS_JOB", "/app/job.py")
WARM_SECONDS = 0.0
BOOT_MONO = time.monotonic()


def load_job(path: str):
    spec = importlib.util.spec_from_file_location("mitosis_job", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load job module at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def identity() -> dict:
    info = JOB.info(STATE) if hasattr(JOB, "info") else {}
    return {
        "ok": True,
        "service": "mitosis-agent",
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "warm_seconds": round(WARM_SECONDS, 3),
        "uptime_seconds": round(time.monotonic() - BOOT_MONO, 3),
        "now": round(time.time(), 3),
        **info,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the serial log quiet
        pass

    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, separators=(",", ":")).encode())

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._json(200, identity())
        elif self.path == "/":
            self._json(200, {"service": "mitosis-agent", "endpoints": ["/health", "/run"]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path != "/run":
            return self._json(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8 * 1024 * 1024:
                raise ValueError("bad request size")
            body = json.loads(self.rfile.read(length))
            work = body["work"]
            if not isinstance(work, list):
                raise TypeError("work must be a list")
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})

        started = time.perf_counter()
        results = []
        for entry in work:
            t0 = time.perf_counter()
            value = JOB.solve(STATE, entry["item"])
            results.append(
                {
                    "index": entry["index"],
                    "value": value,
                    "ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }
            )
        ident = identity()
        self._json(
            200,
            {
                "results": results,
                "ms": round((time.perf_counter() - started) * 1000.0, 3),
                "marker": ident.get("memory_marker"),
                "boot_nonce": ident.get("boot_nonce"),
                "data_sha256": ident.get("data_sha256"),
                "pid": ident["pid"],
                "hostname": ident["hostname"],
            },
        )


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv: list[str] | None = None) -> int:
    global STATE, JOB, WARM_SECONDS, JOB_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("MITOSIS_PORT", "8000")))
    parser.add_argument("--job", default=JOB_PATH)
    args = parser.parse_args(argv)
    JOB_PATH = args.job

    JOB = load_job(JOB_PATH)
    t0 = time.perf_counter()
    STATE = JOB.warm()
    WARM_SECONDS = time.perf_counter() - t0
    print(
        json.dumps({"event": "warm-ready", "seconds": round(WARM_SECONDS, 3), **identity()}),
        flush=True,
    )
    server = Server(("0.0.0.0", args.port), Handler)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
