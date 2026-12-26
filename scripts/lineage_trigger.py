"""Fork a chain of descendant universes through the dashboard API and print each node."""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:4747"


def get(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=30).read().decode())


def post(path, obj):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as reply:
            return json.loads(reply.read().decode())
    except urllib.error.HTTPError as err:
        return {"http_error": err.code, "body": err.read().decode()[:500]}


import urllib.error  # noqa: E402

state = get("/api/state")
if not state["runs"]:
    raise SystemExit("run a forkmap first")
run = state["runs"][0]
point = None
if len(sys.argv) > 1 and sys.argv[1].startswith("pnt_"):
    point = sys.argv[1]
else:
    point = run["proof"]["descendants"][int(sys.argv[1]) if len(sys.argv) > 1 else 0]
steps = 2
for generation in range(1, steps + 1):
    origin = f"run {run['run_id']} · gen {generation}"
    result = post("/api/lineage", {"point_id": point, "origin": origin})
    node = result.get("node")
    if not node:
        print("FAILED", json.dumps(result)[:500])
        raise SystemExit(1)
    print(
        json.dumps(
            {
                "id": node["id"],
                "generation": node["generation"],
                "parent_point": node["parent_point"],
                "child_point": node.get("child_point"),
                "marker": node.get("marker"),
                "marker_ok": node.get("marker_ok"),
                "boot_nonce": node.get("boot_nonce"),
                "boot_nonce_ok": node.get("boot_nonce_ok"),
                "warm_key_absent": node.get("warm_key_absent"),
                "item": node.get("item"),
                "value": node.get("value"),
                "verified": node.get("verified"),
                "ready_ms": node.get("ready_ms"),
                "run_ms": node.get("run_ms"),
                "error": node.get("error"),
            }
        ),
        flush=True,
    )
    point = node["child_point"]
print("LINEAGE-OK", steps, "generations")
