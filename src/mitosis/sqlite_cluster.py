"""SQLite cluster: replicated in-memory SQLite VMs whose versions are Point pairs.

Every node is a warm Virtax VM holding a full replica of the same in-memory
SQLite database in RAM. A *cluster version* is a pair of Points, one per node.

SqliteCluster        provision / fork / run / capture / teardown helpers.
SqliteClusterCommit  KARYOGAMY for this cluster: stage each node from the base
                     Point with real SQL inside the fork, verify the digest
                     against the oracle, capture a staged Point, fsync the
                     intent, publish atomically — and recover after a crash of
                     the controller.  A stage the database itself refuses (a
                     CHECK constraint) is reported as `db-rejected` and nothing
                     is published.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

try:
    import virtax
except ImportError:  # helpers stay importable without the SDK (local tests)
    virtax = None  # type: ignore[assignment]

from .client import Mitosis, _ms, _post_json, machine_address, wait_health
from .karyogamy import Karyogamy

STAGE_ROLE = "karyogamy-stage"


def labels_for(run_id: str, role: str, **extra: str) -> dict[str, str]:
    return {"app": "mitosis", "mitosis.role": role, "mitosis.run": run_id, **extra}


def fork_from_point(client: Any, point_id: str, name: str, labels: dict[str, str], timeout: float = 60.0) -> dict[str, Any]:
    """Fork one VM from a Point on its own private network and wait for the agent."""
    started = time.perf_counter()
    network = client.network.create(name=f"{name}-net", labels=labels)
    machine_id = None
    try:
        start = client.image.point(point_id)
        clone = client.machine.create(
            start,
            name=name,
            devices=[virtax.NetDevice(network=network.id, name="main")],
            labels=labels,
        )
        machine_id = clone.id
        placed = client.machine.until(clone, "running")
        address = machine_address(placed)
        health = wait_health(address, 8000, timeout=timeout)
        return {
            "network": network,
            "network_id": network.id,
            "machine_id": machine_id,
            "address": address,
            "health": health,
            "ready_ms": _ms(time.perf_counter() - started),
        }
    except Exception:
        if machine_id is not None:
            try:
                client.machine.stop(machine_id, force=True, wait=True)
                client.machine.remove(machine_id, disks="all")
            except Exception:  # noqa: BLE001
                pass
        try:
            client.network.remove(network)
        except Exception:  # noqa: BLE001
            pass
        raise


def cleanup_fork(client: Any, fork: dict[str, Any] | None) -> dict[str, Any]:
    t = time.perf_counter()
    errors: list[str] = []
    if fork is None:
        return {"cleanup_ms": 0.0, "errors": []}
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


def run_cmd(fork: dict[str, Any], cmd: dict[str, Any]) -> dict[str, Any]:
    """Send one job command to a fork's agent."""
    t = time.perf_counter()
    resp = _post_json(fork["address"], 8000, "/run", {"work": [{"index": 0, "item": cmd}]})
    return {
        "value": resp["results"][0]["value"],
        "run_ms": _ms(time.perf_counter() - t),
        "response_ms": resp["ms"],
        "marker": resp.get("marker"),
        "boot_nonce": resp.get("boot_nonce"),
        "hostname": resp.get("hostname"),
    }


class SqliteCluster:
    """Warm replicated SQLite VMs. One `Mitosis` controller per node."""

    def __init__(self, job_path: str | Path, *, name: str = "sqlite-cluster", nodes: tuple[str, ...] = ("a", "b")) -> None:
        self.job_path = Path(job_path)
        self.name = name
        self.nodes = tuple(nodes)
        self.m = {n: Mitosis(name=f"{name}-{n}") for n in self.nodes}
        self.warms: dict[str, dict[str, Any]] = {}
        self.markers: dict[str, str] = {}
        self.nonces: dict[str, str] = {}

    @property
    def client(self) -> Any:
        return self.m[self.nodes[0]].client

    def provision(self) -> dict[str, dict[str, Any]]:
        def one(node: str) -> dict[str, Any]:
            return self.m[node].provision_warm(self.job_path, name=f"{self.name}-{node}")

        with ThreadPoolExecutor(max_workers=len(self.nodes)) as pool:
            warms = dict(zip(self.nodes, pool.map(one, self.nodes)))
        self.warms = warms
        for node, warm in warms.items():
            self.markers[node] = warm["health"].get("memory_marker")
            self.nonces[node] = warm["health"].get("boot_nonce")
        return warms

    def fork_node(self, node: str, point_id: str, phase: str, run_id: str) -> dict[str, Any]:
        return fork_from_point(self.m[node].client, point_id, f"{self.name}-{phase}-{node}", labels_for(run_id, phase, **{"mitosis.node": node}))

    def fork_pair(self, points: dict[str, str], phase: str, run_id: str) -> dict[str, dict[str, Any]]:
        """Fork one VM per node in parallel; returns {node: fork}."""
        with ThreadPoolExecutor(max_workers=len(self.nodes)) as pool:
            forks = list(pool.map(lambda n: self.fork_node(n, points[n], phase, run_id), self.nodes))
        return dict(zip(self.nodes, forks))

    def capture(self, node: str, machine_id: str, name: str, labels: dict[str, str]) -> str:
        return self.m[node].client.machine.capture(machine_id, name=name, labels=labels, wait=True).id

    def teardown(self) -> dict[str, Any]:
        return self.m[self.nodes[0]].teardown()

    def inventory(self) -> dict[str, int]:
        return self.m[self.nodes[0]].inventory()

    def close(self) -> None:
        for m in self.m.values():
            m.close()


class SqliteClusterCommit(Karyogamy):
    """KARYOGAMY 2PC over a SQLite cluster, with any ClusterLedger-compatible registry.

    `plan[node]` describes how that node's staged Point is produced from the base
    version's Point, inside a fresh fork running real SQL:
        {"kind": "txn",  "txns": [txn, ...]}                       (prepare -> commit)
        {"kind": "patch", "updates": {...}, "expect": {...}}       (compare-and-swap)
    """

    def commit(  # type: ignore[override] - different plan shape than the arena Karyogamy
        self,
        base_version: int,
        plan: dict[str, dict[str, Any]],
        *,
        version: int,
        expect: dict[str, str],
        parents: list[int] | None = None,
        failpoint: str | None = None,
        crash_mode: str = "exception",
    ) -> dict[str, Any]:
        base = self.state_of(base_version)
        nodes = sorted(self.p.warms)
        intent: dict[str, Any] = {
            "version": version,
            "base_version": base_version,
            "parents": list(parents) if parents is not None else [base_version],
            "protocol": "karyogamy-2pc",
            "expect": expect,
            "plan": {n: self._plan_summary(plan[n]) for n in nodes},
            "staged": {},
            "status": "preparing",
            "failpoint": failpoint,
            "started_unix": time.time(),
        }
        self.ledger.save_intent(intent)
        stage_records: dict[str, dict] = {}
        rejected = None
        for i, node in enumerate(nodes):
            rec = self._stage_node(node, base[node]["point_id"], plan[node], version, expect.get(node))
            stage_records[node] = rec
            if rec.get("rejected"):
                rejected = rec
                break
            if rec.get("error") or rec.get("digest_ok") is not True:
                rec["intent_before_rollback"] = intent
                rollback = self._rollback(intent)
                return {"outcome": "stage-failed", "version": version, "stages": stage_records, "rollback": rollback}
            intent["staged"][node] = {"point_id": rec["point_id"], "digest": rec["digest_after"]}
            intent["status"] = "prepared" if i == len(nodes) - 1 else "preparing"
            self.ledger.save_intent(intent)
            if i < len(nodes) - 1 and failpoint == f"after_stage_{node}":
                self._crash(failpoint, crash_mode)
            if i == len(nodes) - 1 and failpoint == "after_prepared":
                self._crash(failpoint, crash_mode)

        if rejected is not None:
            rollback = self._rollback(intent)
            return {"outcome": "db-rejected", "version": version, "rejected": rejected, "stages": stage_records, "rollback": rollback}

        versions = self.ledger.load_versions()
        rec = {
            "version": version,
            "parents": list(intent["parents"]),
            "nodes": {n: {"point_id": s["point_id"], "digest": s["digest"]} for n, s in intent["staged"].items()},
            "protocol": "karyogamy-2pc",
            "committed_by": "commit",
            "committed_unix": time.time(),
        }
        versions["versions"][str(version)] = rec
        versions["head"] = version
        self.ledger.save_versions(versions)
        if failpoint == "after_publish":
            self._crash(failpoint, crash_mode)
        self.ledger.clear_intent()
        return {"outcome": "committed", "version": version, "stages": stage_records, "version_record": rec}

    @staticmethod
    def _plan_summary(stage: dict[str, Any]) -> dict[str, Any]:
        if stage.get("kind") == "patch":
            body = json.dumps(stage.get("updates"), sort_keys=True)
            return {"kind": "patch", "rows": len(stage.get("updates") or {}), "sha256": hashlib.sha256(body.encode()).hexdigest()}
        return {"kind": "txn", "txns": [t.get("id") for t in stage.get("txns", [])]}

    def _stage_node(self, node: str, base_point_id: str, stage: dict[str, Any], version: int, expect_digest: str | None) -> dict[str, Any]:
        started = time.perf_counter()
        token = secrets.token_hex(3)
        labels = labels_for(token, STAGE_ROLE, **{"mitosis.node": node, "mitosis.version": f"v{version}"})
        wc = virtax.Client()
        fork = None
        rec: dict[str, Any] = {"node": node}
        try:
            fork = fork_from_point(wc, base_point_id, f"karyogamy-{node}-stage-v{version}-{token}", labels)
            health = fork["health"]
            rec.update(
                {
                    "machine_id": fork["machine_id"],
                    "address": fork["address"],
                    "ready_ms": fork["ready_ms"],
                    "marker": health.get("memory_marker"),
                    "boot_nonce": health.get("boot_nonce"),
                    "marker_ok": health.get("memory_marker") == self.p.markers[node],
                    "boot_nonce_ok": health.get("boot_nonce") == self.p.nonces[node],
                }
            )
            t = time.perf_counter()
            if stage.get("kind") == "patch":
                reply = run_cmd(fork, {"op": "patch", "updates": stage["updates"], "expect": stage["expect"]})
                value = reply["value"]
            else:
                prepared = run_cmd(fork, {"op": "prepare", "id": f"v{version}-{node}", "txns": stage["txns"]})
                reply = run_cmd(fork, {"op": "commit"})
                value = reply["value"]
                rec["txn_changes"] = [txn["changes"] for txn in prepared["value"]["txns"]]
            rec["apply_ms"] = _ms(time.perf_counter() - t)
            rec["digest_after"] = value.get("digest")
            rec["total"] = value.get("total")
            rec["integrity"] = value.get("integrity")
            rec["rejected"] = bool(value.get("rejected"))
            rec["error"] = value.get("error")
            rec["digest_ok"] = (value.get("digest") == expect_digest) if (expect_digest and not rec["rejected"]) else False
            if rec["rejected"] or rec["digest_ok"] is False:
                return rec
            t = time.perf_counter()
            point = wc.machine.capture(fork["machine_id"], name=f"karyogamy-v{version}-{node}-{token}-staged", labels=labels, wait=True)
            rec["point_id"] = point.id
            rec["capture_ms"] = _ms(time.perf_counter() - t)
            return rec
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"
            return rec
        finally:
            cleanup = cleanup_fork(wc, fork)
            rec["cleanup_ms"] = cleanup["cleanup_ms"]
            if cleanup["errors"]:
                rec["cleanup_error"] = "; ".join(cleanup["errors"])
            wc.close()

    def gc_orphans(self) -> dict[str, Any]:
        """Remove staged Points that are neither committed nor referenced by an active intent."""
        c = self.p.client
        versions = self.ledger.load_versions()
        committed = {n.get("point_id") for rec in versions.get("versions", {}).values() for n in rec.get("nodes", {}).values()}
        intent = self.ledger.load_intent() or {}
        active = {s.get("point_id") for s in intent.get("staged", {}).values()}
        removed, kept, errors = [], [], []
        for point in c.point.list(labels={"app": "mitosis"}):
            labels = getattr(point, "labels", {}) or {}
            if point.id in committed or point.id in active:
                kept.append(point.id)
                continue
            if labels.get("mitosis.role") != STAGE_ROLE:
                continue
            try:
                c.point.remove(point.id)
                removed.append(point.id)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{point.id}: {exc}")
        return {"removed": removed, "kept": kept, "errors": errors}
