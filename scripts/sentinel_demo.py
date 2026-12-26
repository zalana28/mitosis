"""SENTINEL live proof (v20): transactions for a service that has none — then self-healing.

The service (demo/sentinel_job.py) writes to three stores in a fixed order and
cannot roll back. Three kinds of request break it: a bomb kills the process
half-way through a write, a mint prints money consistently in all three stores,
and a latent bulk transfer drains one account below the solvency floor while
everything stays consistent and conserved.

Act I — GUARD. Before reality runs a request, MITOSIS captures it as a Virtax
Point and runs the request in one forked universe. The future is promoted only
if it answers, passes SQLite's own integrity check, the three stores agree and
money is conserved; otherwise the universe is destroyed and reality is left
exactly as it was. No rollback anywhere: a failed write only ever happened in a
machine that no longer exists.

Act II — AUDIT, BISECT, BLAME, HEAL. Every promotion leaves a Point, so the
service has a commit history. An end-of-day rule the guard did not know about
finds a violation at HEAD. BISECT forks the middle commit and halves the range
each time (log₂ probes), BLAME is the row difference between the last good and
the first bad commit, and HEAL forks the last good commit and replays the
history without the culprit.

Act III — CONTROL. The same trace against the same service without MITOSIS.

The offline verifier replays every oracle from scratch and re-derives the
bisect, so nothing here is taken on trust.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import sentinel_job as job  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms, _post_json  # noqa: E402
from mitosis.precog import stats  # noqa: E402
from mitosis.sentinel import audit_verdict, bisect, blame, guard_verdict, replay  # noqa: E402
from mitosis.sqlite_cluster import fork_from_point, labels_for  # noqa: E402

TRACE = list(range(1, 41))
ASK_TIMEOUT = 45.0


def oracle_digest(requests: list[int], *, skip: tuple[int, ...] = ()) -> str:
    return job.digest(replay(job, requests, skip=skip))


def ask(address: str, cmd: dict, timeout: float = ASK_TIMEOUT) -> dict:
    """Send one command to an agent and never raise: a dead future is a verdict, not a crash."""
    t = time.perf_counter()
    try:
        resp = _post_json(address, 8000, "/run", {"work": [{"index": 0, "item": cmd}]}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - the process died, the machine exited, or the socket closed
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "ms": _ms(time.perf_counter() - t)}
    value = resp["results"][0]["value"]
    if isinstance(value, dict) and value.get("error"):
        return {"ok": False, "error": str(value["error"]), "ms": _ms(time.perf_counter() - t)}
    return {"ok": True, "value": value, "ms": _ms(time.perf_counter() - t),
            "marker": resp.get("marker"), "boot_nonce": resp.get("boot_nonce")}


def phase_of(client, machine_id: str) -> str:
    try:
        for machine in client.machine.list(labels={"app": "mitosis"}):
            if machine.id == machine_id:
                return str(machine.phase)
        return "gone"
    except Exception as exc:  # noqa: BLE001
        return f"unknown: {type(exc).__name__}: {exc}"


def drop(client, fork: dict | None) -> dict:
    """Destroy a universe whether or not its process is still alive."""
    if fork is None:
        return {"phase_before": None, "errors": []}
    t = time.perf_counter()
    phase = phase_of(client, fork["machine_id"])
    errors: list[str] = []
    if phase == "running":
        try:
            client.machine.stop(fork["machine_id"], force=True, wait=True)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"stop: {exc}")
    if phase != "gone":
        try:
            client.machine.remove(fork["machine_id"], disks="all")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"remove: {exc}")
    try:
        client.network.remove(fork["network"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"network: {exc}")
    return {"phase_before": phase, "errors": errors, "ms": _ms(time.perf_counter() - t)}


def capture(m: Mitosis, machine_id: str, name: str, run_id: str) -> dict:
    t = time.perf_counter()
    point = m.client.machine.capture(machine_id, name=name, labels=labels_for(run_id, "sentinel-commit"), wait=True)
    return {"point": point.id, "capture_ms": _ms(time.perf_counter() - t)}


def read_commit(m: Mitosis, point_id: str, name: str, run_id: str, cmd: dict) -> tuple[dict | None, dict]:
    """Fork one commit, ask it something, destroy it."""
    fork = fork_from_point(m.client, point_id, name, labels_for(run_id, "sentinel-probe"))
    try:
        reply = ask(fork["address"], cmd)
    finally:
        gone = drop(m.client, fork)
    if not reply["ok"]:
        return None, {"ready_ms": fork["ready_ms"], "error": reply["error"], "cleanup": gone}
    return reply["value"], {"ready_ms": fork["ready_ms"], "ms": reply["ms"], "cleanup": gone}


def guarded_run(m: Mitosis, run_id: str, problems: list[str]) -> dict:
    started = time.perf_counter()
    warm = m.provision_warm(ROOT / "demo" / "sentinel_job.py", name="sentinel-primary")
    health = warm["health"]
    total0 = job.initial_total()
    if health.get("accounts") != job.ACCOUNTS or health.get("total_balance") != total0 or health.get("processed") != 0:
        problems.append(f"warm health mismatch {health}")
    if health.get("warm_key_on_disk") is not False or not health.get("stores_consistent"):
        problems.append(f"warm metadata bad {health}")
    primary = {"machine_id": warm["machine_id"], "address": warm["address"], "label": "warm"}
    steps: list[dict] = []
    commits: list[dict] = []
    promoted: list[int] = []
    inherited_all = True
    for i, req in enumerate(TRACE):
        kind = job.kind_for(req)
        t_step = time.perf_counter()
        before = ask(primary["address"], {"op": "state"})
        if not before["ok"]:
            problems.append(f"step {i}: reality does not answer: {before['error']}")
            break
        before = before["value"]
        # A commit is captured the first time reality reaches a new state; after a discarded
        # request reality is unchanged, so the previous Point is still its exact image.
        if len(commits) == len(promoted):
            cap = capture(m, primary["machine_id"], f"sentinel-c{len(promoted)}", run_id)
            commits.append({"after": len(promoted), "point": cap["point"], "capture_ms": cap["capture_ms"], "digest": before["digest"]})
        point_id = commits[-1]["point"]
        fork = fork_from_point(m.client, point_id, f"sentinel-g{i}", labels_for(run_id, "sentinel-universe"))
        inherited = fork["health"].get("memory_marker") == health.get("memory_marker") and fork["health"].get("boot_nonce") == health.get("boot_nonce")
        inherited_all = inherited_all and inherited
        rec: dict = {"step": i, "req": req, "kind": kind, "commit": len(promoted), "point": point_id,
                     "ready_ms": fork["ready_ms"], "inherited": inherited}
        reply = ask(fork["address"], {"op": "apply", "req": req})
        rec["future_ms"] = reply["ms"]
        if not reply["ok"]:
            still_there = ask(fork["address"], {"op": "state"}, timeout=10.0)
            rec.update(outcome="discarded", why="crashed", error=reply["error"], future_answers_after=still_there["ok"])
        else:
            report = reply["value"]
            verdict = guard_verdict(job, report, expected_total=total0, expected_processed=len(promoted) + 1)
            rec["future"] = {k: report.get(k) for k in ("digest", "total", "min_balance", "stores_consistent", "integrity", "processed")}
            if verdict["healthy"]:
                promoted.append(req)
                old, primary = primary, {**fork, "label": f"universe {i}"}
                rec.update(outcome="promoted", verdict=verdict)
                if old["label"] != "warm":
                    rec["superseded"] = drop(m.client, old)
                fork = None
            else:
                rec.update(outcome="discarded", why="corrupt", verdict=verdict)
        if fork is not None:
            rec["destroyed"] = drop(m.client, fork)
        after = ask(primary["address"], {"op": "state"})["value"]
        expected = oracle_digest(promoted)
        rec["reality"] = {k: after.get(k) for k in ("digest", "total", "min_balance", "stores_consistent", "integrity", "processed")}
        rec["digest_ok"] = after["digest"] == expected
        rec["guard_ms"] = _ms(time.perf_counter() - t_step)
        if not rec["digest_ok"]:
            problems.append(f"step {i}: reality != sequential oracle")
        if rec["outcome"] == "discarded":
            rec["reality_untouched"] = after["digest"] == before["digest"]
            if not rec["reality_untouched"]:
                problems.append(f"step {i}: a discarded request changed reality")
        steps.append(rec)
    if len(commits) == len(promoted):
        head = capture(m, primary["machine_id"], f"sentinel-c{len(promoted)}", run_id)
        commits.append({"after": len(promoted), "point": head["point"], "capture_ms": head["capture_ms"], "digest": steps[-1]["reality"]["digest"] if steps else None})
    if not inherited_all:
        problems.append("a universe did not inherit the warm process")
    crashed = [s for s in steps if s.get("why") == "crashed"]
    corrupt = [s for s in steps if s.get("why") == "corrupt"]
    got = [s["req"] for s in crashed]
    if got != sorted(job.BOMBS):
        problems.append(f"bombs not exactly the crashed futures: {got}")
    if [s["req"] for s in corrupt] != sorted(job.MINTS):
        problems.append(f"mints not exactly the corrupt futures: {corrupt}")
    if promoted != [r for r in TRACE if r not in job.BOMBS and r not in job.MINTS]:
        problems.append("promoted requests are not the healthy remainder of the trace")
    return {
        "warm": {k: warm[k] for k in ("machine_id", "address", "boot_ms")} | {"health": health},
        "steps": steps, "commits": commits, "promoted": promoted, "final_primary": primary["label"],
        "summary": {
            "requests": len(steps), "promoted": len(promoted),
            "discarded_crashed": len(crashed), "discarded_corrupt": len(corrupt),
            "commits": len(commits),
            "guard_ms": stats([s["guard_ms"] for s in steps]),
            "future_ms": stats([s["future_ms"] for s in steps]),
            "ready_ms": stats([s["ready_ms"] for s in steps]),
            "reality_equals_oracle": all(s["digest_ok"] for s in steps),
            "discards_left_reality_untouched": all(s.get("reality_untouched") for s in steps if s["outcome"] == "discarded"),
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        },
    }


def main() -> int:
    started = time.perf_counter()
    run_id = secrets.token_hex(4)
    problems: list[str] = []
    total0 = job.initial_total()
    evidence: dict = {
        "kind": "sentinel_demo", "version": 20, "started_unix": time.time(),
        "state": {
            "engine": "in-memory SQLite settlement service with a state file on disk and a counter in RAM",
            "accounts": job.ACCOUNTS, "transfers_per_request": job.TRANSFERS, "initial_total": total0, "floor": job.FLOOR,
            "trace": TRACE,
            "kinds": {r: job.kind_for(r) for r in TRACE},
            "guard_checks": ["the future answers", "PRAGMA integrity_check = ok", "file, memory and database agree",
                             "money is conserved", "exactly one request was processed"],
            "audit_rule_added_later": f"no account below {job.FLOOR} at close of day",
        },
    }
    m = Mitosis(name="sentinel")
    try:
        guard = guarded_run(m, run_id, problems)
        evidence["guard"] = guard
        promoted, commits = guard["promoted"], guard["commits"]

        # ---- Act II: audit at HEAD, bisect, blame, heal -------------------------------
        head_point = commits[-1]["point"]
        t_audit = time.perf_counter()
        report, meta = read_commit(m, head_point, "sentinel-audit", run_id, {"op": "state"})
        audit = {"commit": len(commits) - 1, "point": head_point, "probe_ms": _ms(time.perf_counter() - t_audit), **meta}
        if report is None:
            problems.append(f"audit could not read HEAD: {meta.get('error')}")
            evidence["audit"] = audit
            raise RuntimeError("audit failed")
        audit.update({k: report.get(k) for k in ("digest", "total", "min_balance", "stores_consistent", "integrity", "processed")},
                     **audit_verdict(job, report))
        evidence["audit"] = audit
        if audit["passed"]:
            problems.append("audit did not find the latent violation")

        reports: list[dict] = []

        def probe(k: int) -> bool:
            rep, meta = read_commit(m, commits[k]["point"], f"sentinel-bisect-c{k}", run_id, {"op": "state"})
            if rep is None:
                problems.append(f"bisect probe {k} failed: {meta.get('error')}")
                reports.append({"commit": k, **meta, "min_balance": None, "digest": None, "oracle_ok": False})
                return False
            reports.append({"commit": k, **meta, "min_balance": rep["min_balance"], "digest": rep["digest"],
                            "oracle_ok": rep["digest"] == oracle_digest(promoted[:k])})
            return rep["min_balance"] < job.FLOOR

        t_bisect = time.perf_counter()
        found = bisect(probe, len(commits) - 1)
        culprit = promoted[found["first_bad"] - 1]  # commit k is the state after k promotions; commit 0 is the initial state
        evidence["bisect"] = {
            **found, "probes_detail": reports, "culprit": culprit, "kind": job.kind_for(culprit),
            "commits": len(commits), "linear_scan_would_need_up_to": len(commits) - 2,
            "probe_ms": _ms(time.perf_counter() - t_bisect),
        }
        if culprit != job.LATENT or not all(r["oracle_ok"] for r in reports):
            problems.append("bisect did not land on the latent request through commits equal to the oracle")

        k = found["first_bad"]
        rows: dict[int, dict] = {}
        t_blame = time.perf_counter()
        for name, commit in (("good", k - 1), ("bad", k)):
            rep, meta = read_commit(m, commits[commit]["point"], f"sentinel-blame-{name}", run_id, {"op": "read"})
            if rep is None:
                problems.append(f"blame could not read commit {commit}: {meta.get('error')}")
                rows[name] = {}
            else:
                rows[name] = {int(a): r["balance"] for a, r in rep["rows"].items()}
        changed = blame(rows["good"], rows["bad"])
        oracle_rows = blame(replay(job, promoted[: k - 1]), replay(job, promoted[:k]))
        evidence["blame"] = {
            "culprit": culprit, "from_commit": k - 1, "to_commit": k, "rows_changed": len(changed), "rows": changed,
            "largest": changed[0] if changed else None, "probe_ms": _ms(time.perf_counter() - t_blame),
            "matches_oracle": changed == oracle_rows,
        }
        if not evidence["blame"]["matches_oracle"]:
            problems.append("blame rows differ from the oracle")

        t_heal = time.perf_counter()
        healed = fork_from_point(m.client, commits[k - 1]["point"], "sentinel-healed", labels_for(run_id, "sentinel-healed"))
        replayed = list(promoted[k:])  # everything that came after the culprit
        heal_ok = True
        for r in replayed:
            reply = ask(healed["address"], {"op": "apply", "req": r})
            heal_ok = heal_ok and reply["ok"]
        final = ask(healed["address"], {"op": "state"})["value"] if heal_ok else {}
        heal_point = capture(m, healed["machine_id"], "sentinel-healed-head", run_id) if heal_ok else None
        expected_final = replay(job, promoted, skip=(culprit,))
        evidence["heal"] = {
            "from_commit": k - 1, "skipped": culprit, "replayed": replayed, "ready_ms": healed["ready_ms"],
            "state": {x: final.get(x) for x in ("digest", "total", "min_balance", "stores_consistent", "integrity", "processed")},
            "point": heal_point["point"] if heal_point else None, "heal_ms": _ms(time.perf_counter() - t_heal),
            "passes_audit": audit_verdict(job, final)["passed"],
            "equals_oracle": final.get("digest") == job.digest(expected_final) and final.get("min_balance") == min(expected_final.values()),
        }
        if not (evidence["heal"]["equals_oracle"] and evidence["heal"]["passes_audit"]):
            problems.append("healed history does not equal the oracle without the culprit")
        gone = drop(m.client, healed)
        if gone["errors"]:
            problems.append(f"healed universe cleanup: {gone['errors']}")

        # ---- Act III: the same service without MITOSIS --------------------------------
        t_control = time.perf_counter()
        control = m.provision_warm(ROOT / "demo" / "sentinel_job.py", name="sentinel-control")
        c0 = capture(m, control["machine_id"], "sentinel-control-c0", run_id)
        survived: list[int] = []
        died = None
        for req in TRACE:
            reply = ask(control["address"], {"op": "apply", "req": req})
            if not reply["ok"]:
                died = {"request": req, "kind": job.kind_for(req), "requests_survived": len(survived),
                        "error": reply["error"], "phase_after": phase_of(m.client, control["machine_id"]),
                        "state_after": ask(control["address"], {"op": "state"}, timeout=10.0)["ok"]}
                break
            survived.append(req)
        quiet = fork_from_point(m.client, c0["point"], "sentinel-control-quiet", labels_for(run_id, "sentinel-control"))
        for req in TRACE:
            if req in job.BOMBS:
                continue
            ask(quiet["address"], {"op": "apply", "req": req})
        quiet_state = ask(quiet["address"], {"op": "state"})["value"]
        quiet_report = {x: quiet_state.get(x) for x in ("digest", "total", "min_balance", "stores_consistent", "integrity", "processed")}
        quiet_report.update({
            "requests_applied": len([r for r in TRACE if r not in job.BOMBS]),
            "minted": quiet_state.get("total", 0) - total0,
            "guard_verdict": guard_verdict(job, quiet_state, expected_total=total0, expected_processed=quiet_state.get("processed")),
            "audit": audit_verdict(job, quiet_state),
        })
        quiet_report["equals_oracle"] = quiet_state.get("digest") == oracle_digest([r for r in TRACE if r not in job.BOMBS])
        evidence["control"] = {
            "warm": {k: control[k] for k in ("machine_id", "address", "boot_ms")},
            "as_deployed": died or {"died": False, "requests_survived": len(survived)},
            "if_crashes_were_patched_out": quiet_report, "probe_ms": _ms(time.perf_counter() - t_control),
        }
        if died is None or died["request"] != min(job.BOMBS) or not quiet_report["equals_oracle"]:
            problems.append("control run does not show the unguarded failures")
        evidence["control"]["cleanup"] = drop(m.client, quiet)
        evidence["ok"] = not problems
        evidence["problems"] = problems
    except Exception as exc:  # noqa: BLE001 - the evidence must still be written and the lab cleaned
        problems.append(f"{type(exc).__name__}: {exc}")
        evidence["ok"] = False
        evidence["problems"] = problems
    finally:
        try:
            evidence["teardown"] = m.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        if evidence["teardown"].get("errors"):
            problems.append(f"teardown: {evidence['teardown']['errors']}")
        try:
            evidence["inventory_after"] = m.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")
        m.close()
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        out = ROOT / "evidence"
        out.mkdir(parents=True, exist_ok=True)
        (out / "sentinel_demo.json").write_text(json.dumps(evidence, indent=2) + "\n")
        g = evidence.get("guard", {}).get("summary", {})
        print(json.dumps({
            "ok": evidence.get("ok"), "problems": evidence.get("problems"),
            "guard": {k: g.get(k) for k in ("requests", "promoted", "discarded_crashed", "discarded_corrupt", "commits", "guard_ms", "ready_ms", "reality_equals_oracle", "discards_left_reality_untouched")},
            "audit": evidence.get("audit", {}).get("reasons"),
            "bisect": {k: evidence.get("bisect", {}).get(k) for k in ("culprit", "commits", "linear_scan_would_need_up_to")} | {"probes": len(evidence.get("bisect", {}).get("probes", []))},
            "blame": evidence.get("blame", {}).get("largest"),
            "heal": {k: evidence.get("heal", {}).get(k) for k in ("skipped", "state", "equals_oracle", "passes_audit", "heal_ms")},
            "control": {"as_deployed": evidence.get("control", {}).get("as_deployed"),
                        "if_crashes_were_patched_out": evidence.get("control", {}).get("if_crashes_were_patched_out")},
            "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"), "inventory_after": evidence.get("inventory_after"),
        }, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
