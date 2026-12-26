"""SENTINEL — protect, audit, locate, heal (v20).

Pure functions shared by the live controller and the offline verifier:

  replay         the sequential oracle: balances after a list of requests
  guard_verdict  what the per-request guard decides from a fork's self-report
  bisect         the first bad commit of a monotone history, in log₂ probes
  blame          the row-level difference between two commits

The guard can only check rules someone wrote down in advance (the process
answers, the database passes its own integrity check, the three stores agree,
money is conserved). BISECT is for the rule nobody thought of until later.
"""
from __future__ import annotations

from typing import Any, Callable


def replay(job: Any, requests: list[int], *, skip: tuple[int, ...] | set[int] = frozenset()) -> dict[int, int]:
    """Balances after `requests` are applied in order, without any database.

    A bomb never reaches the database, so it changes nothing here either.
    """
    balances = {i: job.initial_balance(i) for i in range(job.ACCOUNTS)}
    for req in requests:
        if req in skip:
            continue
        for src, dst, amount in job.transfers_for(req):
            balances[src] -= amount
            balances[dst] += amount
        if job.kind_for(req) == "mint":
            balances[job.MINT_ACCOUNT] += job.MINT_AMOUNT
    return balances


def guard_verdict(job: Any, report: dict, *, expected_total: int, expected_processed: int) -> dict:
    """Decide whether a future is healthy enough to become reality."""
    reasons = []
    if report.get("integrity") != "ok":
        reasons.append(f"sqlite integrity: {report.get('integrity')}")
    if not report.get("stores_consistent"):
        reasons.append("file, memory and database disagree")
    if report.get("total") != expected_total:
        reasons.append(f"money not conserved: total {report.get('total')} != {expected_total}")
    counters = (report.get("processed"), report.get("processed_mem"), (report.get("file") or {}).get("processed"))
    if counters != (expected_processed,) * 3:
        reasons.append(f"request counters {counters} != {expected_processed}")
    return {"healthy": not reasons, "reasons": reasons}


def audit_verdict(job: Any, report: dict) -> dict:
    """The end-of-day rule the guard did not know about."""
    reasons = []
    if report.get("min_balance", 0) < job.FLOOR:
        reasons.append(f"account below the solvency floor: {report.get('min_balance')} < {job.FLOOR}")
    if report.get("integrity") != "ok":
        reasons.append(f"sqlite integrity: {report.get('integrity')}")
    return {"passed": not reasons, "reasons": reasons}


def bisect(bad: Callable[[int], bool], last: int) -> dict:
    """Find the first bad commit in commits[0..last]; commit `last` must be bad.

    `bad(k)` is evaluated for monotone histories only: good, good, …, bad, bad.
    Every answer halves the remaining range, so a history of n commits needs
    ⌈log₂(n + 1)⌉ probes instead of up to n.
    """
    if last < 1:
        raise ValueError("bisect needs at least one good and one bad commit")
    lo, hi, probes = 0, last, []
    while lo < hi:
        mid = (lo + hi) // 2
        verdict = bool(bad(mid))
        probes.append({"lo": lo, "hi": hi, "mid": mid, "bad": verdict})
        if verdict:
            hi = mid
        else:
            lo = mid + 1
    return {"probes": probes, "first_bad": lo}


def blame(before: dict, after: dict) -> list[dict]:
    """Rows that differ between two commits, largest absolute change first."""
    rows = []
    for account in sorted(set(before) | set(after)):
        first, second = int(before.get(account, 0)), int(after.get(account, 0))
        if first != second:
            rows.append({"account": int(account), "before": first, "after": second, "delta": second - first})
    rows.sort(key=lambda row: (-abs(row["delta"]), row["account"]))
    return rows
