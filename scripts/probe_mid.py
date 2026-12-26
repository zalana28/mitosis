"""Mid-size probe: serial vs 4 workers, 256 MiB machines, 12 items."""
import json
import pathlib
import sys
import time

SRC = pathlib.Path("/home/ubuntu/mitosis-src")
sys.path.insert(0, str(SRC / "src"))
sys.path.insert(0, str(SRC / "demo"))
from mitosis import Mitosis  # noqa: E402
import job  # noqa: E402

MiB = 1 << 20
m = Mitosis(name="mitosis-mid", memory=256 * MiB)
warm = m.provision_warm(SRC / "demo" / "job.py")
print("WARM", json.dumps({k: v for k, v in warm.items() if k != "labels"}, default=str), flush=True)
oracle = {"data": job.dataset_bytes()}
verify = lambda item: job.solve(oracle, item)

for workers, count, label in [(1, 12, "serial"), (4, 12, "four")]:
    t = time.perf_counter()
    run = m.forkmap(list(range(count)), workers=workers, verify=verify)
    summary = {
        "workers": workers,
        "items": count,
        "wall_ms": run["wall_ms"],
        "capture_ms": run["point"]["capture_ms"],
        "verification": run["verification"]["ok"],
        "proof": {k: v for k, v in run["proof"].items() if isinstance(v, bool)},
        "ready_ms": [round(r.get("ready_ms", -1)) for r in run["per_worker"]],
        "run_ms": [round(r.get("run_ms", -1)) for r in run["per_worker"]],
        "timings": {
            k: v
            for k, v in run["timings"].items()
            if k in ("health_ms", "running_ms", "image_point_ms", "create_ms")
        },
        "errors": [r.get("error") for r in run["per_worker"] if r.get("error")],
    }
    print("RUN", label, json.dumps(summary, default=str), flush=True)
    print("elapsed %.1fs" % (time.perf_counter() - t), flush=True)

print("teardown", json.dumps(m.teardown(), default=str), flush=True)
m.close()
