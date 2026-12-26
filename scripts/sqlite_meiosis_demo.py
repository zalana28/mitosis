"""REAL MEIOSIS (v18): a true three-way merge of a live SQLite cluster.

  V0 (pair of Points) ──┬── V1  branch A: A1 [1->2 500], A2 [5->6 700] + tier(5)=gold
                        └── V2  branch B: B1 [5->9 400] + tier(5)=frozen, B2 [7->8 200]

V3 = three-way merge of V1 and V2 over their common ancestor V0, computed from
the *values* read out of the three live worlds (never from what the
transactions say they did), born through KARYOGAMY 2PC with parents [1, 2] and
published in a signed 3-of-4 quorum registry that contains one Byzantine liar.

The merge meets both kinds of conflict on account 5: the two balance changes
commute (deltas compose: -700 and -400) while the two tier decisions cannot
(the fraud hold wins by policy). The controller is then really SIGKILLed during
the child's commit — twice — and a separate process recovers from the registry.

A second pair of branches shows what a text merge can never express: C
withdraws 60% of account 20 and D withdraws 50%. Each is valid alone; together
they compose arithmetically to 110% — a negative balance — and SQLite's own
CHECK constraint vetoes the child.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.ledger_crypto import make_keypair  # noqa: E402
from mitosis.meiosis import DELTA_COMPOSE, CONFLICT_THEIRS, child_patch, merge3  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger  # noqa: E402
from mitosis.sqlite_cluster import SqliteCluster, SqliteClusterCommit, cleanup_fork, run_cmd  # noqa: E402

NODES = ("a", "b")
ACCOUNTS = 1024
COLUMNS = {"balance": "additive", "tier": "opaque"}
POLICY = "theirs"
REGISTRY_DIR = ROOT / "evidence" / "sqlite_meiosis_registry"
REPLICA = ROOT / "scripts" / "ledger_replica.py"
BYZANTINE = ROOT / "scripts" / "ledger_byzantine.py"
WORKER = ROOT / "scripts" / "sqlite_crash_worker.py"
KEYS_DIR = pathlib.Path(os.environ.get("MITOSIS_KEYS_DIR", "/tmp/mitosis-sqlite-meiosis-keys"))
CRASH_DIR = pathlib.Path("/tmp/mitosis-sqlite-meiosis-crash")
FAKE_TERM, FAKE_HEAD = 999, 666


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def initial_tier(account: int) -> str:
    return "gold" if account % 7 == 0 else "standard"


WITHDRAW_C = int(initial_balance(20) * 0.6)
WITHDRAW_D = int(initial_balance(20) * 0.5)
TXNS = {
    "A1": {"id": "A1", "transfers": [[1, 2, 500]]},
    "A2": {"id": "A2", "transfers": [[5, 6, 700]], "tiers": [[5, "gold"]]},
    "B1": {"id": "B1", "transfers": [[5, 9, 400]], "tiers": [[5, "frozen"]]},
    "B2": {"id": "B2", "transfers": [[7, 8, 200]]},
    "C1": {"id": "C1", "transfers": [[20, 30, WITHDRAW_C]]},
    "D1": {"id": "D1", "transfers": [[20, 40, WITHDRAW_D]]},
}
BRANCHES = {"A": ["A1", "A2"], "B": ["B1", "B2"], "C": ["C1"], "D": ["D1"]}
VERSIONS = {"A": 1, "B": 2, "child": 3, "C": 4, "D": 5}


def apply(rows: dict, txn: dict) -> dict:
    out = {i: list(v) for i, v in rows.items()}
    for src, dst, amount in txn.get("transfers", []):
        out[src][0] -= amount
        out[dst][0] += amount
    for account, tier in txn.get("tiers", []):
        out[account][1] = tier
    return out


def txn_changes(before: dict, txn: dict) -> dict:
    after = apply(before, txn)
    touched = sorted({int(i) for tr in txn.get("transfers", []) for i in tr[:2]} | {int(i) for i, _ in txn.get("tiers", [])})
    return {str(i): {"balance": [before[i][0], after[i][0]], "tier": [before[i][1], after[i][1]]} for i in touched if before[i] != after[i]}


def digest(rows: dict) -> str:
    return hashlib.sha256("".join(f"{i}:{rows[i][0]}:{rows[i][1]}\n" for i in sorted(rows)).encode()).hexdigest()


def branch_rows(start: dict, key: str) -> dict:
    rows = start
    for tid in BRANCHES[key]:
        rows = apply(rows, TXNS[tid])
    return rows


# Serial oracle, computed without any database: every world's rows and digest.
V0_ROWS = {i: [initial_balance(i), initial_tier(i)] for i in range(ACCOUNTS)}
ORACLE_ROWS = {"v0": V0_ROWS, "A": branch_rows(V0_ROWS, "A"), "B": branch_rows(V0_ROWS, "B"),
               "C": branch_rows(V0_ROWS, "C"), "D": branch_rows(V0_ROWS, "D")}
ORACLE_ROWS["child"] = branch_rows(ORACLE_ROWS["A"], "B")
ORACLE_DIGESTS = {k: digest(v) for k, v in ORACLE_ROWS.items()}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get_json(url: str, token: str | None = None):
    req = urllib.request.Request(url, headers={"X-Ledger-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=5) as reply:
        return json.loads(reply.read().decode())


def run_worker(job_path: pathlib.Path, action: str, timeout: float = 180.0) -> dict:
    proc = subprocess.run([sys.executable, str(WORKER), str(job_path), action], capture_output=True, text=True, timeout=timeout)
    out = proc.stdout.strip().splitlines()
    parsed = None
    if out:
        try:
            parsed = json.loads(out[-1])
        except Exception:  # noqa: BLE001
            parsed = None
    return {"action": action, "returncode": proc.returncode, "terminated_by_signal": proc.returncode < 0,
            "signal": -proc.returncode if proc.returncode < 0 else None, "stderr": proc.stderr[-400:], "parsed": parsed}


def stage_brief(res: dict) -> dict:
    return {n: {k: res.get("stages", {}).get(n, {}).get(k) for k in ("point_id", "digest_after", "digest_ok", "ready_ms", "apply_ms", "capture_ms", "marker_ok", "boot_nonce_ok", "error")}
            for n in NODES}


def main() -> int:
    started = time.perf_counter()
    run_id = secrets.token_hex(4)
    token = secrets.token_hex(8)
    problems: list[str] = []
    v0 = ORACLE_ROWS["v0"]
    total0 = sum(b for b, _ in v0.values())
    oracle, digests = ORACLE_ROWS, ORACLE_DIGESTS
    evidence: dict = {
        "kind": "sqlite_meiosis_demo",
        "started_unix": time.time(),
        "state": {"engine": "two-node replicated in-memory SQLite", "accounts": ACCOUNTS, "initial_total": total0,
                  "columns": COLUMNS, "policy": POLICY, "txns": TXNS, "branches": BRANCHES,
                  "oracle_digests": digests, "oracle_totals": {k: sum(b for b, _ in v.values()) for k, v in oracle.items()},
                  "withdraw": {"C": WITHDRAW_C, "D": WITHDRAW_D}},
        "branches": {}, "merge": {}, "crash": [], "probes": {}, "forged_write": {},
    }
    for path in (REGISTRY_DIR, KEYS_DIR, CRASH_DIR):
        if path.exists():
            shutil.rmtree(path)
    REGISTRY_DIR.mkdir(parents=True)
    CRASH_DIR.mkdir(parents=True)
    priv, pub = make_keypair(KEYS_DIR)
    procs: list[subprocess.Popen] = []
    urls: list[str] = []
    replica_secrets: dict[str, str] = {}
    cluster = SqliteCluster(ROOT / "demo" / "sqlite_meiosis_job.py", name="rmeiosis")
    try:
        for i in (1, 2, 3):
            port = free_port()
            secret = f"s{i}"
            procs.append(subprocess.Popen(
                [sys.executable, str(REPLICA), "--port", str(port), "--dir", str(REGISTRY_DIR / f"honest{i}"),
                 "--secret", secret, "--pubkey", pub, "--token", token],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            url = f"http://127.0.0.1:{port}"
            urls.append(url)
            replica_secrets[url] = secret
            for _ in range(200):
                try:
                    if get_json(url + "/health").get("ok"):
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(0.05)
            else:
                raise RuntimeError(f"replica {i} did not start")
        byz_port = free_port()
        procs.append(subprocess.Popen(
            [sys.executable, str(BYZANTINE), "--port", str(byz_port), "--secret", "s4", "--token", token,
             "--fake-term", str(FAKE_TERM), "--fake-head", str(FAKE_HEAD)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        byz_url = f"http://127.0.0.1:{byz_port}"
        urls.append(byz_url)
        replica_secrets[byz_url] = "s4"
        for _ in range(200):
            try:
                if get_json(byz_url + "/health").get("ok"):
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.05)
        q = QuorumLedger(urls, secrets=replica_secrets, signing_key=priv, token=token)
        ledger_spec = {"kind": "quorum", "urls": urls, "secrets": replica_secrets, "signing_key": priv, "token": token}
        evidence["registry"] = {
            "kind": "signed quorum registry over KARYOGAMY 2PC", "majority": q.majority,
            "replicas": [dict(id=f"honest{i}", url=urls[i - 1], role="honest") for i in (1, 2, 3)] + [dict(id="byzantine", url=byz_url, role="byzantine")],
            "record_signing": "RSA-SHA256 controller signatures; replicas verify with the public key",
            "response_signing": "per-replica HMAC-SHA256 over (term, value)",
            "byzantine": {"fake_term": FAKE_TERM, "fake_head": FAKE_HEAD, "behavior": "signs lies with its own valid replica secret, returns fake 200 acks"},
        }
        forged_plain, _ = q._call(urls[0], "PUT", "/data/versions", {"term": 77777, "value": {"head": 999}})
        forged_bad, _ = q._call(urls[0], "PUT", "/data/versions", {"term": 77777, "value": {"head": 999}, "sig": "00" * 32})
        evidence["forged_write"] = {"no_signature_status": forged_plain, "garbage_signature_status": forged_bad}
        if forged_plain != 403 or forged_bad != 403:
            problems.append(f"forged writes not rejected: {forged_plain}/{forged_bad}")

        warms = cluster.provision()
        ha, hb = warms["a"]["health"], warms["b"]["health"]
        evidence["nodes"] = {n: {"machine_id": warms[n]["machine_id"], "address": warms[n]["address"], "boot_ms": warms[n]["boot_ms"], "health": warms[n]["health"]} for n in NODES}
        for n, h in (("a", ha), ("b", hb)):
            if h.get("accounts") != ACCOUNTS or h.get("total_balance") != total0 or h.get("pending") is not None:
                problems.append(f"node {n} warm health mismatch: {h}")
            if h.get("warm_key_on_disk") is not False or not h.get("sqlite_version"):
                problems.append(f"node {n} metadata bad")
        evidence["state"]["sqlite_version"] = ha.get("sqlite_version")
        labels = {"app": "mitosis", "mitosis.role": "v0", "mitosis.run": run_id}
        v0_points = {n: cluster.capture(n, warms[n]["machine_id"], f"rmeiosis-v0-{n}", labels) for n in NODES}
        evidence["v0_points"] = v0_points
        k = SqliteClusterCommit(cluster, q)
        k.bootstrap({n: {"point_id": v0_points[n], "digest": digests["v0"]} for n in NODES}, 0)
        evidence["bootstrap"] = {"head": k.head()["head"], "term": q.term}
        common = {"nodes": list(NODES), "warms": {n: {"name": warms[n]["name"], "machine_id": warms[n]["machine_id"]} for n in NODES},
                  "markers": cluster.markers, "nonces": cluster.nonces, "ledger": ledger_spec}

        def honest_heads() -> dict:
            return {f"honest{i}": (get_json(url + "/data/versions", token).get("value") or {}).get("head") for i, url in enumerate(urls[:3], start=1)}

        def check_stage(key: str, res: dict) -> None:
            rows = v0
            for tid, stage in zip(BRANCHES[key], (res.get("stages") or {}).get("a", {}).get("txn_changes", [])):
                if stage != txn_changes(rows, TXNS[tid]):
                    problems.append(f"{key}/{tid} row changes != oracle")
                rows = apply(rows, TXNS[tid])

        def commit_branch(key: str, failpoint: str | None = None) -> dict:
            version = VERSIONS[key]
            plan = {n: {"kind": "txn", "txns": [TXNS[t] for t in BRANCHES[key]]} for n in NODES}
            expect = {n: digests[key] for n in NODES}
            crash = None
            if failpoint is None:
                res = k.commit(0, plan, version=version, expect=expect, parents=[0])
            else:
                job = {**common, "base_version": 0, "plan": plan, "version": version, "expect": expect, "parents": [0], "failpoint": failpoint}
                path = CRASH_DIR / f"branch-{key}.json"
                path.write_text(json.dumps(job))
                commit_child = run_worker(path, "commit")
                intent = q.load_intent()
                head_before = k.head()["head"]
                recovery_process = run_worker(path, "recover")
                recovery_result = (recovery_process["parsed"] or {}).get("result", {})
                crash = {"failpoint": failpoint, "commit_child": commit_child, "intent_before_recovery": intent,
                         "head_before": head_before, "recovery_process": recovery_process, "recovery_result": recovery_result,
                         "head_after": k.head()["head"]}
                if commit_child["signal"] != 9:
                    problems.append(f"branch {key}: commit child not SIGKILLed")
                if recovery_process["returncode"] != 0 or recovery_result.get("outcome") != "already-committed" or crash["head_after"] != version:
                    problems.append(f"branch {key}: after_publish recovery wrong: {recovery_result}")
                intent = q.load_intent()
                if intent is not None:
                    problems.append(f"branch {key}: intent not cleared by recovery")
                res = {"outcome": "committed", "stages": {}}
            if res.get("outcome") != "committed":
                problems.append(f"branch {key}: commit outcome {res.get('outcome')}")
            state = k.state_of(version)
            if any(state[n]["digest"] != digests[key] for n in NODES):
                problems.append(f"branch {key}: ledger digests != oracle")
            check_stage(key, res if failpoint is None else {"stages": {}})
            heads = honest_heads()
            if any(v != version for v in heads.values()):
                problems.append(f"branch {key}: honest heads {heads}")
            rec = {"version": version, "parents": [0], "txns": BRANCHES[key], "outcome": res.get("outcome"), "term": q.term,
                   "points": {n: state[n]["point_id"] for n in NODES}, "digests": {n: state[n]["digest"] for n in NODES},
                   "honest_heads": heads, "stages": stage_brief(res), "crash": crash}
            evidence["branches"][key] = rec
            return state

        state_a = commit_branch("A")
        state_b = commit_branch("B")

        def read_world(label: str, points: dict) -> dict:
            pair = cluster.fork_pair(points, f"read-{label}", run_id)
            try:
                rows, ready = {}, {}
                for n in NODES:
                    reply = run_cmd(pair[n], {"op": "read"})
                    if reply["marker"] != cluster.markers[n] or reply["boot_nonce"] != cluster.nonces[n]:
                        problems.append(f"read {label}/{n}: marker/nonce mismatch")
                    rows[n] = reply["value"]["rows"]
                    ready[n] = pair[n]["ready_ms"]
                if rows["a"] != rows["b"]:
                    problems.append(f"read {label}: replicas differ")
                return {"rows": rows["a"], "ready_ms": ready}
            finally:
                for n in NODES:
                    cleanup_fork(cluster.client, pair[n])

        base_w = read_world("base", v0_points)
        left_w = read_world("left", {n: state_a[n]["point_id"] for n in NODES})
        right_w = read_world("right", {n: state_b[n]["point_id"] for n in NODES})
        images = {"base": base_w["rows"], "left": left_w["rows"], "right": right_w["rows"]}
        if digest({int(i): [r["balance"], r["tier"]] for i, r in images["base"].items()}) != digests["v0"]:
            problems.append("base image read from V0 forks != oracle V0")
        merge = merge3(images["base"], images["left"], images["right"], columns=COLUMNS, policy=POLICY)
        merged_digest = digest({int(i): [r["balance"], r["tier"]] for i, r in merge["rows"].items()})
        updates, expect_img = child_patch(merge, images["base"])
        touched = sorted(int(i) for i in updates)
        if not merge["ok"] or merged_digest != digests["child"] or merge["deletes"]:
            problems.append(f"merge does not reproduce the serial oracle: ok={merge['ok']} {merged_digest[:12]} vs {digests['child'][:12]}")
        bal5 = next((d for d in merge["decisions"] if d["key"] == "5" and d["column"] == "balance"), {})
        tier5 = next((d for d in merge["decisions"] if d["key"] == "5" and d["column"] == "tier"), {})
        if bal5.get("kind") != DELTA_COMPOSE or bal5.get("merged") != v0[5][0] - 1100:
            problems.append(f"account 5 balance not delta-composed: {bal5}")
        if tier5.get("kind") != CONFLICT_THEIRS or tier5.get("merged") != "frozen":
            problems.append(f"account 5 tier conflict not resolved by policy: {tier5}")
        evidence["merge"] = {
            "inputs": {label: {"sha256": hashlib.sha256(json.dumps(img, sort_keys=True).encode()).hexdigest(), "ready_ms": w["ready_ms"]}
                       for label, img, w in (("base", images["base"], base_w), ("left", images["left"], left_w), ("right", images["right"], right_w))},
            "touched": touched,
            "images": {label: {str(i): img[str(i)] for i in touched} for label, img in images.items()},
            "decisions": [d for d in merge["decisions"] if d["kind"] != "unchanged"],
            "conflicts": merge["conflicts"],
            "summary": merge["summary"],
            "merged_digest": merged_digest,
            "oracle_digest": digests["child"],
            "patch": {"updates": updates, "expect": expect_img},
            "ok": merge["ok"],
        }

        child_plan = {n: {"kind": "patch", "updates": updates, "expect": expect_img} for n in NODES}
        child_expect = {n: digests["child"] for n in NODES}
        for name, failpoint, expected, head_before_expected in (
            ("A-sigkill-after-first-stage", "after_stage_a", "rolled-back", 2),
            ("B-sigkill-after-prepared", "after_prepared", "rolled-forward", 2),
        ):
            job = {**common, "base_version": 0, "plan": child_plan, "version": VERSIONS["child"], "expect": child_expect, "parents": [1, 2], "failpoint": failpoint}
            path = CRASH_DIR / f"child-{name}.json"
            path.write_text(json.dumps(job))
            commit_child = run_worker(path, "commit")
            if commit_child["signal"] != 9:
                problems.append(f"{name}: commit child not SIGKILLed (rc={commit_child['returncode']})")
            intent = q.load_intent()
            head_before = k.head()["head"]
            recovery_process = run_worker(path, "recover")
            recovery_result = (recovery_process["parsed"] or {}).get("result", {})
            head_after = k.head()
            staged_check = []
            if expected == "rolled-back":
                for item in recovery_result.get("removed_points", []):
                    try:
                        cluster.client.point.get(item["point_id"])
                        staged_check.append({"node": item["node"], "point_id": item["point_id"], "exists": True})
                    except Exception as exc:  # noqa: BLE001
                        staged_check.append({"node": item["node"], "point_id": item["point_id"], "exists": False, "error": type(exc).__name__})
                if any(x.get("exists") for x in staged_check):
                    problems.append(f"{name}: rolled-back staged Point still exists")
            if recovery_process["returncode"] != 0 or recovery_result.get("outcome") != expected:
                problems.append(f"{name}: recovery outcome {recovery_result.get('outcome')} != {expected}")
            if head_before != head_before_expected or head_after["head"] != (VERSIONS["child"] if expected == "rolled-forward" else head_before_expected):
                problems.append(f"{name}: head {head_before} -> {head_after['head']}")
            if q.load_intent() is not None:
                problems.append(f"{name}: intent not cleared")
            evidence["crash"].append({"name": name, "failpoint": failpoint, "commit_child": commit_child, "intent_before_recovery": intent,
                                      "head_before": head_before, "recovery_process": recovery_process, "recovery_result": recovery_result,
                                      "head_after": {"head": head_after["head"], "versions": head_after["versions"]}, "staged_point_check": staged_check})
        head_record = k.head()["head_record"]
        child_state = k.state_of(VERSIONS["child"])
        if head_record.get("parents") != [1, 2] or head_record.get("committed_by") != "recovery":
            problems.append(f"child record wrong: {head_record}")
        if any(child_state[n]["digest"] != digests["child"] for n in NODES):
            problems.append("child ledger digests != oracle")
        evidence["child"] = {"version": VERSIONS["child"], "parents": [1, 2], "committed_by": head_record.get("committed_by"),
                             "points": {n: child_state[n]["point_id"] for n in NODES}, "digests": {n: child_state[n]["digest"] for n in NODES},
                             "head_after": k.head()["head"], "honest_heads": honest_heads()}

        pair = cluster.fork_pair({n: child_state[n]["point_id"] for n in NODES}, "probe-child", run_id)
        try:
            for n in NODES:
                reply = run_cmd(pair[n], {"op": "state"})
                v = reply["value"]
                pr = {"point": child_state[n]["point_id"], "ready_ms": pair[n]["ready_ms"], "state": {x: v.get(x) for x in ("digest", "total", "integrity", "accounts")},
                      "digest_ok": v.get("digest") == digests["child"], "total_ok": v.get("total") == total0,
                      "integrity_ok": v.get("integrity") == "ok",
                      "marker_ok": reply["marker"] == cluster.markers[n] and reply["boot_nonce"] == cluster.nonces[n]}
                evidence["probes"][n] = pr
                if not (pr["digest_ok"] and pr["total_ok"] and pr["integrity_ok"] and pr["marker_ok"]):
                    problems.append(f"child probe {n} failed: {pr}")
        finally:
            for n in NODES:
                cleanup_fork(cluster.client, pair[n])

        state_c = commit_branch("C")
        state_d = commit_branch("D", failpoint="after_publish")
        c_w = read_world("c", {n: state_c[n]["point_id"] for n in NODES})
        d_w = read_world("d", {n: state_d[n]["point_id"] for n in NODES})
        for label, world, key in (("c", c_w, "C"), ("d", d_w, "D")):
            if digest({int(i): [r["balance"], r["tier"]] for i, r in world["rows"].items()}) != digests[key]:
                problems.append(f"{label} image read from V{VERSIONS[key]} forks != oracle")
        merge2 = merge3(images["base"], c_w["rows"], d_w["rows"], columns=COLUMNS, policy=POLICY)
        updates2, expect2 = child_patch(merge2, images["base"])
        bal20 = next((d for d in merge2["decisions"] if d["key"] == "20" and d["column"] == "balance"), {})
        head_before = k.head()["head"]
        res = k.commit(0, {n: {"kind": "patch", "updates": updates2, "expect": expect2} for n in NODES},
                       version=6, expect={n: None for n in NODES}, parents=[VERSIONS["C"], VERSIONS["D"]])
        rejected = res.get("rejected") or {}
        v20 = images["base"]["20"]["balance"]
        if not (merge2["ok"] and bal20.get("kind") == DELTA_COMPOSE and bal20.get("merged") == v20 - WITHDRAW_C - WITHDRAW_D < 0):
            problems.append(f"second merge did not compose an impossible balance: {bal20}")
        if res.get("outcome") != "db-rejected" or "CHECK constraint failed" not in (rejected.get("error") or ""):
            problems.append(f"impossible merge not vetoed by SQLite: {res.get('outcome')} {rejected.get('error')}")
        if rejected.get("digest_after") != digests["v0"] or k.head()["head"] != head_before or q.load_intent() is not None:
            problems.append("rejected merge left a trace: state/head/integrity changed")
        if "6" in k.ledger.load_versions()["versions"]:
            problems.append("version 6 exists after a rejected merge")
        evidence["semantic_conflict"] = {
            "branches": ["C", "D"], "head_before": head_before, "head_after": k.head()["head"],
            "merged_balance_20": bal20.get("merged"),
            "balances_20": {"base": v20, "valid_alone": {"C": v20 - WITHDRAW_C, "D": v20 - WITHDRAW_D}, "composed": v20 - WITHDRAW_C - WITHDRAW_D},
            "decisions": [d for d in merge2["decisions"] if d["kind"] != "unchanged"],
            "commit": {"outcome": res.get("outcome"), "version": 6, "rejected": {x: rejected.get(x) for x in ("node", "error", "digest_after", "total", "integrity", "rejected")},
                       "rollback": res.get("rollback"), "stages": stage_brief(res)},
            "intent_after": q.load_intent(),
        }

        gc = k.gc_orphans()
        evidence["gc"] = {"removed": gc["removed"], "kept": len(gc["kept"]), "errors": gc["errors"]}
        if gc["removed"] or gc["errors"]:
            problems.append(f"orphan staged Points after the run: {gc}")
        evidence["registry"]["byzantine_calls"] = (get_json(byz_url + "/stats", token) or {}).get("calls")
        evidence["controller_public_key"] = (KEYS_DIR / "controller.pub").read_text()
        evidence["signed_records"] = list(q.trace)
        samples = []
        for i, url in enumerate(urls[:3]):
            for key in ("versions", "intent"):
                status, body = q._call(url, "GET", f"/data/{key}")
                if status == 200 and body is not None:
                    samples.append({"replica": f"honest{i + 1}", "secret": replica_secrets[url], "key": key, "term": body["term"], "value": body["value"], "sig": body["sig"], "write_sig": body.get("write_sig")})
        evidence["registry"]["stored_records"] = samples
        evidence["registry"]["final_versions"] = k.ledger.load_versions()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    finally:
        evidence["teardown"] = cluster.teardown()
        try:
            evidence["inventory_after"] = cluster.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        cluster.close()
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
        for path in (KEYS_DIR, CRASH_DIR):
            if path.exists():
                shutil.rmtree(path)
        patch = (evidence.get("merge") or {}).get("patch")
        patch_bytes = len(json.dumps((patch or {}).get("updates"))) * len(NODES)
        pages = (((evidence.get("nodes") or {}).get("a") or {}).get("health") or {}).get("db_pages", 0)
        state_bytes = pages * 4096 * len(NODES)
        evidence["bytes"] = {"sqlite_replica_bytes": state_bytes, "child_patch_bytes": patch_bytes,
                             "ratio": round(patch_bytes / state_bytes, 5) if state_bytes else None}
        evidence["ok"] = not problems
        evidence["problems"] = problems
        out = ROOT / "evidence"
        out.mkdir(parents=True, exist_ok=True)
        out = out / "sqlite_meiosis_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"),
                          "branches": {b: {x: r.get(x) for x in ("version", "outcome", "digests")} for b, r in (evidence.get("branches") or {}).items()},
                          "merge": {"conflicts": len((evidence.get("merge") or {}).get("conflicts") or []), "summary": (evidence.get("merge") or {}).get("summary")},
                          "crash": [{"name": c["name"], "signal": c["commit_child"]["signal"], "outcome": (c["recovery_result"] or {}).get("outcome"), "head": c["head_after"]} for c in evidence.get("crash") or []],
                          "child": evidence.get("child"), "probes": {n: {x: p.get(x) for x in ("digest_ok", "total_ok", "integrity_ok", "marker_ok")} for n, p in (evidence.get("probes") or {}).items()},
                          "semantic_conflict": {x: (evidence.get("semantic_conflict") or {}).get(x) for x in ("outcome",)} if evidence.get("semantic_conflict") else None,
                          "semantic": ((evidence.get("semantic_conflict") or {}).get("commit") or {}),
                          "registry": {"forged": evidence.get("forged_write"), "byzantine_calls": (evidence.get("registry") or {}).get("byzantine_calls")},
                          "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"), "inventory_after": evidence.get("inventory_after")},
                         indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
