"""PRECOG live proof (v19): a stateful service that answers before it is asked.

Two request traces are replayed against the same warm settlement service:

  skewed   bursty, Zipf-like popularity over 12 request types (the realistic case)
  uniform  uniform over 5,000 request ids (the control: an unpredictable stream)

Before every request the controller captures the live service as a Virtax Point,
forks one universe per prediction of an LFU predictor (which has only seen past
requests) and lets each universe execute its predicted batch — real SQLite
transfers. When the request then "arrives":

  hit   the universe that guessed right already holds the answer *and* the
        post-request state: it is promoted to primary, the others are discarded.
  miss  the request runs on the primary; every speculative universe is discarded.

Every step's resulting state is checked against a sequential oracle, so a hit is
indistinguishable from having executed the request in order. No trace, seed or
prediction is chosen after the fact: traces are generated from fixed seeds and
the offline verifier regenerates them and re-derives every prediction.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import virtax  # noqa: E402
import precog_job as job  # noqa: E402
from mitosis import Mitosis  # noqa: E402
from mitosis.client import _ms  # noqa: E402
from mitosis.precog import LFUPredictor, make_trace, stats, trace_sha256  # noqa: E402
from mitosis.sqlite_cluster import cleanup_fork, fork_from_point, labels_for, run_cmd  # noqa: E402

TRACES = {
    "skewed": {"steps": 30, "space": 12, "seed": 20261226},
    "uniform": {"steps": 14, "space": 5000, "seed": 20261226},
}
WINDOW, K = 8, 4
THINK_TIME_MS = [1000, 2000, 3000, 5000]


def oracle(trace: list[int]) -> list[dict]:
    """Sequential replay of the trace without any database."""
    balances = {i: job.initial_balance(i) for i in range(job.ACCOUNTS)}
    out = []
    for req in trace:
        for src, dst, amount in job.batch_for(req):
            balances[src] -= amount
            balances[dst] += amount
        out.append({"digest": job.digest(balances), "report": job.report(balances)["sha256"]})
    return out


def run_trace(m: Mitosis, name: str, trace: list[int], run_id: str, evidence: dict, problems: list[str]) -> dict:
    started = time.perf_counter()
    warm = m.provision_warm(ROOT / "demo" / "precog_job.py", name=f"precog-{name}-warm")
    health = warm["health"]
    total0 = sum(job.initial_balance(i) for i in range(job.ACCOUNTS))
    if health.get("accounts") != job.ACCOUNTS or health.get("total_balance") != total0 or health.get("seq") != 0:
        problems.append(f"{name}: warm health mismatch {health}")
    if health.get("warm_key_on_disk") is not False or health.get("transfers_per_batch") != job.TRANSFERS:
        problems.append(f"{name}: warm metadata bad {health}")
    expected = oracle(trace)
    predictor = LFUPredictor(window=WINDOW, k=K)
    primary = {"machine_id": warm["machine_id"], "address": warm["address"], "fork": None, "client": m.client, "label": "warm"}
    steps: list[dict] = []
    chain = longest = promotions = 0
    try:
        for i, req in enumerate(trace):
            predicted = predictor.predict()
            t_spec = time.perf_counter()
            point = m.client.machine.capture(primary["machine_id"], name=f"precog-{name}-s{i}", labels=labels_for(run_id, "precog-point"), wait=True)
            capture_ms = _ms(time.perf_counter() - t_spec)

            def speculate(pred: int) -> dict:
                wc = virtax.Client()
                fork = fork_from_point(wc, point.id, f"precog-{name}-s{i}-p{pred}", labels_for(run_id, "precog-universe"))
                fork["client"] = wc
                reply = run_cmd(fork, {"op": "batch", "req": pred})
                return {"pred": pred, "fork": fork, "receipt": reply["value"]["receipt"], "ready_ms": fork["ready_ms"],
                        "inherited": reply["marker"] == health.get("memory_marker") and reply["boot_nonce"] == health.get("boot_nonce")}

            with ThreadPoolExecutor(max_workers=max(1, len(predicted))) as pool:
                worlds = list(pool.map(speculate, predicted))
            spec_ms = _ms(time.perf_counter() - t_spec)
            if not all(w["inherited"] for w in worlds):
                problems.append(f"{name} step {i}: a speculative universe did not inherit the warm process")

            # The real request arrives now.
            t0 = time.perf_counter()
            hit_world = next((w for w in worlds if w["pred"] == req and w["receipt"].get("seq") == i + 1), None)
            if hit_world is not None:
                reply = run_cmd(hit_world["fork"], {"op": "recall", "req": req})
                if not reply["value"]["found"] or reply["value"]["receipt"] != hit_world["receipt"]:
                    problems.append(f"{name} step {i}: promoted universe lost its receipt")
            else:
                reply = run_cmd({"address": primary["address"]}, {"op": "batch", "req": req})
            served_ms = _ms(time.perf_counter() - t0)
            receipt = reply["value"]["receipt"]

            old = primary
            if hit_world is not None:
                primary = {"machine_id": hit_world["fork"]["machine_id"], "address": hit_world["fork"]["address"],
                           "fork": hit_world["fork"], "client": hit_world["fork"]["client"], "label": f"universe s{i}"}
            for w in worlds:
                if w is hit_world:
                    continue
                cleanup_fork(w["fork"]["client"], w["fork"])
                w["fork"]["client"].close()
            if hit_world is not None and old["fork"] is not None:
                cleanup_fork(old["client"], old["fork"])
                old["client"].close()

            state = run_cmd({"address": primary["address"]}, {"op": "state"})["value"]
            digest_ok = state.get("digest") == expected[i]["digest"] and receipt.get("digest") == expected[i]["digest"]
            report_ok = (receipt.get("report") or {}).get("sha256") == expected[i]["report"]
            seq_ok = state.get("seq") == i + 1 and receipt.get("seq") == i + 1
            inherited = state.get("total") == total0 and state.get("integrity") == "ok"
            if not (digest_ok and report_ok and seq_ok and inherited):
                problems.append(f"{name} step {i}: state after request != sequential oracle")
            chain = chain + 1 if hit_world is not None else 0
            longest = max(longest, chain)
            promotions += 1 if hit_world is not None else 0
            steps.append({
                "step": i, "req": req, "predicted": predicted, "hit": hit_world is not None,
                "served_ms": served_ms, "batch_ms": receipt.get("ms"), "spec_ms": spec_ms, "capture_ms": capture_ms,
                "ready_ms": [w["ready_ms"] for w in worlds], "discarded": len(worlds) - (1 if hit_world is not None else 0),
                "primary": primary["label"], "chain": chain,
                "digest": state.get("digest"), "digest_ok": digest_ok, "report_ok": report_ok, "seq": state.get("seq"), "seq_ok": seq_ok,
                "total": state.get("total"), "integrity": state.get("integrity"),
            })
            predictor.observe(req)
    finally:
        try:
            evidence["teardown"] = m.teardown()
        except Exception as exc:  # noqa: BLE001
            evidence["teardown"] = {"errors": [f"{type(exc).__name__}: {exc}"]}
        try:
            evidence["inventory_after"] = m.inventory()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"inventory failed: {exc}")

    hits = [s for s in steps if s["hit"]]
    misses = [s for s in steps if not s["hit"]]
    hit_lat, miss_lat = [s["served_ms"] for s in hits], [s["served_ms"] for s in misses]
    batch_ms = [s["batch_ms"] for s in steps if s.get("batch_ms") is not None]
    median_batch = stats(batch_ms)["median"] if batch_ms else None
    summary = {
        "steps": len(steps), "hits": len(hits), "misses": len(misses), "hit_rate": round(len(hits) / len(steps), 4) if steps else None,
        "served_ms_on_hit": stats(hit_lat), "served_ms_on_miss": stats(miss_lat), "batch_execution_ms": stats(batch_ms),
        "speculation_ms": stats([s["spec_ms"] for s in steps]),
        "ready_within_ms": {str(th): sum(1 for s in steps if s["spec_ms"] <= th) for th in THINK_TIME_MS},
        "longest_promoted_chain": longest, "universes_promoted": promotions,
        "universes_discarded": sum(s["discarded"] for s in steps),
        "baseline_served_ms_if_nothing_predicted": round(sum(s["batch_ms"] or 0 for s in steps), 2),
        "actual_served_ms": round(sum(s["served_ms"] for s in steps), 2),
        "time_in_future_ms": round(sum(s["spec_ms"] for s in steps), 2),
        "median_batch_ms": median_batch,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }
    return {"warm": {k: warm[k] for k in ("machine_id", "address", "boot_ms")} | {"health": health},
            "predictor": {"kind": "LFU over the recent past", "window": WINDOW, "k": K, "sees_future": False},
            "trace_sha256": trace_sha256(trace), "oracle": expected, "steps": steps, "summary": summary}


def main() -> int:
    started = time.perf_counter()
    run_id = secrets.token_hex(4)
    problems: list[str] = []
    traces = {name: make_trace(name, cfg["steps"], cfg["seed"], cfg["space"]) for name, cfg in TRACES.items()}
    evidence: dict = {
        "kind": "precog_demo",
        "started_unix": time.time(),
        "state": {"engine": "in-memory SQLite settlement service", "accounts": job.ACCOUNTS, "transfers_per_batch": job.TRANSFERS,
                  "initial_total": sum(job.initial_balance(i) for i in range(job.ACCOUNTS)),
                  "traces": {name: {"steps": len(t), "space": TRACES[name]["space"], "seed": TRACES[name]["seed"],
                                    "sha256": trace_sha256(t), "requests": t} for name, t in traces.items()}},
        "runs": {},
    }
    m = Mitosis(name="precog")
    try:
        evidence["state"]["sqlite_version"] = None
        for name, trace in traces.items():
            evidence["runs"][name] = run_trace(m, name, trace, run_id, evidence, problems)
        evidence["state"]["sqlite_version"] = evidence["runs"]["skewed"]["warm"]["health"].get("sqlite_version")
        skewed = evidence["runs"]["skewed"]["summary"]
        uniform = evidence["runs"]["uniform"]["summary"]
        if skewed["steps"] != 30 or uniform["steps"] != 14:
            problems.append("trace lengths wrong")
        if uniform["hit_rate"] or skewed["hit_rate"] is None:
            problems.append("hit rates inconsistent with the experiment design")
        evidence["ok"] = not problems
        evidence["problems"] = problems
        evidence["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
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
        out = ROOT / "evidence"
        out.mkdir(parents=True, exist_ok=True)
        out = out / "precog_demo.json"
        out.write_text(json.dumps(evidence, indent=2) + "\n")
        brief = lambda run: {k: run["summary"][k] for k in ("steps", "hits", "hit_rate", "served_ms_on_hit", "served_ms_on_miss", "batch_execution_ms", "longest_promoted_chain", "universes_discarded", "ready_within_ms", "baseline_served_ms_if_nothing_predicted", "actual_served_ms", "time_in_future_ms")}  # noqa: E731
        print(json.dumps({"ok": evidence.get("ok"), "problems": evidence.get("problems"),
                          "skewed": brief(evidence["runs"]["skewed"]), "uniform": brief(evidence["runs"]["uniform"]),
                          "elapsed_ms": evidence.get("elapsed_ms"), "teardown": evidence.get("teardown"),
                          "inventory_after": evidence.get("inventory_after")}, indent=2), flush=True)
    return 0 if evidence.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
