"""Scale probe: one warm machine, two forkmap runs (8 and 16 workers), teardown."""
import json
import pathlib
import sys
import time

SRC = pathlib.Path("/home/ubuntu/mitosis-src")
sys.path.insert(0, str(SRC / "src"))
sys.path.insert(0, str(SRC / "demo"))
from mitosis import Mitosis  # noqa: E402
import job  # noqa: E402

started = time.perf_counter()
m = Mitosis(name="mitosis-scale")
warm = m.provision_warm(SRC / "demo" / "job.py")
print("WARM", json.dumps({k: v for k, v in warm.items() if k != "labels"}, default=str), flush=True)
oracle = {"data": job.dataset_bytes()}


def verify(item):
    return job.solve(oracle, item)


for workers, count in [(8, 16), (16, 32)]:
    t = time.perf_counter()
    run = m.forkmap(list(range(count)), workers=workers, verify=verify)
    print(
        "RUN",
        json.dumps(
            {
                "workers": workers,
                "items": count,
                "wall_ms": run["wall_ms"],
                "point_capture_ms": run["point"]["capture_ms"],
                "verification": run["verification"],
                "proof": run["proof"],
                "timings": run["timings"],
                "worker_ready_ms": [round(r.get("ready_ms", -1)) for r in run["per_worker"]],
                "worker_run_ms": [round(r.get("run_ms", -1)) for r in run["per_worker"]],
                "errors": [r.get("error") for r in run["per_worker"] if r.get("error")],
            },
            default=str,
        ),
        flush=True,
    )
    print("elapsed %.1fs" % (time.perf_counter() - t), flush=True)

print("inventory", m.inventory(), flush=True)
print("teardown", json.dumps(m.teardown(), default=str), flush=True)
m.close()
print("total %.1fs" % (time.perf_counter() - started), flush=True)
