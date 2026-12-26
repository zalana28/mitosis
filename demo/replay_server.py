"""ETERNAL MODE: offline replay dashboard from archived evidence.

No Virtax, no network, no cloud account. Serves the same `web/` dashboard and
`/api/state` + `/api/fusion` from `evidence/` so judges can inspect all twenty FUSION
tabs after the live Boxd lab has expired. Live-run POSTs are disabled with 503.
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
EVIDENCE_DIR = ROOT / "evidence"

FUSION_FILES = {
    "ledger": "ledger_demo.json",
    "sql": "sql_demo.json",
    "sqlite": "sqlite_demo.json",
    "sqlitemerge": "sqlite_merge_demo.json",
    "hot": "hot_sqlite_demo.json",
    "whatif": "whatif_sqlite_demo.json",
    "cluster": "sqlite_cluster_demo.json",
    "evolve": "whatif_evolution_demo.json",
    "clusterfork": "sqlite_cluster_fork_demo.json",
    "realmeiosis": "sqlite_meiosis_demo.json",
    "precog": "precog_demo.json",
    "sentinel": "sentinel_demo.json",
    "genetic": "evolve_genetic_demo.json",
    "meiosis": "meiosis_demo.json",
    "sigkill": "karyogamy_sigkill_demo.json",
    "karyogamy": "karyogamy_demo.json",
    "plasmogamy": "plasmogamy_demo.json",
    "syngamy": "syngamy_demo.json",
    "quorum": "quorum_demo.json",
    "bft": "quorum_bft_karyogamy_demo.json",
    "bftx": "quorum_bft_crosshost_demo.json",
    "bftproto": "quorum_bft_demo.json",
}


def _load(name: str, default: Any):
    path = EVIDENCE_DIR / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return default


def read_fusion() -> dict:
    out: dict[str, Any] = {}
    for key, name in FUSION_FILES.items():
        path = EVIDENCE_DIR / name
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text())
            ok = data.get("ok")
            if ok is None and isinstance(data.get("checks"), dict):
                ok = data["checks"].get("pass")
            out[key] = {"ok": ok, "problems": data.get("problems"), "data": data}
        except Exception as exc:  # noqa: BLE001
            out[key] = {"ok": False, "problems": [f"unreadable: {exc}"], "data": None}
    return out


def replay_state() -> dict:
    snap = _load("state-snapshot.json", {})
    runs = _load("runs.json", snap.get("runs", []))
    lineage = _load("lineage.json", snap.get("lineage", []))
    baseline = _load("cold_baseline.json", snap.get("baseline"))
    return {
        "busy": False,
        "phase": "replay",
        "error": None,
        "warm": snap.get("warm"),
        "runs": runs,
        "lineage": lineage,
        "lineage_pending": [],
        "events": snap.get("events", []),
        "active": None,
        "oracle_ms": snap.get("oracle_ms"),
        "started_unix": snap.get("started_unix", time.time()),
        "limits": snap.get("limits", {"max_workers": 16, "max_items": 64}),
        "baseline": baseline,
        "mode": "replay",
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _bytes(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: Any) -> None:
        self._bytes(status, json.dumps(obj, separators=(",", ":"), default=str).encode(), "application/json")

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/replay":
            return self._json(200, {"ok": True, "mode": "replay", "evidence_dir": str(EVIDENCE_DIR),
                                    "runs": len(replay_state()["runs"]), "fusion_tabs": len(read_fusion())})
        if path == "/api/fusion":
            return self._json(200, {"runs": read_fusion()})
        if path == "/api/state":
            return self._json(200, replay_state())
        if path in ("/", "/index.html"):
            path = "/index.html"
        elif path in ("/app.js", "/style.css"):
            pass
        else:
            return self._json(404, {"error": "not found"})
        file = WEB_DIR / path.lstrip("/")
        if not file.exists():
            return self._json(404, {"error": "not found"})
        ctype = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8"}.get(file.suffix, "application/octet-stream")
        return self._bytes(200, file.read_bytes(), ctype)

    def do_POST(self):  # noqa: N802
        self._json(503, {"error": "replay mode: live runs are disabled; start the live lab controller for POST /api/run"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4748)
    args = parser.parse_args()
    server = Server((args.host, args.port), Handler)
    print(f"MITOSIS replay dashboard (ETERNAL MODE) on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
