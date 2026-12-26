"""KARYOGAMY (v5): atomic two-phase cluster commit with crash recovery.

PLASMOGAMY merges two nodes' arenas into a new Point pair. KARYOGAMY makes
publishing that pair atomic with respect to controller failure:

  1. PREPARE: for every node, fork a fresh VM from the base version Point,
     patch dirty cells, verify the full arena digest against the oracle, and
     capture a *staged* Point. After each node the durable intent file is
     fsynced (status preparing -> prepared).
  2. COMMIT: atomically replace versions.json (tmp file + fsync + rename) with
     the new version pointing at both staged Points.

If the controller dies after staging only one node, recovery rolls back and
deletes the staged Point: no partial version exists. If it dies after both
nodes are staged, recovery checks both Points are ready and rolls the version
forward. If it dies after the version file was replaced, recovery is a no-op
that clears the intent. `SimulatedCrash` lets tests stop at each of those three
points.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

try:
    import virtax
except ImportError:  # helpers stay importable without the SDK (local tests)
    virtax = None  # type: ignore[assignment]

from .client import _post_json
from .plasmogamy import Plasmogamy, _cleanup, _clone
from .syngamy import _ms


class SimulatedCrash(RuntimeError):
    """Raised at a named failpoint to emulate a controller process dying."""


class ClusterLedger:
    """Durable controller metadata: versions.json + intent.json, written atomically."""

    def __init__(self, directory: str | os.PathLike[str]):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.versions_path = self.dir / "versions.json"
        self.intent_path = self.dir / "intent.json"

    def _write_atomic(self, path: Path, obj: Any) -> None:
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        payload = json.dumps(obj, indent=2).encode()
        with open(tmp, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            fd = os.open(self.dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass

    def load_versions(self) -> dict:
        if not self.versions_path.exists():
            return {"head": None, "versions": {}}
        return json.loads(self.versions_path.read_text())

    def save_versions(self, obj: dict) -> None:
        self._write_atomic(self.versions_path, obj)

    def load_intent(self) -> dict | None:
        if not self.intent_path.exists():
            return None
        return json.loads(self.intent_path.read_text())

    def save_intent(self, obj: dict) -> None:
        self._write_atomic(self.intent_path, obj)

    def clear_intent(self) -> None:
        try:
            self.intent_path.unlink()
        except FileNotFoundError:
            pass


class ClusterView:
    """Minimal cluster view (nodes, markers, nonces) reconstructed from durable warm metadata.

    Lets a fresh recovery process rebuild just enough to call Karyogamy.recover()
    without provisioning warm machines again.
    """

    def __init__(self, warms: dict, markers: dict, nonces: dict):
        self.warms = {node: dict(info) for node, info in warms.items()}
        self.markers = dict(markers)
        self.nonces = dict(nonces)
        self.client = virtax.Client()

    def close(self) -> None:
        self.client.close()


class Karyogamy:
    """Atomic cluster commit over a Plasmogamy cluster."""

    def __init__(self, cluster: Plasmogamy, ledger: Any):
        self.p = cluster
        self.ledger = ClusterLedger(ledger) if isinstance(ledger, (str, os.PathLike)) else ledger

    # ---------------------------------------------------------------- ledger
    def bootstrap(self, state0: dict, version: int = 0) -> dict:
        rec = self._version_record(version, state0, parents=[], committed_by="bootstrap")
        versions = self.ledger.load_versions()
        versions["versions"][str(version)] = rec
        versions["head"] = version
        self.ledger.save_versions(versions)
        return rec

    def _version_record(self, version: int, state: dict, *, parents: list[int], committed_by: str) -> dict:
        return {
            "version": version,
            "parents": parents,
            "nodes": {
                node: {"point_id": state[node]["point_id"], "digest": state[node].get("digest")}
                for node in self.p.warms
            },
            "protocol": "karyogamy-2pc",
            "committed_by": committed_by,
            "committed_unix": time.time(),
        }

    def state_of(self, version: int) -> dict:
        versions = self.ledger.load_versions()
        rec = versions["versions"][str(version)]
        return {
            node: {
                "point_id": rec["nodes"][node]["point_id"],
                "digest": rec["nodes"][node]["digest"],
                "marker": self.p.markers[node],
                "boot_nonce": self.p.nonces[node],
            }
            for node in self.p.warms
        }

    def head(self) -> dict:
        versions = self.ledger.load_versions()
        return {
            "head": versions["head"],
            "versions": [int(v) for v in versions["versions"]],
            "head_record": versions["versions"].get(str(versions["head"])),
        }

    # ---------------------------------------------------------------- stage
    def _stage_node(self, node: str, base_point_id: str, patches: list[dict], version: int, expect_digest: str | None) -> dict:
        started = time.perf_counter()
        token = secrets.token_hex(3)
        labels = {
            "app": "plasmogamy",
            "plasmogamy.role": "karyogamy-stage",
            "plasmogamy.node": node,
            "plasmogamy.version": f"v{version}",
            "plasmogamy.run": token,
        }
        wc = virtax.Client()
        machine_id = None
        network = None
        rec: dict[str, Any] = {"node": node}
        try:
            clone = _clone(wc, base_point_id, f"karyogamy-{node}-stage-v{version}-{token}", labels, f"karyogamy-{node}-stage-{token}-net")
            network = clone["network"]
            machine_id = clone["machine_id"]
            health = clone["health"]
            rec.update(
                {
                    "machine_id": machine_id,
                    "address": clone["address"],
                    "ready_ms": _ms(time.perf_counter() - started),
                    "marker": health.get("memory_marker"),
                    "boot_nonce": health.get("boot_nonce"),
                    "marker_ok": health.get("memory_marker") == self.p.markers[node],
                    "boot_nonce_ok": health.get("boot_nonce") == self.p.nonces[node],
                }
            )
            t = time.perf_counter()
            reply = _post_json(clone["address"], 8000, "/patch", {"patches": patches})
            rec.update(
                {
                    "patch_ms": _ms(time.perf_counter() - t),
                    "applied": reply.get("applied", 0),
                    "rejected": reply.get("rejected", []),
                    "digest_after": reply.get("digest_after"),
                    "digest_ok": (reply.get("digest_after") == expect_digest) if expect_digest else None,
                }
            )
            if rec["rejected"] or rec["digest_ok"] is False:
                raise RuntimeError(f"stage {node}: patch rejected or digest mismatch")
            t = time.perf_counter()
            point = wc.machine.capture(
                machine_id,
                name=f"karyogamy-v{version}-{node}-{token}-staged",
                labels=labels,
                wait=True,
            )
            rec["point_id"] = point.id
            rec["capture_ms"] = _ms(time.perf_counter() - t)
            return rec
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"
            return rec
        finally:
            _, errors = _cleanup(wc, machine_id, network)
            if errors:
                rec["cleanup_error"] = "; ".join(errors)
            wc.close()

    # ---------------------------------------------------------------- commit
    def commit(
        self,
        base_version: int,
        patches: dict[str, list[dict]],
        *,
        version: int,
        expect: dict[str, str],
        failpoint: str | None = None,
        crash_mode: str = "exception",
        parents: list[int] | None = None,
    ) -> dict:
        """Prepare all nodes, fsync intent, publish atomically.

        failpoint in {after_stage_a, after_prepared, after_publish}; crash_mode
        "exception" raises SimulatedCrash, "sigkill" sends SIGKILL to this process
        so an external supervisor must recover from the durable ledger.
        """
        base = self.state_of(base_version)
        nodes = sorted(self.p.warms)
        intent: dict[str, Any] = {
            "version": version,
            "base_version": base_version,
            "parents": list(parents) if parents is not None else [base_version],
            "expected": expect,
            "patches": {n: [c["cell"] for c in patches.get(n, [])] for n in nodes},
            "staged": {},
            "status": "preparing",
            "failpoint": failpoint,
            "started_unix": time.time(),
        }
        self.ledger.save_intent(intent)
        stage_records: dict[str, dict] = {}
        for i, node in enumerate(nodes):
            rec = self._stage_node(node, base[node]["point_id"], patches.get(node, []), version, expect.get(node))
            stage_records[node] = rec
            if rec.get("error") or rec.get("digest_ok") is not True:
                # Real failure, not a failpoint: roll back any staged points.
                rec["intent_before_rollback"] = intent
                self._rollback(intent)
                return {"outcome": "stage-failed", "version": version, "stages": stage_records}
            intent["staged"][node] = {"point_id": rec["point_id"], "digest": rec["digest_after"]}
            intent["status"] = "prepared" if i == len(nodes) - 1 else "preparing"
            self.ledger.save_intent(intent)
            if i < len(nodes) - 1 and failpoint == f"after_stage_{node}":
                self._crash(failpoint, crash_mode)
            if i == len(nodes) - 1 and failpoint == "after_prepared":
                self._crash(failpoint, crash_mode)

        # Atomic publish: a single rename of versions.json.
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
    def _crash(failpoint: str, crash_mode: str) -> None:
        if crash_mode == "sigkill":
            os.kill(os.getpid(), 9)
        raise SimulatedCrash(failpoint)

    # -------------------------------------------------------------------- gc
    def gc_orphans(self) -> dict:
        """Remove karyogamy-stage Points that are neither committed nor referenced by an active intent."""
        c = self.p.client
        versions = self.ledger.load_versions()
        committed = {
            node.get("point_id")
            for rec in versions.get("versions", {}).values()
            for node in rec.get("nodes", {}).values()
            if node.get("point_id")
        }
        intent = self.ledger.load_intent() or {}
        active = {
            staged.get("point_id")
            for staged in intent.get("staged", {}).values()
            if staged.get("point_id")
        }
        removed, kept, errors = [], [], []
        for point in c.point.list(labels={"app": "plasmogamy"}):
            labels = getattr(point, "labels", {}) or {}
            if point.id in committed or point.id in active:
                kept.append({"point_id": point.id, "reason": "committed" if point.id in committed else "active-intent"})
                continue
            if labels.get("plasmogamy.role") != "karyogamy-stage":
                continue
            try:
                c.point.remove(point.id)
                removed.append(point.id)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{point.id}: {exc}")
        return {"removed": removed, "kept": kept, "errors": errors}

    # --------------------------------------------------------------- recover
    def _rollback(self, intent: dict) -> dict:
        removed = []
        errors = []
        c = self.p.client
        for node, staged in intent.get("staged", {}).items():
            pid = staged.get("point_id")
            if not pid:
                continue
            try:
                c.point.remove(pid)
                removed.append({"node": node, "point_id": pid})
            except Exception as exc:  # noqa: BLE001
                errors.append({"node": node, "point_id": pid, "error": str(exc)})
        self.ledger.clear_intent()
        return {"removed_points": removed, "errors": errors}

    def recover(self) -> dict:
        """Decide the fate of an interrupted commit from durable files + Point state only."""
        intent = self.ledger.load_intent()
        if intent is None:
            return {"outcome": "nothing-to-recover"}
        versions = self.ledger.load_versions()
        version = intent["version"]
        if str(version) in versions["versions"]:
            self.ledger.clear_intent()
            return {"outcome": "already-committed", "version": version, "head": versions["head"], "cleared_intent": True}

        nodes = sorted(self.p.warms)
        staged = intent.get("staged", {})
        complete = len(staged) == len(nodes) and all(n in staged for n in nodes)
        ready = complete
        point_states = {}
        c = self.p.client
        if complete:
            for node in nodes:
                pid = staged[node].get("point_id")
                try:
                    point = c.point.get(pid)
                    point_states[node] = {"point_id": pid, "ready": bool(point.ready), "failed": point.failed}
                    if not point.ready or point.failed:
                        ready = False
                except Exception as exc:  # noqa: BLE001
                    point_states[node] = {"point_id": pid, "error": f"{type(exc).__name__}: {exc}"}
                    ready = False

        if complete and ready and intent.get("status") == "prepared":
            rec = {
                "version": version,
                "parents": list(intent.get("parents", [intent["base_version"]])),
                "nodes": {n: {"point_id": staged[n]["point_id"], "digest": staged[n]["digest"]} for n in nodes},
                "protocol": "karyogamy-2pc",
                "committed_by": "recovery",
                "committed_unix": time.time(),
            }
            versions["versions"][str(version)] = rec
            versions["head"] = version
            self.ledger.save_versions(versions)
            self.ledger.clear_intent()
            return {
                "outcome": "rolled-forward",
                "version": version,
                "head": version,
                "points": point_states,
                "version_record": rec,
            }

        rollback = self._rollback(intent)
        return {
            "outcome": "rolled-back",
            "version": version,
            "base_version": intent["base_version"],
            "staged_nodes": sorted(staged),
            "missing_nodes": [n for n in nodes if n not in staged],
            **rollback,
        }
