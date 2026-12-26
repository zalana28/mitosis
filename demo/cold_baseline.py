"""Cold baseline: what a worker costs when it is NOT a fork of warm memory.

Boots N fresh Virtax machines from the same OCI image, uploads the same agent
and job, lets each generate the 128 MiB dataset from scratch, then asks each
one item. Compare `ready_ms` with the warm clone ready times from forkmap.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import virtax

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))
from mitosis.client import AGENT_PATH, DEFAULT_IMAGE, machine_address, wait_health  # noqa: E402
import job  # noqa: E402

MiB = 1 << 20
EVIDENCE = ROOT / "evidence"


def one_cold(worker: int, base_disk: str, network_id: str, labels: dict[str, str], item):
    record: dict = {"worker": worker}
    t_start = time.perf_counter()
    c = virtax.Client()
    machine_id = None
    try:
        t = time.perf_counter()
        copy = c.disk.copy(base_disk, wait=True)
        record["disk_copy_ms"] = round((time.perf_counter() - t) * 1000, 2)

        t = time.perf_counter()
        machine = c.machine.create(
            virtax.FromOci(disk=copy.id),
            name=f"mitosis-cold-{worker}",
            cpus=1,
            memory=256 * MiB,
            command=["/bin/sh"],
            args=["-c", "while [ ! -f /app/go ]; do sleep 0.05; done; exec python3 -u /app/worker_agent.py"],
            devices=[virtax.NetDevice(network=network_id, name="main")],
            labels=labels,
        )
        machine_id = machine.id
        placed = c.machine.until(machine, "running")
        address = machine_address(placed)
        record["create_running_ms"] = round((time.perf_counter() - t) * 1000, 2)

        c.fs.write(machine, "/app/worker_agent.py", Path(AGENT_PATH).read_bytes(), mode=0o644)
        c.fs.write(machine, "/app/job.py", (ROOT / "demo" / "job.py").read_bytes(), mode=0o644)
        c.fs.write(machine, "/app/go", b"1", mode=0o644)

        t = time.perf_counter()
        health = wait_health(address, 8000, timeout=90.0)
        record["ready_ms"] = round((time.perf_counter() - t_start) * 1000, 2)
        record["post_go_ms"] = round((time.perf_counter() - t) * 1000, 2)
        record["hostname"] = health.get("hostname")
        record["warm_seconds"] = health.get("warm_seconds")

        t = time.perf_counter()
        request = urllib.request.Request(
            f"http://{address}:8000/run",
            data=json.dumps({"work": [{"index": 0, "item": item}]}).encode(),
            headers={"Content-Type": "application/json", "Connection": "close"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=120) as reply:
            response = json.loads(reply.read().decode())
        record["run_ms"] = round((time.perf_counter() - t) * 1000, 2)
        record["value"] = response["results"][0]["value"]
        return record
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record
    finally:
        try:
            if machine_id is not None:
                c.machine.stop(machine_id, force=True, wait=True)
                c.machine.remove(machine_id, disks="all")
        except Exception as exc:  # noqa: BLE001
            record["cleanup_error"] = f"{type(exc).__name__}: {exc}"
        c.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--item", type=int, default=0)
    args = parser.parse_args()
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    c = virtax.Client()
    run_id = secrets.token_hex(4)
    labels = {"app": "mitosis", "mitosis.role": "cold", "mitosis.run": run_id}
    network = c.network.create(name=f"mitosis-cold-{run_id}", labels=labels)
    base = c.image.oci(DEFAULT_IMAGE, labels=labels, name=f"mitosis-cold-{run_id}-img")
    base_disk = base.disk

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(one_cold, i, base_disk, network.id, labels, args.item)
            for i in range(args.workers)
        ]
        records = [future.result() for future in futures]
    wall_ms = round((time.perf_counter() - started) * 1000, 2)

    # Cleanup base disk + network.
    for disk in c.disk.list(labels=labels):
        try:
            c.disk.remove(disk)
        except Exception:  # noqa: BLE001
            pass
    try:
        c.network.remove(network)
    except Exception:  # noqa: BLE001
        pass
    c.close()

    ok = [r for r in records if "error" not in r]
    ready = sorted(r["ready_ms"] for r in ok)
    result = {
        "kind": "cold_baseline",
        "run_id": run_id,
        "workers": args.workers,
        "item": args.item,
        "wall_ms": wall_ms,
        "records": records,
        "median_ready_ms": round(ready[len(ready) // 2], 2) if ready else None,
        "errors": [r["error"] for r in records if "error" in r],
        "generated_unix": time.time(),
    }
    (EVIDENCE / "cold_baseline.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
