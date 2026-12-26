"""Trigger one live forkmap through the dashboard API and print the result summary."""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:4747"
workers = int(sys.argv[1]) if len(sys.argv) > 1 else 4
items = int(sys.argv[2]) if len(sys.argv) > 2 else 24
chaos = len(sys.argv) > 3 and sys.argv[3] in ("chaos", "1", "true")


def post(path, obj):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=30).read().decode())


def get(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=30).read().decode())


print("POST", post("/api/run", {"workers": workers, "items": items, "chaos": chaos}), flush=True)
t0 = time.perf_counter()
while True:
    s = get("/api/state")
    if not s["busy"]:
        break
    time.sleep(0.4)
print("finished after %.2fs" % (time.perf_counter() - t0), "error:", s["error"])
runs = s["runs"]
if runs:
    r = runs[0]
    summary = {
        "run_id": r["run_id"],
        "workers": r["workers"],
        "items": r["items"],
        "wall_ms": r["wall_ms"],
        "point": r["point"],
        "verification": r["verification"],
        "proof": r["proof"],
        "timings": r["timings"],
        "server_elapsed_ms": r.get("server_elapsed_ms"),
        "fault_injection": r["proof"].get("fault_injection"),
        "attempts": [(w["worker"], w.get("attempts"), w.get("recovered")) for w in r["per_worker"]],
    }
    print(json.dumps(summary, indent=2))
