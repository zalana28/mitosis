"""MITOSIS live dashboard + API.

Runs on the controller host inside the lab. It
  1. provisions one warm 128 MiB machine,
  2. serves the web dashboard, and
  3. on POST /api/run, runs Mitosis.forkmap live against Virtax.

All runs are persisted to evidence/runs.json and evidence/run-<id>.json.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import job  # noqa: E402
from mitosis import Mitosis  # noqa: E402

WEB_DIR = ROOT / "web"
EVIDENCE_DIR = ROOT / "evidence"
JOB_PATH = ROOT / "demo" / "job.py"

LOCK = threading.Lock()
STATE: dict[str, Any] = {
    "busy": False,
    "phase": "starting",
    "error": None,
    "warm": None,
    "runs": [],
    "lineage": [],
    "lineage_pending": [],
    "events": [],
    "active": None,
    "oracle_ms": None,
    "started_unix": time.time(),
    "limits": {"max_workers": 16, "max_items": 64},
}
MIT: Mitosis | None = None
ORACLE: dict[str, Any] | None = None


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


def read_baseline() -> dict | None:
    path = EVIDENCE_DIR / "cold_baseline.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return None


def verify(item: Any) -> Any:
    assert ORACLE is not None
    return job.solve(ORACLE, item)


def persist(run: dict[str, Any]) -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / f"run-{run['run_id']}.json").write_text(json.dumps(run, indent=2) + "\n")
    with LOCK:
        recent = STATE["runs"][:20]
    (EVIDENCE_DIR / "runs.json").write_text(json.dumps(recent, indent=2) + "\n")


def persist_lineage() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK:
        nodes = list(STATE["lineage"])
    (EVIDENCE_DIR / "lineage.json").write_text(json.dumps(nodes, indent=2) + "\n")


def run_forkmap(workers: int, items_count: int, chaos: bool = False) -> None:
    global STATE
    assert MIT is not None
    started = time.perf_counter()

    def on_event(event: dict[str, Any]) -> None:
        event = {**event, "at_ms": round((time.perf_counter() - started) * 1000.0, 1)}
        with LOCK:
            STATE["events"].append(event)

    try:
        run = MIT.forkmap(
            list(range(items_count)),
            workers=workers,
            verify=verify,
            on_event=on_event,
            inject_loss=0 if chaos else None,
        )
        run["submitted_workers"] = workers
        run["submitted_items"] = items_count
        run["submitted_chaos"] = chaos
        run["server_elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        with LOCK:
            STATE["runs"].insert(0, run)
            STATE["phase"] = "idle"
            STATE["busy"] = False
            STATE["active"] = None
        persist(run)
    except Exception as exc:  # noqa: BLE001
        with LOCK:
            STATE["error"] = f"{type(exc).__name__}: {exc}"
            STATE["phase"] = "idle"
            STATE["busy"] = False
            STATE["active"] = None


def boot() -> None:
    global MIT, ORACLE
    with LOCK:
        STATE["phase"] = "cleaning leftover lab resources"
    print("[mitosis] starting controller", flush=True)
    m = Mitosis(name="mitosis-demo")
    runs_file = EVIDENCE_DIR / "runs.json"
    if runs_file.exists():
        try:
            previous = json.loads(runs_file.read_text())
            if isinstance(previous, list):
                with LOCK:
                    STATE["runs"] = previous[:20]
                print(f"[mitosis] loaded {len(previous)} prior runs from evidence", flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[mitosis] could not load prior runs:", exc, flush=True)
    lineage_file = EVIDENCE_DIR / "lineage.json"
    if lineage_file.exists():
        try:
            previous = json.loads(lineage_file.read_text())
            if isinstance(previous, list):
                with LOCK:
                    STATE["lineage"] = previous
                print(f"[mitosis] loaded {len(previous)} lineage nodes from evidence", flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[mitosis] could not load lineage:", exc, flush=True)
    try:
        removed = m.teardown()
        print("[mitosis] pre-clean:", json.dumps(removed), flush=True)
        with LOCK:
            STATE["phase"] = "provisioning warm machine"
        warm = m.provision_warm(JOB_PATH)
        print(
            "[mitosis] warm ready:",
            json.dumps({k: v for k, v in warm.items() if k != "labels"}, default=str),
            flush=True,
        )
        with LOCK:
            STATE["phase"] = "loading oracle"
        t0 = time.perf_counter()
        ORACLE = {"data": job.dataset_bytes()}
        oracle_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        print(f"[mitosis] oracle data ready in {oracle_ms} ms", flush=True)
        MIT = m
        with LOCK:
            STATE["warm"] = {k: v for k, v in warm.items() if k != "labels"}
            STATE["oracle_ms"] = oracle_ms
            STATE["phase"] = "idle"
    except Exception as exc:  # noqa: BLE001
        print("[mitosis] boot failed:", exc, flush=True)
        with LOCK:
            STATE["error"] = f"{type(exc).__name__}: {exc}"
            STATE["phase"] = "error"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: D401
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
        if path == "/api/fusion":
            return self._json(200, {"runs": read_fusion()})
        if path == "/api/state":
            with LOCK:
                payload = {
                    "busy": STATE["busy"],
                    "phase": STATE["phase"],
                    "error": STATE["error"],
                    "warm": STATE["warm"],
                    "runs": STATE["runs"],
                    "lineage": STATE["lineage"],
                    "lineage_pending": STATE["lineage_pending"],
                    "events": STATE["events"],
                    "active": STATE["active"],
                    "oracle_ms": STATE["oracle_ms"],
                    "started_unix": STATE["started_unix"],
                    "limits": STATE["limits"],
                    "baseline": read_baseline(),
                }
            return self._json(200, payload)
        if path in ("/", "/index.html"):
            path = "/index.html"
        elif path in ("/app.js", "/style.css"):
            pass
        else:
            return self._json(404, {"error": "not found"})
        file = WEB_DIR / path.lstrip("/")
        if not file.exists():
            return self._json(404, {"error": "not found"})
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
        }.get(file.suffix, "application/octet-stream")
        return self._bytes(200, file.read_bytes(), ctype)

    def _lineage(self, body: dict[str, Any]) -> None:
        point_id = body.get("point_id")
        if not isinstance(point_id, str) or not point_id.startswith("pnt_"):
            return self._json(400, {"error": "point_id must be a Point id"})
        with LOCK:
            if STATE["error"] or MIT is None:
                return self._json(409, {"error": STATE["error"] or "not ready"})
            if STATE["busy"]:
                return self._json(409, {"error": "a fork map is already running"})
            if point_id in STATE["lineage_pending"]:
                return self._json(409, {"error": "that Point is already hatching"})
            parent = next((n for n in STATE["lineage"] if n.get("child_point") == point_id), None)
            generation = (parent.get("generation", 1) + 1) if parent else 1
            item = body.get("item")
            if item is None:
                item = 100000 + len(STATE["lineage"]) + generation
            try:
                item = int(item)
            except Exception:  # noqa: BLE001
                return self._json(400, {"error": "item must be an integer"})
            warm_health = (STATE.get("warm") or {}).get("health") or {}
            STATE["lineage_pending"].append(point_id)
        try:
            record = MIT.fork_point(
                point_id,
                item=item,
                verify=verify,
                expect_marker=warm_health.get("memory_marker"),
                expect_boot_nonce=warm_health.get("boot_nonce"),
            )
            if record.get("error"):
                return self._json(502, {"error": record["error"], "record": record})
            node = {
                "id": "lin-" + secrets.token_hex(4),
                "generation": generation,
                "origin": str(body.get("origin") or "")[:120],
                "created_unix": time.time(),
                **record,
            }
            with LOCK:
                STATE["lineage"].append(node)
            persist_lineage()
            return self._json(200, {"node": node})
        except Exception as exc:  # noqa: BLE001
            return self._json(502, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            with LOCK:
                if point_id in STATE["lineage_pending"]:
                    STATE["lineage_pending"].remove(point_id)

    def do_POST(self):  # noqa: N802
        token = os.environ.get("MITOSIS_TOKEN")
        if token and self.headers.get("X-Mitosis-Token") != token:
            return self._json(401, {"error": "missing or bad X-Mitosis-Token"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})
        if self.path == "/api/lineage":
            return self._lineage(body)
        if self.path != "/api/run":
            return self._json(404, {"error": "not found"})
        try:
            workers = int(body.get("workers", 4))
            items_count = int(body.get("items", 12))
            chaos = bool(body.get("chaos", False))
        except Exception as exc:  # noqa: BLE001
            return self._json(400, {"error": f"bad request: {exc}"})
        with LOCK:
            if STATE["error"] or MIT is None:
                return self._json(409, {"error": STATE["error"] or "not ready"})
            if STATE["busy"]:
                return self._json(409, {"error": "a fork map is already running"})
            if not (1 <= workers <= STATE["limits"]["max_workers"]) or not (
                1 <= items_count <= STATE["limits"]["max_items"]
            ):
                return self._json(400, {"error": "workers or items out of range"})
            STATE["busy"] = True
            STATE["phase"] = "forking"
            STATE["error"] = None
            STATE["events"] = []
            STATE["active"] = {"workers": workers, "items": items_count, "chaos": chaos, "started_unix": time.time()}
        threading.Thread(target=run_forkmap, args=(workers, items_count, chaos), daemon=True).start()
        return self._json(202, {"started": True, "workers": workers, "items": items_count, "chaos": chaos})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4747)
    args = parser.parse_args()
    boot()
    server = Server(("0.0.0.0", args.port), Handler)
    print(f"[mitosis] dashboard on http://0.0.0.0:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
