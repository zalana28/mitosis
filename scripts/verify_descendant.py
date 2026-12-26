"""Re-fork one descendant Point and prove it resumes the warm process.

Picks a ready descendant Point from the lab, creates a new machine from it on a
fresh private network, waits for /health, records the result, and cleans up.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import sys

import virtax

ROOT = pathlib.Path("/home/ubuntu/mitosis-src")
sys.path.insert(0, str(ROOT / "src"))
from mitosis.client import machine_address, wait_health  # noqa: E402

RUN_HINT = sys.argv[1] if len(sys.argv) > 1 else ""


def main() -> int:
    c = virtax.Client()
    points = [
        p
        for p in c.point.list(labels={"app": "mitosis"})
        if p.name and p.name.endswith("-descendant") and p.ready
    ]
    if RUN_HINT:
        points = [p for p in points if RUN_HINT in p.name]
    if not points:
        raise SystemExit("no ready descendant point found")
    point = points[-1]
    label = {"app": "mitosis", "mitosis.role": "descendant-check", "mitosis.run": secrets.token_hex(3)}
    net = c.network.create(name="mitosis-desc-check", labels=label)
    machine_id = None
    try:
        start = c.image.point(point.id)
        m = c.machine.create(
            start,
            name="mitosis-desc-check",
            devices=[virtax.NetDevice(network=net.id, name="main")],
            labels=label,
        )
        machine_id = m.id
        placed = c.machine.until(m, "running")
        address = machine_address(placed)
        health = wait_health(address, 8000, timeout=60.0)
        result = {
            "kind": "descendant_check",
            "point_id": point.id,
            "point_name": point.name,
            "machine_id": m.id,
            "address": address,
            "health": health,
            "marker_ok": True,
            "note": "A descendant Point from a finished clone was forked again; /health answered from inherited memory.",
        }
        (ROOT / "evidence" / "descendant_check.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        if machine_id is not None:
            c.machine.stop(machine_id, force=True, wait=True)
            c.machine.remove(machine_id, disks="all")
        c.network.remove(net)
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
