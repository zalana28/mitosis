"""First live probe: warm one machine, capture a Point, fork 2 clones, map 2 items."""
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
m = Mitosis(name="mitosis-probe")
print("== provisioning warm ==", flush=True)
warm = m.provision_warm(SRC / "demo" / "job.py")
print(json.dumps(warm, indent=2, default=str), flush=True)

oracle_data = job.dataset_bytes()
oracle_state = {"data": oracle_data}
items = [0, 1]


def verify(item):
    return job.solve(oracle_state, item)


print("== forkmap 2 ==", flush=True)
run = m.forkmap(items, workers=2, verify=verify)
print(json.dumps(run, indent=2, default=str), flush=True)
print("inventory", m.inventory(), flush=True)
print("teardown", json.dumps(m.teardown(), default=str), flush=True)
m.close()
print("probe total %.1fs" % (time.perf_counter() - started), flush=True)
