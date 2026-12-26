"""MITOSIS controller: turn a warm Python machine into a parallel fork-map.

Public surface
--------------
Mitosis(image=..., name=...).provision_warm(job_path)
    Boot one warm machine, upload the agent + job, keep its state in RAM.
    Returns a dict describing the warm machine (ids, private address, health).

Mitosis.forkmap(items, workers=N, verify=fn)
    Capture one Virtax Point of the warm machine, fork N clones from it,
    hand each clone a slice of `items`, collect and verify results, then
    tear the clones down. Returns a full run record with timings + proof.

The controller talks to each VM over its private Virtax network address, so
no public port is needed for the fork map itself. Everything uses the official
`virtax` Python SDK and is labelled `app=mitosis` for safe cleanup.
"""

from __future__ import annotations

import json
import os
import secrets
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

try:
    import virtax
except ImportError:  # pragma: no cover - helpers stay importable without the SDK
    virtax = None  # type: ignore[assignment]

AGENT_PATH = Path(__file__).with_name("worker_agent.py")
DEFAULT_IMAGE = "docker.io/library/python:3.12-slim"
MiB = 1 << 20
GiB = 1 << 30
BASE_LABEL = {"app": "mitosis"}


def _ms(seconds: float) -> float:
    return round(seconds * 1000.0, 2)


def _labels(**extra: str) -> dict[str, str]:
    return {**BASE_LABEL, **extra}


def machine_address(placed: Any, net_name: str = "main") -> str:
    """The private IPv4 address of a Placed machine's net device."""
    for device in placed.shape.devices:
        if getattr(device, "name", None) == net_name and getattr(device, "address", None):
            return str(device.address)
    raise RuntimeError(f"machine {placed.id} has no address on net {net_name}")


def _get_json(host: str, port: int, path: str, timeout: float = 5.0) -> dict:
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=timeout) as reply:
        return json.loads(reply.read().decode())


def _post_json(host: str, port: int, path: str, payload: dict, timeout: float = 120.0) -> dict:
    request = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=json.dumps(payload, separators=(",", ":")).encode(),
        headers={"Content-Type": "application/json", "Connection": "close"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return json.loads(reply.read().decode())


def wait_health(host: str, port: int, timeout: float = 30.0, interval: float = 0.02) -> dict:
    deadline = time.perf_counter() + timeout
    last: BaseException | None = None
    while time.perf_counter() < deadline:
        try:
            health = _get_json(host, port, "/health", timeout=1.0)
            if health.get("ok"):
                return health
        except Exception as exc:  # noqa: BLE001 - connection refused while a clone is still booting
            last = exc
        time.sleep(interval)
    raise TimeoutError(f"agent at {host}:{port} did not become healthy in {timeout}s: {last}")


class Mitosis:
    """Controller for warm-machine fork maps."""

    def __init__(
        self,
        *,
        image: str = DEFAULT_IMAGE,
        cpus: int = 1,
        memory: int = 256 * MiB,
        name: str = "mitosis",
    ) -> None:
        self.image_ref = image
        self.cpus = cpus
        self.memory = memory
        if virtax is None:
            raise RuntimeError("mitosis needs the official `virtax` Python package: pip install virtax")
        self.name = name
        self.client = virtax.Client()
        self.warm: dict[str, Any] | None = None

    # ------------------------------------------------------------------ warm
    def provision_warm(
        self,
        job_path: str | os.PathLike[str],
        *,
        agent_path: str | os.PathLike[str] = AGENT_PATH,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Create the warm machine and leave it running with its state in RAM."""
        started = time.perf_counter()
        c = self.client
        run_name = name or f"{self.name}-warm-{secrets.token_hex(3)}"
        labels = _labels(**{"mitosis.role": "warm", "mitosis.name": run_name})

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
                "while [ ! -f /app/go ]; do sleep 0.05; done; exec python3 -u /app/worker_agent.py",
            ],
            devices=[virtax.NetDevice(network=network.id, name="main")],
            labels=labels,
        )
        placed = c.machine.until(machine, "running")
        address = machine_address(placed)

        c.fs.write(machine, "/app/worker_agent.py", Path(agent_path).read_bytes(), mode=0o644)
        c.fs.write(machine, "/app/job.py", Path(job_path).read_bytes(), mode=0o644)
        c.fs.write(machine, "/app/go", b"1", mode=0o644)

        t_go = time.perf_counter()
        health = wait_health(address, 8000, timeout=60.0)
        self.warm = {
            "name": run_name,
            "machine_id": machine.id,
            "network_id": network.id,
            "address": address,
            "health": health,
            "boot_ms": _ms(time.perf_counter() - t_go),
            "total_ms": _ms(time.perf_counter() - started),
            "labels": labels,
        }
        return self.warm

    # ---------------------------------------------------------------- forkmap
    def forkmap(
        self,
        items: list[Any],
        *,
        workers: int = 8,
        verify: Callable[[Any], Any] | None = None,
        run_name: str | None = None,
        cleanup: bool = True,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        inject_loss: int | None = None,
        max_attempts: int = 2,
    ) -> dict[str, Any]:
        """Capture one Point, fork `workers` clones, map `items` over them.

        inject_loss=K simulates losing clone K after it boots (before /run);
        that worker is re-forked from the same Point and finishes its slice.
        """
        if self.warm is None:
            raise RuntimeError("call provision_warm() first")
        if not items:
            raise ValueError("items must not be empty")
        workers = max(1, min(int(workers), len(items)))
        if inject_loss is not None and not (0 <= int(inject_loss) < workers):
            inject_loss = None

        c = self.client
        run_id = secrets.token_hex(4)
        name = run_name or f"{self.name}-{run_id}"
        labels = _labels(**{"mitosis.role": "fork", "mitosis.run": run_id})
        warm = self.warm
        started = time.perf_counter()

        def emit(**event: Any) -> None:
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:  # noqa: BLE001 - listeners must never break a run
                    pass

        emit(event="start", name=name, workers=workers, items=len(items), inject_loss=inject_loss)

        # 1. Freeze the warm machine into one Point.
        t0 = time.perf_counter()
        point = c.machine.capture(warm["machine_id"], name=f"{name}-point", labels=labels, wait=True)
        capture_ms = _ms(time.perf_counter() - t0)
        emit(event="point_ready", ms=capture_ms, point=point.id)

        # 2. Split items round-robin so every clone gets the same amount of work.
        buckets: list[list[int]] = [[] for _ in range(workers)]
        for index in range(len(items)):
            buckets[index % workers].append(index)

        def clean_attempt(wc: Any, machine_id: str | None) -> tuple[float | None, str | None]:
            t = time.perf_counter()
            err = None
            try:
                if machine_id is not None:
                    wc.machine.stop(machine_id, force=True, wait=True)
                    wc.machine.remove(machine_id, disks="all")
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
            return _ms(time.perf_counter() - t), err

        def one_worker(worker_index: int, indices: list[int]) -> dict[str, Any]:
            wc = virtax.Client()
            previous_attempts: list[dict[str, Any]] = []
            last_error: str | None = None
            try:
                for attempt in range(max_attempts):
                    attempt_start = time.perf_counter()
                    record: dict[str, Any] = {
                        "worker": worker_index,
                        "indexes": indices,
                        "attempt": attempt + 1,
                        "machine_id": None,
                        "address": None,
                        "ready_ms": None,
                        "run_ms": None,
                    }
                    machine_id: str | None = None
                    try:
                        t = time.perf_counter()
                        from_point = wc.image.point(point.id)
                        record["image_point_ms"] = _ms(time.perf_counter() - t)

                        t = time.perf_counter()
                        clone = wc.machine.create(
                            from_point,
                            name=f"{name}-w{worker_index}-a{attempt}",
                            devices=[virtax.NetDevice(network=warm["network_id"], name="main")],
                            labels=labels,
                        )
                        machine_id = clone.id
                        record["machine_id"] = clone.id
                        record["create_ms"] = _ms(time.perf_counter() - t)

                        t = time.perf_counter()
                        placed = wc.machine.until(clone, "running")
                        address = machine_address(placed)
                        record["address"] = address
                        record["running_ms"] = _ms(time.perf_counter() - t)

                        t = time.perf_counter()
                        health = wait_health(address, 8000, timeout=30.0)
                        record["health_ms"] = _ms(time.perf_counter() - t)
                        record["ready_ms"] = _ms(time.perf_counter() - attempt_start)
                        record["health"] = health
                        emit(
                            event="worker_ready",
                            worker=worker_index,
                            attempt=attempt + 1,
                            ready_ms=record["ready_ms"],
                            address=address,
                            machine_id=clone.id,
                        )

                        # Deterministic fault injection: lose this clone after it
                        # booted, then let the retry heal it from the same Point.
                        if inject_loss == worker_index and attempt == 0:
                            emit(event="worker_lost", worker=worker_index, attempt=1, machine_id=clone.id, address=address)
                            wc.machine.stop(clone.id, force=True, wait=True)
                            raise RuntimeError("InjectedLoss: clone lost after boot")

                        # Independent check that the on-disk key is gone in the clone.
                        try:
                            wc.fs.stat(clone.id, "/app/warm.key")
                            record["warm_key_absent"] = False
                            record["warm_key_stat_error"] = None
                        except virtax.Missing as exc:
                            record["warm_key_absent"] = True
                            record["warm_key_stat_error"] = type(exc).__name__
                        except Exception as exc:  # noqa: BLE001
                            record["warm_key_absent"] = False
                            record["warm_key_stat_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

                        t = time.perf_counter()
                        response = _post_json(
                            address,
                            8000,
                            "/run",
                            {"work": [{"index": i, "item": items[i]} for i in indices]},
                        )
                        record["run_ms"] = _ms(time.perf_counter() - t)
                        record["response_ms"] = response["ms"]
                        record["marker"] = response["marker"]
                        record["boot_nonce"] = response["boot_nonce"]
                        record["hostname"] = response["hostname"]
                        record["pid"] = response["pid"]
                        record["results"] = response["results"]

                        # The result is not only numbers: keep this clone's live state as a
                        # descendant Point, so a later fork can continue from where it stopped.
                        t = time.perf_counter()
                        try:
                            descendant = wc.machine.capture(
                                clone.id,
                                name=f"{name}-w{worker_index}-descendant",
                                labels=labels,
                                wait=True,
                            )
                            record["descendant_point"] = descendant.id
                            record["descendant_capture_ms"] = _ms(time.perf_counter() - t)
                        except Exception as exc:  # noqa: BLE001
                            record["descendant_error"] = f"{type(exc).__name__}: {exc}"

                        record["attempts"] = attempt + 1
                        if previous_attempts:
                            record["previous_attempts"] = previous_attempts
                            record["recovered"] = True
                        elif inject_loss == worker_index:
                            record["recovered"] = False

                        cleanup_ms, cleanup_error = (None, None)
                        if cleanup:
                            cleanup_ms, cleanup_error = clean_attempt(wc, machine_id)
                        record["cleanup_ms"] = cleanup_ms
                        if cleanup_error:
                            record["cleanup_error"] = cleanup_error

                        emit(
                            event="worker_done",
                            worker=worker_index,
                            attempt=attempt + 1,
                            run_ms=record["run_ms"],
                            items=len(response["results"]),
                            descendant=record.get("descendant_point"),
                            recovered=bool(record.get("recovered")),
                        )
                        if record.get("recovered"):
                            emit(event="worker_recovered", worker=worker_index, attempt=attempt + 1)
                        return record

                    except Exception as exc:  # noqa: BLE001
                        last_error = f"{type(exc).__name__}: {exc}"
                        cleanup_ms, cleanup_error = clean_attempt(wc, machine_id)
                        entry = {
                            "attempt": attempt + 1,
                            "machine_id": machine_id,
                            "address": record.get("address"),
                            "ready_ms": record.get("ready_ms"),
                            "error": last_error,
                            "cleanup_ms": cleanup_ms,
                        }
                        if cleanup_error:
                            entry["cleanup_error"] = cleanup_error
                        previous_attempts.append(entry)
                        if attempt + 1 < max_attempts:
                            emit(
                                event="worker_retry",
                                worker=worker_index,
                                next_attempt=attempt + 2,
                                why=last_error,
                            )
                            continue
                        fail = {
                            "worker": worker_index,
                            "indexes": indices,
                            "error": last_error,
                            "attempts": attempt + 1,
                            "previous_attempts": previous_attempts,
                        }
                        emit(event="worker_error", worker=worker_index, error=last_error)
                        return fail
                # unreachable, but keeps type checkers calm
                return {"worker": worker_index, "indexes": indices, "error": last_error or "unknown"}
            finally:
                wc.close()

        records: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(one_worker, i, bucket) for i, bucket in enumerate(buckets)]
            for future in as_completed(futures):
                records.append(future.result())
        records.sort(key=lambda item: item["worker"])
        wall_ms = _ms(time.perf_counter() - started)
        emit(event="done", wall_ms=wall_ms)

        # 3. Flatten results and verify against an independent oracle.
        by_index: dict[int, dict[str, Any]] = {}
        for record in records:
            for result in record.get("results", []):
                by_index[result["index"]] = {**result, "worker": record["worker"]}
        ordered = [by_index.get(i) for i in range(len(items))]
        verification = None
        if verify is not None:
            mismatches = []
            for i, entry in enumerate(ordered):
                expected = verify(items[i])
                got = entry.get("value") if entry else None
                if entry is None or got != expected:
                    mismatches.append({"index": i, "item": items[i], "expected": expected, "got": got})
            verification = {
                "checked": len(items),
                "passed": len(items) - len(mismatches),
                "failed": len(mismatches),
                "mismatches": mismatches[:10],
                "ok": not mismatches,
            }

        # 4. Proof that every clone is the same warm process resumed, not a cold restart.
        warm_health = warm["health"]
        ok_records = [r for r in records if "error" not in r]
        fault_injection = None
        if inject_loss is not None:
            target = next((r for r in records if r["worker"] == inject_loss), None)
            lost = [
                p
                for p in (target or {}).get("previous_attempts", [])
                if "InjectedLoss" in (p.get("error") or "")
            ]
            fault_injection = {
                "requested": True,
                "worker": inject_loss,
                "triggered": bool(lost),
                "lost_machine_id": lost[0].get("machine_id") if lost else None,
                "recovered": bool(target and target.get("recovered") and "error" not in target),
                "recover_attempts": (target or {}).get("attempts"),
            }
        proof = {
            "markers_match": bool(ok_records)
            and all(r.get("marker") == warm_health.get("memory_marker") for r in ok_records),
            "boot_nonces_match": bool(ok_records)
            and all(r.get("boot_nonce") == warm_health.get("boot_nonce") for r in ok_records),
            "warm_key_absent": bool(ok_records)
            and all(r.get("warm_key_absent") is True for r in ok_records),
            "descendant_points": bool(ok_records)
            and all(r.get("descendant_point") for r in ok_records),
            "descendants": [r.get("descendant_point") for r in ok_records],
            "all_workers_ok": all("error" not in r for r in records),
            "marker": warm_health.get("memory_marker"),
            "boot_nonce": warm_health.get("boot_nonce"),
            "data_sha256": warm_health.get("data_sha256"),
            "data_bytes": warm_health.get("data_bytes"),
        }
        if fault_injection is not None:
            proof["fault_injection"] = fault_injection

        return {
            "run_id": run_id,
            "name": name,
            "workers": workers,
            "items": len(items),
            "started_unix": time.time(),
            "wall_ms": wall_ms,
            "point": {"id": point.id, "capture_ms": capture_ms},
            "warm": {
                "machine_id": warm["machine_id"],
                "address": warm["address"],
                "health": warm_health,
            },
            "per_worker": records,
            "results": ordered,
            "verification": verification,
            "proof": proof,
            "timings": _summarise(records),
            "inject_loss": inject_loss,
        }

    # --------------------------------------------------------------- lineage
    def fork_point(
        self,
        point_id: str,
        *,
        item: Any = None,
        verify: Callable[[Any], Any] | None = None,
        expect_marker: str | None = None,
        expect_boot_nonce: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Fork a new machine from an existing Point (e.g. a descendant Point),
        verify it serves inherited memory, run one item if given, capture its
        own descendant Point, then clean up the machine.

        Returns a record that can be chained: use record["child_point"] for the
        next generation.
        """
        c = self.client
        run_id = secrets.token_hex(4)
        nm = name or f"{self.name}-lineage-{run_id}"
        labels = _labels(**{"mitosis.role": "lineage", "mitosis.run": run_id})
        started = time.perf_counter()
        record: dict[str, Any] = {"kind": "lineage", "run_id": run_id, "name": nm, "parent_point": point_id, "item": item}
        network = None
        machine_id = None
        try:
            network = c.network.create(name=f"{nm}-net", labels=labels)
            record["network_id"] = network.id

            t = time.perf_counter()
            start = c.image.point(point_id)
            record["image_point_ms"] = _ms(time.perf_counter() - t)

            t = time.perf_counter()
            machine = c.machine.create(
                start,
                name=nm,
                devices=[virtax.NetDevice(network=network.id, name="main")],
                labels=labels,
            )
            machine_id = machine.id
            record["machine_id"] = machine.id
            record["create_ms"] = _ms(time.perf_counter() - t)

            t = time.perf_counter()
            placed = c.machine.until(machine, "running")
            address = machine_address(placed)
            record["address"] = address
            record["running_ms"] = _ms(time.perf_counter() - t)

            t = time.perf_counter()
            health = wait_health(address, 8000, timeout=60.0)
            record["health_ms"] = _ms(time.perf_counter() - t)
            record["ready_ms"] = _ms(time.perf_counter() - started)
            record["health"] = health
            record["marker"] = health.get("memory_marker")
            record["boot_nonce"] = health.get("boot_nonce")
            record["marker_ok"] = (record["marker"] == expect_marker) if expect_marker else None
            record["boot_nonce_ok"] = (record["boot_nonce"] == expect_boot_nonce) if expect_boot_nonce else None

            try:
                c.fs.stat(machine.id, "/app/warm.key")
                record["warm_key_absent"] = False
            except virtax.Missing:
                record["warm_key_absent"] = True
            except Exception as exc:  # noqa: BLE001
                record["warm_key_absent"] = False
                record["warm_key_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

            if item is not None:
                t = time.perf_counter()
                response = _post_json(address, 8000, "/run", {"work": [{"index": 0, "item": item}]})
                record["run_ms"] = _ms(time.perf_counter() - t)
                record["response_ms"] = response["ms"]
                record["value"] = response["results"][0]["value"]
                record["verified"] = bool(response["results"][0]["value"] == verify(item)) if verify else None

            # Capture this fork's own descendant before it vanishes: the lineage
            # can keep branching from any generation.
            t = time.perf_counter()
            descendant = c.machine.capture(machine.id, name=f"{nm}-descendant", labels=labels, wait=True)
            record["child_point"] = descendant.id
            record["descendant_capture_ms"] = _ms(time.perf_counter() - t)
            record["elapsed_ms"] = _ms(time.perf_counter() - started)
            return record
        except Exception as exc:  # noqa: BLE001
            record["error"] = f"{type(exc).__name__}: {exc}"
            return record
        finally:
            t = time.perf_counter()
            errors: list[str] = []
            if machine_id is not None:
                try:
                    c.machine.stop(machine_id, force=True, wait=True)
                    c.machine.remove(machine_id, disks="all")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"machine: {exc}")
            if network is not None:
                try:
                    c.network.remove(network)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"network: {exc}")
            record["cleanup_ms"] = _ms(time.perf_counter() - t)
            if errors:
                record["cleanup_error"] = "; ".join(errors)

    # --------------------------------------------------------------- teardown
    def teardown(self, *, keep_warm: bool = False, keep_points: bool = False) -> dict[str, Any]:
        """Remove every resource labelled app=mitosis (or only the forks)."""
        c = self.client
        removed = {"machines": 0, "ports": 0, "points": 0, "networks": 0, "disks": 0, "errors": []}
        label = dict(BASE_LABEL)
        for machine in c.machine.list(labels=label):
            if keep_warm and self.warm and machine.id == self.warm["machine_id"]:
                continue
            try:
                if machine.phase not in ("stopped", "hibernated"):
                    c.machine.stop(machine, force=True, wait=True)
                c.machine.remove(machine, disks="all")
                removed["machines"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"machine {machine.id}: {exc}")
        for port in c.port.list(labels=label):
            try:
                c.port.release(port)
                removed["ports"] += 1
            except Exception as exc:  # noqa: BLE001
                removed["errors"].append(f"port {port.id}: {exc}")
        if not keep_points:
            for point in c.point.list(labels=label):
                try:
                    c.point.remove(point)
                    removed["points"] += 1
                except Exception as exc:  # noqa: BLE001
                    removed["errors"].append(f"point {point.id}: {exc}")
        if not keep_warm:
            for network in c.network.list(labels=label):
                try:
                    c.network.remove(network)
                    removed["networks"] += 1
                except Exception as exc:  # noqa: BLE001
                    removed["errors"].append(f"network {network.id}: {exc}")
            for disk in c.disk.list(labels=label):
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


def _summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in records if "error" not in r]

    def stats(key: str) -> dict[str, float] | None:
        values = sorted(float(r[key]) for r in ok if key in r)
        if not values:
            return None
        mid = len(values) // 2
        median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
        return {
            "n": len(values),
            "min": round(values[0], 2),
            "median": round(median, 2),
            "max": round(values[-1], 2),
        }

    return {
        "image_point_ms": stats("image_point_ms"),
        "create_ms": stats("create_ms"),
        "running_ms": stats("running_ms"),
        "health_ms": stats("health_ms"),
        "ready_ms": stats("ready_ms"),
        "run_ms": stats("run_ms"),
        "response_ms": stats("response_ms"),
        "descendant_capture_ms": stats("descendant_capture_ms"),
        "cleanup_ms": stats("cleanup_ms"),
        "errors": [{"worker": r["worker"], "error": r["error"]} for r in records if "error" in r],
    }
