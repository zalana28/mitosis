"""PLASMOGAMY (v4): transactional fork-merge across a multi-VM cluster.

Two or more warm Virtax machines each own a SYNGAMY cell arena. A transaction
names read/write cells per node; one clone per involved node is forked from that
node's current state Point, applies the writes and reports its dirty-cell diff
plus the hashes of the cells it read. The controller runs optimistic validation
across nodes (write-write AND read-write conflicts), rebases losers on the
merged state, patches dirty cells into fresh VMs per node, and captures a new
Point per node — a cluster state version (a pair of Points).
"""

from __future__ import annotations

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

try:
    import virtax
except ImportError:  # helpers stay importable without the SDK (local tests)
    virtax = None  # type: ignore[assignment]

from .client import DEFAULT_IMAGE, MiB, _post_json, machine_address, wait_health
from .syngamy import AGENT_PATH, KEY_PATH, _ms

BASE_LABEL = {"app": "plasmogamy"}


def _labels(role: str, node: str, **extra: str) -> dict[str, str]:
    return {**BASE_LABEL, "plasmogamy.role": role, "plasmogamy.node": node, **extra}


def _clone(wc: Any, point_id: str, name: str, labels: dict[str, str], net_name: str) -> dict:
    network = wc.network.create(name=net_name, labels=labels)
    machine_id = None
    try:
        start = wc.image.point(point_id)
        machine = wc.machine.create(
            start,
            name=name,
            devices=[virtax.NetDevice(network=network.id, name="main")],
            labels=labels,
        )
        machine_id = machine.id
        placed = wc.machine.until(machine, "running")
        address = machine_address(placed)
        health = wait_health(address, 8000, timeout=60.0)
        return {"network": network, "network_id": network.id, "machine_id": machine_id, "address": address, "health": health}
    except Exception:
        try:
            if machine_id is not None:
                wc.machine.stop(machine_id, force=True, wait=True)
                wc.machine.remove(machine_id, disks="all")
        except Exception:  # noqa: BLE001
            pass
        try:
            wc.network.remove(network)
        except Exception:  # noqa: BLE001
            pass
        raise


def _cleanup(wc: Any, machine_id: str | None, network: Any | None) -> tuple[float, list[str]]:
    t = time.perf_counter()
    errors: list[str] = []
    if machine_id is not None:
        try:
            wc.machine.stop(machine_id, force=True, wait=True)
            wc.machine.remove(machine_id, disks="all")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"machine: {exc}")
    if network is not None:
        try:
            wc.network.remove(network)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"network: {exc}")
    return _ms(time.perf_counter() - t), errors


class Plasmogamy:
    """Controller for cross-VM fork-merge transactions."""

    def __init__(self, *, image: str = DEFAULT_IMAGE, cpus: int = 1, memory: int = 256 * MiB, name: str = "plasmogamy"):
        self.client = virtax.Client()
        self.image_ref = image
        self.cpus = cpus
        self.memory = memory
        self.name = name
        self.warms: dict[str, dict] = {}
        self.markers: dict[str, str] = {}
        self.nonces: dict[str, str] = {}

    # ------------------------------------------------------------- provision
    def _provision_one(self, node: str, job_path: str, env: dict[str, str], agent_path: str) -> dict:
        c = virtax.Client()
        started = time.perf_counter()
        run_name = f"{self.name}-{node}-warm-{secrets.token_hex(3)}"
        labels = _labels("warm", node, **{"plasmogamy.name": run_name})
        try:
            network = c.network.create(name=f"{run_name}-net", labels=labels)
            image = c.image.oci(self.image_ref, labels=labels, name=f"{run_name}-img")
            machine = c.machine.create(
                image,
                name=run_name,
                cpus=self.cpus,
                memory=self.memory,
                env=env,
                command=["/bin/sh"],
                args=["-c", "while [ ! -f /app/go ]; do sleep 0.05; done; exec python3 -u /app/syngamy_agent.py"],
                devices=[virtax.NetDevice(network=network.id, name="main")],
                labels=labels,
            )
            placed = c.machine.until(machine, "running")
            address = machine_address(placed)
            c.fs.write(machine, "/app/syngamy_agent.py", Path(agent_path).read_bytes(), mode=0o644)
            c.fs.write(machine, "/app/arena_job.py", Path(job_path).read_bytes(), mode=0o644)
            c.fs.write(machine, "/app/go", b"1", mode=0o644)
            t_go = time.perf_counter()
            health = wait_health(address, 8000, timeout=90.0)
            return {
                "node": node,
                "name": run_name,
                "machine_id": machine.id,
                "network_id": network.id,
                "address": address,
                "health": health,
                "boot_ms": _ms(time.perf_counter() - t_go),
                "total_ms": _ms(time.perf_counter() - started),
            }
        finally:
            c.close()

    def provision_cluster(self, job_path: str, *, nodes: tuple[str, ...] = ("a", "b"), env: dict[str, str] | None = None, agent_path: str = str(AGENT_PATH)) -> dict:
        started = time.perf_counter()
        env = env or {}
        with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
            warm = list(pool.map(lambda n: self._provision_one(n, job_path, env, agent_path), nodes))
        state = {}
        for w in warm:
            self.warms[w["node"]] = w
            self.markers[w["node"]] = w["health"]["memory_marker"]
            self.nonces[w["node"]] = w["health"]["boot_nonce"]
            state[w["node"]] = {"point_id": None, "digest": w["health"]["data_sha256"], "health": w["health"], "marker": w["health"]["memory_marker"], "boot_nonce": w["health"]["boot_nonce"], "cells": w["health"]["cells"], "cell_bytes": w["health"]["cell_bytes"]}
        state["_wall_ms"] = _ms(time.perf_counter() - started)
        return state

    # --------------------------------------------------------------- snapshots
    def capture_state(self, version: int = 0) -> dict:
        started = time.perf_counter()

        def one(node: str) -> tuple[str, dict]:
            c = virtax.Client()
            try:
                labels = _labels("state", node, **{"plasmogamy.version": f"v{version}"})
                point = c.machine.capture(
                    self.warms[node]["machine_id"],
                    name=f"{self.name}-v{version}-{node}",
                    labels=labels,
                    wait=True,
                )
                return node, {"point_id": point.id, "digest": self.warms[node]["health"]["data_sha256"], "marker": self.markers[node], "boot_nonce": self.nonces[node], "health": self.warms[node]["health"]}
            finally:
                c.close()

        with ThreadPoolExecutor(max_workers=len(self.warms)) as pool:
            pairs = list(pool.map(one, list(self.warms)))
        state = {node: rec for node, rec in pairs}
        state["version"] = version
        state["capture_wall_ms"] = _ms(time.perf_counter() - started)
        return state

    # ------------------------------------------------------------ transaction
    def apply_transaction(self, state: dict, txn: str, writes: dict[str, list[int]] | None = None, reads: dict[str, list[int]] | None = None, adds: dict[str, list[dict]] | None = None) -> dict:
        started = time.perf_counter()
        writes = writes or {}
        reads = reads or {}
        adds = adds or {}
        nodes = sorted(set(writes) | set(reads) | set(adds))
        run_id = secrets.token_hex(3)

        def one(node: str) -> tuple[str, dict]:
            rec: dict[str, Any] = {"node": node}
            wc = virtax.Client()
            machine_id = None
            network = None
            try:
                nstart = time.perf_counter()
                labels = _labels("txn", node, **{"plasmogamy.run": run_id, "plasmogamy.txn": txn})
                clone = _clone(wc, state[node]["point_id"], f"{self.name}-{node}-txn-{txn}-{run_id}", labels, f"{self.name}-{node}-txn-{run_id}-net")
                network = clone["network"]
                machine_id = clone["machine_id"]
                health = clone["health"]
                rec.update(
                    {
                        "machine_id": machine_id,
                        "address": clone["address"],
                        "ready_ms": _ms(time.perf_counter() - nstart),
                        "marker": health.get("memory_marker"),
                        "boot_nonce": health.get("boot_nonce"),
                        "marker_ok": health.get("memory_marker") == self.markers[node],
                        "boot_nonce_ok": health.get("boot_nonce") == self.nonces[node],
                    }
                )
                try:
                    wc.fs.stat(machine_id, KEY_PATH)
                    rec["warm_key_absent"] = False
                except virtax.Missing:
                    rec["warm_key_absent"] = True
                except Exception as exc:  # noqa: BLE001
                    rec["warm_key_absent"] = False
                    rec["warm_key_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"

                payload: dict[str, Any] = {"txn": txn, "cells": list(writes.get(node, []))}
                if reads.get(node):
                    payload["reads"] = list(reads[node])
                if adds.get(node):
                    payload["adds"] = adds[node]
                t = time.perf_counter()
                reply = _post_json(clone["address"], 8000, "/apply", payload)
                rec.update(
                    {
                        "apply_ms": _ms(time.perf_counter() - t),
                        "written": list(writes.get(node, [])),
                        "read_set": reply.get("read_set", []),
                        "reads": reply.get("reads", []),
                        "adds_result": reply.get("adds_result", []),
                        "changed_cells": reply.get("changed_cells", []),
                        "changed": reply.get("changed", []),
                        "unexpected_changed": reply.get("unexpected_changed", []),
                        "missing_changed": reply.get("missing_changed", []),
                        "bytes_sent": reply.get("bytes_sent", 0),
                        "digest_after": reply.get("digest_after"),
                    }
                )
                return node, rec
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
                return node, rec
            finally:
                cleanup_ms, errors = _cleanup(wc, machine_id, network)
                rec["cleanup_ms"] = cleanup_ms
                if errors:
                    rec["cleanup_error"] = "; ".join(errors)
                wc.close()

        with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
            pairs = list(pool.map(one, nodes))
        result = {"txn": txn, "nodes": {node: rec for node, rec in pairs}, "wall_ms": _ms(time.perf_counter() - started)}
        return result

    # ------------------------------------------------------------------ merge
    def merge_state(self, base_state: dict, patches: dict[str, list[dict]], *, version: int, expect: dict[str, str]) -> dict:
        started = time.perf_counter()
        target_nodes = list(self.warms)
        run_id = secrets.token_hex(3)

        def one(node: str) -> tuple[str, dict]:
            node_patches = patches.get(node, [])
            if not node_patches:
                # Nothing to change for this node: reuse the same Point.
                return node, {"node": node, "reused_point": base_state[node]["point_id"], "digest_after": expect.get(node), "digest_ok": expect.get(node) == base_state[node].get("digest"), "applied": 0, "rejected": [], "point_id": base_state[node]["point_id"], "marker_ok": True, "boot_nonce_ok": True}
            rec: dict[str, Any] = {"node": node}
            wc = virtax.Client()
            machine_id = None
            network = None
            try:
                nstart = time.perf_counter()
                labels = _labels("state", node, **{"plasmogamy.version": f"v{version}", "plasmogamy.run": run_id})
                clone = _clone(wc, base_state[node]["point_id"], f"{self.name}-{node}-merge-v{version}-{run_id}", labels, f"{self.name}-{node}-merge-{run_id}-net")
                network = clone["network"]
                machine_id = clone["machine_id"]
                health = clone["health"]
                rec.update(
                    {
                        "machine_id": machine_id,
                        "address": clone["address"],
                        "ready_ms": _ms(time.perf_counter() - nstart),
                        "marker": health.get("memory_marker"),
                        "boot_nonce": health.get("boot_nonce"),
                        "marker_ok": health.get("memory_marker") == self.markers[node],
                        "boot_nonce_ok": health.get("boot_nonce") == self.nonces[node],
                    }
                )
                t = time.perf_counter()
                reply = _post_json(clone["address"], 8000, "/patch", {"patches": node_patches})
                rec.update(
                    {
                        "patch_ms": _ms(time.perf_counter() - t),
                        "applied": reply.get("applied", 0),
                        "rejected": reply.get("rejected", []),
                        "digest_after": reply.get("digest_after"),
                        "digest_ok": reply.get("digest_after") == expect.get(node) if expect.get(node) else None,
                    }
                )
                t = time.perf_counter()
                point = wc.machine.capture(
                    machine_id,
                    name=f"{self.name}-v{version}-{node}-{run_id}",
                    labels=labels,
                    wait=True,
                )
                rec["point_id"] = point.id
                rec["capture_ms"] = _ms(time.perf_counter() - t)
                return node, rec
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
                return node, rec
            finally:
                cleanup_ms, errors = _cleanup(wc, machine_id, network)
                rec["cleanup_ms"] = cleanup_ms
                if errors:
                    rec["cleanup_error"] = "; ".join(errors)
                wc.close()

        with ThreadPoolExecutor(max_workers=len(target_nodes)) as pool:
            pairs = list(pool.map(one, target_nodes))
        result = {node: rec for node, rec in pairs}
        new_state = {"version": version, "merge_wall_ms": _ms(time.perf_counter() - started)}
        for node in target_nodes:
            rec = result[node]
            new_state[node] = {
                "point_id": rec.get("point_id"),
                "digest": rec.get("digest_after"),
                "marker": self.markers[node],
                "boot_nonce": self.nonces[node],
                "from_point": base_state[node]["point_id"],
                "applied": rec.get("applied"),
                "digest_ok": rec.get("digest_ok"),
                "ready_ms": rec.get("ready_ms"),
                "patch_ms": rec.get("patch_ms"),
                "capture_ms": rec.get("capture_ms"),
                "error": rec.get("error"),
            }
        result["_state"] = new_state
        result["merge_wall_ms"] = new_state["merge_wall_ms"]
        return result

    # ------------------------------------------------------------------ read
    def read_cells(self, state: dict, cells: dict[str, list[int]]) -> dict:
        """Fork each named node from its version Point, POST /read, return cell values ({cell: {hash,data}})."""
        started = time.perf_counter()
        nodes = sorted(cells)

        def one(node: str) -> tuple[str, dict]:
            rec: dict[str, Any] = {"node": node}
            wc = virtax.Client()
            machine_id = None
            network = None
            try:
                token = secrets.token_hex(3)
                labels = _labels("read", node, **{"plasmogamy.run": token})
                clone = _clone(wc, state[node]["point_id"], f"{self.name}-{node}-read-{token}", labels, f"{self.name}-{node}-read-{token}-net")
                network = clone["network"]
                machine_id = clone["machine_id"]
                health = clone["health"]
                reply = _post_json(clone["address"], 8000, "/read", {"cells": cells[node]})
                rec.update(
                    {
                        "machine_id": machine_id,
                        "health": health,
                        "cells": {str(c["cell"]): c for c in reply.get("cells", [])},
                        "digest": reply.get("digest"),
                        "marker_ok": health.get("memory_marker") == self.markers[node],
                        "boot_nonce_ok": health.get("boot_nonce") == self.nonces[node],
                    }
                )
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                _, _ = _cleanup(wc, machine_id, network)
                wc.close()
            return node, rec

        with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
            pairs = list(pool.map(one, nodes))
        result = {node: rec for node, rec in pairs}
        result["_wall_ms"] = _ms(time.perf_counter() - started)
        return result

    # ------------------------------------------------------------------ probe
    def probe_state(self, state: dict, *, expect: dict[str, str]) -> dict:
        started = time.perf_counter()

        def one(node: str) -> tuple[str, dict]:
            rec: dict[str, Any] = {"node": node}
            wc = virtax.Client()
            machine_id = None
            network = None
            try:
                token = secrets.token_hex(3)
                labels = _labels("probe", node, **{"plasmogamy.run": token})
                clone = _clone(wc, state[node]["point_id"], f"{self.name}-{node}-probe-{token}", labels, f"{self.name}-{node}-probe-{token}-net")
                network = clone["network"]
                machine_id = clone["machine_id"]
                health = clone["health"]
                rec.update(
                    {
                        "machine_id": machine_id,
                        "address": clone["address"],
                        "health": health,
                        "digest": health.get("data_sha256"),
                        "digest_ok": health.get("data_sha256") == expect.get(node) if expect.get(node) else None,
                        "marker_ok": health.get("memory_marker") == self.markers[node],
                        "boot_nonce_ok": health.get("boot_nonce") == self.nonces[node],
                        "warm_key_on_disk": health.get("warm_key_on_disk"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                _, _ = _cleanup(wc, machine_id, network)
                wc.close()
            return node, rec

        with ThreadPoolExecutor(max_workers=len(self.warms)) as pool:
            pairs = list(pool.map(one, list(self.warms)))
        result = {node: rec for node, rec in pairs}
        result["_wall_ms"] = _ms(time.perf_counter() - started)
        return result

    # --------------------------------------------------------------- teardown
    def teardown(self) -> dict:
        c = self.client
        removed = {"machines": 0, "points": 0, "networks": 0, "disks": 0, "errors": []}
        for machine in c.machine.list(labels=dict(BASE_LABEL)):
            try:
                if machine.phase not in ("stopped", "hibernated"):
                    c.machine.stop(machine, force=True, wait=True)
                c.machine.remove(machine, disks="all")
                removed["machines"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"machine {exc}")
        for point in c.point.list(labels=dict(BASE_LABEL)):
            try:
                c.point.remove(point)
                removed["points"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"point {exc}")
        for network in c.network.list(labels=dict(BASE_LABEL)):
            try:
                c.network.remove(network)
                removed["networks"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"network {exc}")
        for disk in c.disk.list(labels=dict(BASE_LABEL)):
            try:
                c.disk.remove(disk)
                removed["disks"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"disk {exc}")
        return removed

    def inventory(self) -> dict:
        c = self.client
        label = dict(BASE_LABEL)
        return {
            "machines": len(c.machine.list(labels=label)),
            "points": len(c.point.list(labels=label)),
            "networks": len(c.network.list(labels=label)),
            "disks": len(c.disk.list(labels=label)),
        }

    def close(self) -> None:
        self.client.close()
