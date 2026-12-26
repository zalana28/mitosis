"""SYNGAMY controller: fork transactions, diff dirty cells, merge them back.

v3 of MITOSIS: instead of only mapping items across clones, each clone mutates
its own copy-on-write arena and returns a dirty-cell diff. Non-conflicting
diffs are patched into a fresh VM forked from the base Point; a conflicting
transaction is rebased from the merged Point and retried. The merger VM is
captured as a new Point — a version of the 64 MiB state.

All resources use labels {"app": "syngamy"} so teardown never touches MITOSIS.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from pathlib import Path
from typing import Any

try:
    import virtax
except ImportError:  # helpers stay importable without the SDK (local tests)
    virtax = None  # type: ignore[assignment]

from .client import DEFAULT_IMAGE, MiB, _get_json, _post_json, machine_address, wait_health

AGENT_PATH = Path(__file__).with_name("syngamy_agent.py")
BASE_LABEL = {"app": "syngamy"}
KEY_PATH = "/app/arena.key"


def _ms(seconds: float) -> float:
    return round(seconds * 1000.0, 2)


def _labels(role: str, **extra: str) -> dict[str, str]:
    return {**BASE_LABEL, "syngamy.role": role, **extra}


class Syngamy:
    """Controller for fork → mutate → dirty-diff → merge → new Point."""

    def __init__(self, *, image: str = DEFAULT_IMAGE, cpus: int = 1, memory: int = 256 * MiB, name: str = "syngamy"):
        self.client = virtax.Client()
        self.image_ref = image
        self.cpus = cpus
        self.memory = memory
        self.name = name
        self.warm: dict[str, Any] | None = None

    # ------------------------------------------------------------------ warm
    def provision_warm(
        self,
        job_path: str,
        *,
        agent_path: str = str(AGENT_PATH),
        name: str | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        c = self.client
        run_name = name or f"{self.name}-warm-{secrets.token_hex(3)}"
        labels = _labels("warm", **{"syngamy.name": run_name})
        network = c.network.create(name=f"{run_name}-net", labels=labels)
        image = c.image.oci(self.image_ref, labels=labels, name=f"{run_name}-img")
        machine = c.machine.create(
            image,
            name=run_name,
            cpus=self.cpus,
            memory=self.memory,
            command=["/bin/sh"],
            args=[
                "-c",
                "while [ ! -f /app/go ]; do sleep 0.05; done; exec python3 -u /app/syngamy_agent.py",
            ],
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
        self.warm = {
            "name": run_name,
            "machine_id": machine.id,
            "network_id": network.id,
            "address": address,
            "health": health,
            "boot_ms": _ms(time.perf_counter() - t_go),
            "total_ms": _ms(time.perf_counter() - started),
        }
        return self.warm

    # --------------------------------------------------------------- helpers
    def _clone(self, wc: Any, point_id: str, name: str, labels: dict[str, str]):
        network = wc.network.create(name=f"{name}-net", labels=labels)
        machine_id = None
        try:
            start = wc.image.point(point_id)
            clone = wc.machine.create(
                start,
                name=name,
                devices=[virtax.NetDevice(network=network.id, name="main")],
                labels=labels,
            )
            machine_id = clone.id
            placed = wc.machine.until(clone, "running")
            address = machine_address(placed)
            health = wait_health(address, 8000, timeout=60.0)
            return {
                "network": network,
                "network_id": network.id,
                "machine_id": machine_id,
                "address": address,
                "health": health,
            }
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

    @staticmethod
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

    def capture_base(self, name: str | None = None) -> dict[str, Any]:
        """Capture V0 from the warm machine."""
        if self.warm is None:
            raise RuntimeError("call provision_warm() first")
        started = time.perf_counter()
        labels = _labels("state", **{"syngamy.state": "v0"})
        point = self.client.machine.capture(
            self.warm["machine_id"],
            name=name or f"{self.name}-state-v0",
            labels=labels,
            wait=True,
        )
        return {
            "version": 0,
            "point_id": point.id,
            "capture_ms": _ms(time.perf_counter() - started),
            "digest": self.warm["health"].get("data_sha256"),
            "health": self.warm["health"],
        }

    # ------------------------------------------------------------ transaction
    def apply_transaction(
        self,
        point_id: str,
        txn: str,
        cells: list[int],
        *,
        reads: list[int] | None = None,
        expect_marker: str | None = None,
        expect_boot_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Fork one clone from point_id, apply txn writes, return its dirty diff."""
        started = time.perf_counter()
        run_id = secrets.token_hex(3)
        labels = _labels("txn", **{"syngamy.run": run_id, "syngamy.txn": txn})
        wc = virtax.Client()
        machine_id = None
        network = None
        record: dict[str, Any] = {"txn": txn, "written": list(cells), "parent_point": point_id}
        try:
            t = time.perf_counter()
            clone = self._clone(wc, point_id, f"{self.name}-txn-{txn}-{run_id}", labels)
            network = clone["network"]
            machine_id = clone["machine_id"]
            health = clone["health"]
            record.update(
                {
                    "machine_id": machine_id,
                    "address": clone["address"],
                    "ready_ms": _ms(time.perf_counter() - started),
                    "marker": health.get("memory_marker"),
                    "boot_nonce": health.get("boot_nonce"),
                    "marker_ok": (health.get("memory_marker") == expect_marker) if expect_marker else None,
                    "boot_nonce_ok": (health.get("boot_nonce") == expect_boot_nonce) if expect_boot_nonce else None,
                    "health_ms": _ms(time.perf_counter() - t),
                }
            )
            try:
                wc.fs.stat(machine_id, KEY_PATH)
                record["warm_key_absent"] = False
            except virtax.Missing:
                record["warm_key_absent"] = True
            except Exception as exc:  # noqa: BLE001
                record["warm_key_absent"] = False
                record["warm_key_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"

            t = time.perf_counter()
            payload = {"txn": txn, "cells": list(cells)}
            if reads:
                payload["reads"] = list(reads)
            reply = _post_json(clone["address"], 8000, "/apply", payload)
            record["apply_ms"] = _ms(time.perf_counter() - t)
            record["reads"] = reply.get("reads", [])
            record["read_set"] = reply.get("read_set", [])
            record["changed"] = reply["changed"]
            record["changed_cells"] = reply["changed_cells"]
            record["unexpected_changed"] = reply["unexpected_changed"]
            record["missing_changed"] = reply["missing_changed"]
            record["bytes_sent"] = reply["bytes_sent"]
            record["digest_after"] = reply["digest_after"]
            record["scan_ms"] = reply["scan_ms"]
            record["reply_ms"] = reply["ms"]
            record["marker"] = reply["marker"]
            record["boot_nonce"] = reply["boot_nonce"]
            record["total_ms"] = _ms(time.perf_counter() - started)
            return record
        except Exception as exc:  # noqa: BLE001
            record["error"] = f"{type(exc).__name__}: {exc}"
            return record
        finally:
            cleanup_ms, errors = self._cleanup(wc, machine_id, network)
            record["cleanup_ms"] = cleanup_ms
            if errors:
                record["cleanup_error"] = "; ".join(errors)
            wc.close()

    # ------------------------------------------------------------------ merge
    def merge_patches(
        self,
        base_point_id: str,
        patches: list[dict[str, Any]],
        *,
        version: int,
        expect_digest: str | None = None,
        expect_marker: str | None = None,
        expect_boot_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Fork a fresh VM from base_point_id, apply dirty cells, capture new Point."""
        started = time.perf_counter()
        run_id = secrets.token_hex(3)
        labels = _labels("state", **{"syngamy.state": f"v{version}", "syngamy.run": run_id})
        wc = virtax.Client()
        network = None
        machine_id = None
        record: dict[str, Any] = {"version": version, "parent_point": base_point_id}
        try:
            clone = self._clone(wc, base_point_id, f"{self.name}-merge-v{version}-{run_id}", labels)
            network = clone["network"]
            machine_id = clone["machine_id"]
            health = clone["health"]
            record.update(
                {
                    "machine_id": machine_id,
                    "address": clone["address"],
                    "ready_ms": _ms(time.perf_counter() - started),
                    "marker": health.get("memory_marker"),
                    "boot_nonce": health.get("boot_nonce"),
                    "marker_ok": (health.get("memory_marker") == expect_marker) if expect_marker else None,
                    "boot_nonce_ok": (health.get("boot_nonce") == expect_boot_nonce) if expect_boot_nonce else None,
                }
            )
            t = time.perf_counter()
            reply = _post_json(clone["address"], 8000, "/patch", {"patches": patches})
            record["patch_ms"] = _ms(time.perf_counter() - t)
            record["applied"] = reply["applied"]
            record["rejected"] = reply["rejected"]
            record["digest_after"] = reply["digest_after"]
            record["digest_ok"] = (reply["digest_after"] == expect_digest) if expect_digest else None
            t = time.perf_counter()
            point = wc.machine.capture(
                machine_id,
                name=f"{self.name}-state-v{version}-{run_id}",
                labels=labels,
                wait=True,
            )
            record["point_id"] = point.id
            record["capture_ms"] = _ms(time.perf_counter() - t)
            record["total_ms"] = _ms(time.perf_counter() - started)
            return record
        except Exception as exc:  # noqa: BLE001
            record["error"] = f"{type(exc).__name__}: {exc}"
            return record
        finally:
            cleanup_ms, errors = self._cleanup(wc, machine_id, network)
            record["cleanup_ms"] = cleanup_ms
            if errors:
                record["cleanup_error"] = "; ".join(errors)
            wc.close()

    # ------------------------------------------------------------------ probe
    def probe_point(
        self,
        point_id: str,
        *,
        expect_marker: str | None = None,
        expect_boot_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Fork a point without mutating it; report its /health (for final digest proof)."""
        started = time.perf_counter()
        labels = _labels("probe", **{"syngamy.run": secrets.token_hex(3)})
        wc = virtax.Client()
        network = None
        machine_id = None
        record: dict[str, Any] = {"point_id": point_id}
        try:
            clone = self._clone(wc, point_id, f"{self.name}-probe-{secrets.token_hex(3)}", labels)
            network = clone["network"]
            machine_id = clone["machine_id"]
            health = clone["health"]
            record.update(
                {
                    "machine_id": machine_id,
                    "address": clone["address"],
                    "ready_ms": _ms(time.perf_counter() - started),
                    "health": health,
                    "digest": health.get("data_sha256"),
                    "marker_ok": (health.get("memory_marker") == expect_marker) if expect_marker else None,
                    "boot_nonce_ok": (health.get("boot_nonce") == expect_boot_nonce) if expect_boot_nonce else None,
                    "warm_key_on_disk": health.get("warm_key_on_disk"),
                }
            )
            return record
        except Exception as exc:  # noqa: BLE001
            record["error"] = f"{type(exc).__name__}: {exc}"
            return record
        finally:
            cleanup_ms, errors = self._cleanup(wc, machine_id, network)
            record["cleanup_ms"] = cleanup_ms
            if errors:
                record["cleanup_error"] = "; ".join(errors)
            wc.close()

    # --------------------------------------------------------------- teardown
    def teardown(self) -> dict[str, Any]:
        c = self.client
        removed = {"machines": 0, "points": 0, "networks": 0, "disks": 0, "errors": []}
        for machine in c.machine.list(labels=dict(BASE_LABEL)):
            try:
                if machine.phase not in ("stopped", "hibernated"):
                    c.machine.stop(machine, force=True, wait=True)
                c.machine.remove(machine, disks="all")
                removed["machines"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"machine {machine.id}: {exc}")
        for point in c.point.list(labels=dict(BASE_LABEL)):
            try:
                c.point.remove(point)
                removed["points"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"point {point.id}: {exc}")
        for network in c.network.list(labels=dict(BASE_LABEL)):
            try:
                c.network.remove(network)
                removed["networks"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"network {network.id}: {exc}")
        for disk in c.disk.list(labels=dict(BASE_LABEL)):
            try:
                c.disk.remove(disk)
                removed["disks"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"disk {disk.id}: {exc}")
        return removed

    def inventory(self) -> dict[str, int]:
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
