"""SYNGAMY agent: dirty-cell diff and patch inside a forked VM.

Runs in the same process that owns the arena. Because a clone resumes the same
process, applying a patch writes the inherited arena bytes; capturing a Point
of this VM then snapshots the merged state.

Endpoints
---------
GET  /health -> identity + arena digest + cell geometry
POST /apply  {"txn": str, "cells": [int, ...]}
             writes make_cell(cell, txn) to each cell, scans ALL cells, and
             returns the dirty-cell diff (cell, offset, hash, base64 bytes)
POST /patch  {"patches": [{"offset": int, "hash": str, "data": b64}, ...]}
             verifies each cell hash, writes it into the arena, updates the
             base hashes, and returns the new arena digest

Zero dependencies beyond the job module (stdlib only).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import socket
import struct
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = None
JOB = None
BASE_HASHES: list[str] = []


def load_job(path: str):
    spec = importlib.util.spec_from_file_location("syngamy_job", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load job at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest_arena() -> str:
    return hashlib.sha256(STATE["arena"]).hexdigest()


def scan() -> list[str]:
    arena = STATE["arena"]
    cell_bytes = JOB.CELL_BYTES
    view = memoryview(arena)
    out = []
    for i in range(JOB.CELLS):
        out.append(JOB.cell_hash(view[i * cell_bytes : (i + 1) * cell_bytes]))
    return out


def identity() -> dict:
    return {
        "ok": True,
        "service": "syngamy-agent",
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "uptime_seconds": round(time.monotonic() - BOOT_MONO, 3),
        "now": round(time.time(), 3),
        **JOB.info(STATE),
    }


BOOT_MONO = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status: int, obj) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 32 * 1024 * 1024:
            raise ValueError("bad request size")
        return json.loads(self.rfile.read(length))

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._json(200, identity())
        if self.path == "/":
            return self._json(200, {"service": "syngamy-agent", "endpoints": ["/health", "/apply", "/patch", "/read"]})
        return self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path not in ("/apply", "/patch", "/read"):
            return self._json(404, {"error": "not found"})
        try:
            body = self._body()
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})

        if self.path == "/read":
            try:
                cells = [int(c) for c in body["cells"]]
                if not cells or len(set(cells)) != len(cells):
                    raise ValueError("cells must be a non-empty unique list")
                for c in cells:
                    if not (0 <= c < JOB.CELLS):
                        raise ValueError("cell out of range")
            except Exception as exc:  # noqa: BLE001
                return self._json(400, {"error": f"bad request: {exc}"})
            arena = STATE["arena"]
            cell_bytes = JOB.CELL_BYTES
            out = []
            for c in cells:
                off = c * cell_bytes
                data = bytes(arena[off : off + cell_bytes])
                out.append({"cell": c, "offset": off, "hash": JOB.cell_hash(data), "data": base64.b64encode(data).decode()})
            return self._json(200, {"cells": out, "digest": digest_arena(), "marker": JOB.info(STATE)["memory_marker"], "boot_nonce": STATE["nonce"]})

        if self.path == "/apply":
            started = time.perf_counter()
            try:
                txn = str(body["txn"])
                cells = [int(c) for c in body.get("cells", [])]
                reads = [int(c) for c in body.get("reads", [])]
                adds = [{"cell": int(a["cell"]), "delta": int(a["delta"])} for a in body.get("adds", [])]
                if not cells and not reads and not adds:
                    raise ValueError("need at least one read, write or add cell")
                if len(set(cells)) != len(cells) or len(set(reads)) != len(reads):
                    raise ValueError("cells and reads must be unique lists")
                add_cells = [a["cell"] for a in adds]
                if len(set(add_cells)) != len(add_cells) or set(add_cells) & set(cells):
                    raise ValueError("adds must be unique and disjoint from cells")
                for c in cells + reads + add_cells:
                    if not (0 <= c < JOB.CELLS):
                        raise ValueError("cell out of range")
            except Exception as exc:  # noqa: BLE001
                return self._json(400, {"error": f"bad request: {exc}"})

            arena = STATE["arena"]
            cell_bytes = JOB.CELL_BYTES
            expected_written = set(cells) | set(add_cells)
            # Read set: hash the cells BEFORE this transaction writes anything.
            # Cells mutated by adds are inherently read, so include them too.
            read_cells = list(dict.fromkeys(reads + add_cells))
            read_hashes = []
            for c in read_cells:
                off = c * cell_bytes
                read_hashes.append(
                    {"cell": c, "offset": off, "hash": JOB.cell_hash(bytes(arena[off : off + cell_bytes]))}
                )
            for c in cells:
                value = JOB.make_cell(c, txn)
                arena[c * cell_bytes : (c + 1) * cell_bytes] = value
            adds_result = []
            for a in adds:
                c = a["cell"]
                off = c * cell_bytes
                before = struct.unpack_from("<Q", arena, off)[0]
                after = (before + a["delta"]) & ((1 << 64) - 1)
                struct.pack_into("<Q", arena, off, after)
                adds_result.append({"cell": c, "before": before, "delta": a["delta"], "after": after})
            t_scan = time.perf_counter()
            current = scan()
            scan_ms = (time.perf_counter() - t_scan) * 1000.0
            changed = []
            unexpected = []
            for i, (before, after) in enumerate(zip(BASE_HASHES, current)):
                if before != after:
                    offset = i * cell_bytes
                    data = bytes(arena[offset : offset + cell_bytes])
                    changed.append(
                        {
                            "cell": i,
                            "offset": offset,
                            "hash": after,
                            "data": base64.b64encode(data).decode(),
                        }
                    )
                    if i not in expected_written:
                        unexpected.append(i)
            written = expected_written
            got = {c["cell"] for c in changed}
            return self._json(
                200,
                {
                    "txn": txn,
                    "written": cells,
                    "read_set": read_cells,
                    "reads": read_hashes,
                    "adds_result": adds_result,
                    "changed": changed,
                    "changed_cells": sorted(got),
                    "unexpected_changed": unexpected,
                    "missing_changed": sorted(written - got),
                    "bytes_sent": sum(len(c["data"]) for c in changed),
                    "digest_after": digest_arena(),
                    "scan_ms": round(scan_ms, 2),
                    "ms": round((time.perf_counter() - started) * 1000.0, 2),
                    "marker": JOB.info(STATE)["memory_marker"],
                    "boot_nonce": STATE["nonce"],
                },
            )

        # /patch
        started = time.perf_counter()
        try:
            patches = body["patches"]
            if not isinstance(patches, list) or not patches:
                raise ValueError("patches must be a non-empty list")
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})

        arena = STATE["arena"]
        cell_bytes = JOB.CELL_BYTES
        applied = 0
        rejected = []
        for patch in patches:
            try:
                offset = int(patch["offset"])
                data = base64.b64decode(patch["data"], validate=True)
                wanted = str(patch["hash"])
                if offset < 0 or offset % cell_bytes != 0 or offset + cell_bytes > len(arena):
                    raise ValueError("bad offset")
                if len(data) != cell_bytes:
                    raise ValueError("bad cell length")
                cell_hash = JOB.cell_hash(data)
                if cell_hash != wanted:
                    raise ValueError("hash mismatch")
                cell = offset // cell_bytes
                arena[offset : offset + cell_bytes] = data
                BASE_HASHES[cell] = cell_hash
                applied += 1
            except Exception as exc:  # noqa: BLE001
                rejected.append({"offset": patch.get("offset"), "error": f"{type(exc).__name__}: {exc}"})

        return self._json(
            200,
            {
                "applied": applied,
                "rejected": rejected,
                "digest_after": digest_arena(),
                "ms": round((time.perf_counter() - started) * 1000.0, 2),
                "marker": JOB.info(STATE)["memory_marker"],
                "boot_nonce": STATE["nonce"],
            },
        )


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv: list[str] | None = None) -> int:
    global STATE, JOB, BASE_HASHES
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--job", default=os.environ.get("SYNGAMY_JOB", "/app/arena_job.py"))
    args = parser.parse_args(argv)
    JOB = load_job(args.job)
    STATE = JOB.warm()
    BASE_HASHES = scan()
    print(json.dumps({"event": "syngamy-warm-ready", "cells": JOB.CELLS, **identity()}), flush=True)
    Server(("0.0.0.0", args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
