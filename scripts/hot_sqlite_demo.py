"""HOT FORKCAST: fork a live SQLite database while it is being actively written.

A background writer thread in the warm VM commits real SQLite transactions
continuously. A Virtax Point is captured mid-workload; three clones inherit the
open DB *and the running writer thread*, keep writing independently, and each
must pass PRAGMA integrity_check, contiguous journal, zero negative balances,
conserved total and warm-process marker/nonce checks.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import virtax  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms, _post_json, machine_address, wait_health  # noqa: E402

ACCOUNTS = 1024
TOTAL = sum(100_000 + (i * 37) % 1000 for i in range(ACCOUNTS))
CLONES = 3


def labels_for(run_id: str, role: str) -> dict[str, str]:
    return {"app": "mitosis", "mitosis.role": role, "mitosis.run": run_id}


def fork_from_point(client, point_id: str, name: str, labels: dict) -> dict:
    started = time.perf_counter()
    network = client.network.create(name=f"{name}-net", labels=labels)
    machine_id = None
    try:
        start = client.image.point(point_id)
        clone = client.machine.create(start, name=name, devices=[virtax.NetDevice(network=network.id, name="main")], labels=labels)
        machine_id = clone.id
        placed = client.machine.until(clone, "running")
        address = machine_address(placed)
        health = wait_health(address, 8000, timeout=60.0)
        return {"network": network, "machine_id": machine_id, "address": address, "health": health,
                "ready_ms": _ms(time.perf_counter() - started)}
    except Exception:
        try:
            if machine_id:
                client.machine.stop(machine_id, force=True, wait=True)
                client.machine.remove(machine_id, disks="all")
        except Exception:  # noqa: BLE001
            pass
        try:
            client.network.remove(network)
        except Exception:  # noqa: BLE001
            pass
        raise


def cleanup_fork(client, fork: dict) -> dict:
    t = time.perf_counter()
    errors = []
    try:
        client.machine.stop(fork["machine_id"], force=True, wait=True)
        client.machine.remove(fork["machine_id"], disks="all")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"machine: {exc}")
    try:
        client.network.remove(fork["network"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"network: {exc}")
    return {"cleanup_ms": _ms(time.perf_counter() - t), "errors": errors}


def get_health(address: str) -> dict:
    with urllib.request.urlopen(f"http://{address}:8000/health", timeout=5) as r:
        return json.loads(r.read().decode())


def status(fork: dict) -> dict:
    t = time.perf_counter()
    resp = _post_json(fork["address"], 8000, "/run", {"work": [{"index": 0, "item": {"op": "status"}}]})
    out = resp["results"][0]["value"]
    out["run_ms"] = _ms(time.perf_counter() - t)
    out["marker"] = resp.get("marker")
    out["boot_nonce"] = resp.get("boot_nonce")
    return out


def main() -> int:
    started = time.perf_counter()
    problems: list[str] = []
    run_id = secrets.token_hex(4)
    evidence: dict = {
        "kind": "hot_sqlite_demo",
        "started_unix": time.time(),
        "state": {"engine": "Python stdlib sqlite3 in-memory DB + background writer thread",
                  "accounts": ACCOUNTS, "initial_total": TOTAL, "clones": CLONES},
    }
    m = Mitosis(name="hotfork")
    try:
        warm = m.provision_warm(ROOT / "demo" / "hot_sqlite_job.py", name="hotfork-warm")
        wh = get_health(warm["address"])
        evidence["warm"] = {"machine_id": warm["machine_id"], "address": warm["address"], "boot_ms": warm["boot_ms"],
                            "total_ms": warm["total_ms"], "health": wh}
        if wh.get("accounts") != ACCOUNTS or wh.get("total_balance") != TOTAL:
            problems.append(f"warm health mismatch: {wh}")
        if wh.get("writer_alive") is not True or (wh.get("journal_count") or 0) < 1:
            problems.append(f"writer not active before capture: {wh}")
        evidence["state"]["sqlite_version"] = wh.get("sqlite_version")

        client = m.client
        lv0 = labels_for(run_id, "v0")
        before = get_health(warm["address"])
        t_cap = time.perf_counter()
        point = client.machine.capture(warm["machine_id"], name="hotfork-v0", labels=lv0, wait=True)
        capture_ms = _ms(time.perf_counter() - t_cap)
        after = get_health(warm["address"])
        evidence["capture"] = {
            "point_id": point.id, "capture_ms": capture_ms,
            "journal_before": before.get("journal_count"), "journal_after": after.get("journal_count"),
            "writer_kept_writing": (after.get("journal_count") or 0) > (before.get("journal_count") or 0),
            "vote": before.get("journal_count"), "capture_window_ms": capture_ms,
        }
        if not evidence["capture"]["writer_kept_writing"]:
            problems.append("writer did not advance during capture")

        def clone_worker(idx: int) -> dict:
            labels = labels_for(run_id, f"clone-{idx}")
            fork = fork_from_point(client, point.id, f"hotfork-clone-{idx}", labels)
            rec: dict = {"clone": idx, "ready_ms": fork["ready_ms"]}
            try:
                s1 = status(fork)
                time.sleep(0.25)
                s2 = status(fork)
                # optional descendant Point while writer is still live
                t = time.perf_counter()
                desc = client.machine.capture(fork["machine_id"], name=f"hotfork-clone-{idx}-desc", labels=labels, wait=True)
                rec["descendant_point"] = desc.id
                rec["descendant_capture_ms"] = _ms(time.perf_counter() - t)
                rec.update({"status1": s1, "status2": s2,
                            "advanced": (s2.get("journal_count") or 0) > (s1.get("journal_count") or 0),
                            "integrity_ok": s2.get("integrity") == "ok" and s1.get("integrity") == "ok",
                            "contiguous": bool(s1.get("contiguous") and s2.get("contiguous")),
                            "zero_negative": s1.get("negative_accounts") == 0 and s2.get("negative_accounts") == 0,
                            "total_ok": s1.get("total") == TOTAL and s2.get("total") == TOTAL and s1.get("accounts") == ACCOUNTS and s2.get("accounts") == ACCOUNTS,
                            "marker_ok": s1.get("marker") == wh.get("memory_marker") and s2.get("marker") == wh.get("memory_marker"),
                            "boot_nonce_ok": s1.get("boot_nonce") == wh.get("boot_nonce") and s2.get("boot_nonce") == wh.get("boot_nonce"),
                            "writer_alive": s2.get("writer_alive") is True})
                rec["fork_marker"] = fork["health"].get("memory_marker")
                rec["fork_boot_nonce"] = fork["health"].get("boot_nonce")
                rec["fork_health_journal"] = fork["health"].get("journal_count")
                return rec
            finally:
                rec_cleanup = cleanup_fork(client, fork)
                rec["cleanup_ms"] = rec_cleanup["cleanup_ms"]
                rec["cleanup_errors"] = rec_cleanup["errors"]
        with ThreadPoolExecutor(max_workers=CLONES) as pool:
            clones = list(pool.map(clone_worker, range(CLONES)))
        evidence["clones"] = clones
        for rec in clones:
            for key in ("advanced", "integrity_ok", "contiguous", "zero_negative", "total_ok", "marker_ok", "boot_nonce_ok", "writer_alive"):
                if rec.get(key) is not True:
                    problems.append(f"clone {rec['clone']} failed {key}: {rec.get('status2')}")
            if not rec.get("descendant_point"):
                problems.append(f"clone {rec['clone']} missing descendant Point")
            if rec.get("cleanup_errors"):
                problems.append(f"clone {rec['clone']} cleanup: {rec['cleanup_errors']}")
        evidence["clones_advanced_all"] = all(r["advanced"] for r in clones)
        evidence["distinct_digests"] = len({r["status2"]["digest"] for r in clones})
        evidence["ok"] = not problems
        evidence["problems"] = problems
    finally:
        try:
            evidence["teardown"] = m.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        try:
            evidence["inventory_after"] = m.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        m.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        out = ROOT / "evidence" / "hot_sqlite_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        summary = {
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "warm_journal": evidence.get("warm", {}).get("health", {}).get("journal_count"),
            "capture": evidence.get("capture"),
            "clones": [{k: c.get(k) for k in ("clone", "ready_ms", "advanced", "integrity_ok", "contiguous", "total_ok", "writer_alive", "descendant_point")} |
                       {"s1_journal": c["status1"]["journal_count"], "s2_journal": c["status2"]["journal_count"]} for c in evidence.get("clones", [])],
            "distinct_digests": evidence.get("distinct_digests"),
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
        }
        print(json.dumps(summary, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
