"""SQLite MEIOSIS job: a real in-memory database with two kinds of state.

`accounts(id, balance, tier)`:
  * `balance` is *additive* — a change is a delta, and deltas commute, so two
    branches that both moved the same balance can be composed automatically;
  * `tier` is *opaque* — a status decision. Two different decisions cannot be
    composed; a three-way merge must surface them as a conflict.

That mix is what makes merging a real schema interesting: some conflicts have a
correct automatic answer and some do not.

Commands (through POST /run):
  state                  digest / total / integrity (refuses while a txn is pending)
  read   {ids?}          row images {id: {balance, tier}} (all rows by default)
  prepare {id, txns}     BEGIN IMMEDIATE + apply, left open (cluster 2PC prepare)
  commit | abort         finish the pending transaction
  patch  {updates,expect} compare-and-swap row images: materialises a merged child

Constraints live in SQLite (`balance >= 0`, `tier IN (...)`), so the database is
the final judge of a merge: a patch that is arithmetically fine but semantically
impossible is rejected here and reported as `rejected` with the engine's error.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/SQLITE-MEIOSIS/v1"
ACCOUNTS = 1024
TIERS = ("standard", "gold", "frozen")
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def initial_tier(account: int) -> str:
    return "gold" if account % 7 == 0 else "standard"


def row_digest(rows: dict) -> str:
    """Deterministic digest over {id: [balance, tier]} (or {id: (balance, tier)})."""
    payload = "".join(f"{i}:{rows[i][0]}:{rows[i][1]}\n" for i in sorted(rows))
    return hashlib.sha256(payload.encode()).hexdigest()


def warm() -> dict:
    t0 = time.perf_counter()
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=MEMORY")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute(
        "CREATE TABLE accounts("
        "id INTEGER PRIMARY KEY,"
        "balance INTEGER NOT NULL CHECK(balance >= 0),"
        "tier TEXT NOT NULL CHECK(tier IN ('standard', 'gold', 'frozen')))"
    )
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany(
        "INSERT INTO accounts(id, balance, tier) VALUES(?, ?, ?)",
        [(i, initial_balance(i), initial_tier(i)) for i in range(ACCOUNTS)],
    )
    conn.execute("COMMIT")
    secret = secrets.token_hex(32)
    with open(WARM_KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(WARM_KEY_FILE)
    return {"conn": conn, "lock": threading.Lock(), "secret": secret, "nonce": secrets.token_hex(8),
            "boot_epoch": time.time(), "gen_ms": (time.perf_counter() - t0) * 1000.0, "pending": None}


def _rows(conn: sqlite3.Connection, ids=None) -> dict:
    if ids is None:
        source = conn.execute("SELECT id, balance, tier FROM accounts ORDER BY id").fetchall()
    else:
        wanted = sorted({int(i) for i in ids})
        marks = ",".join("?" for _ in wanted)
        source = conn.execute(f"SELECT id, balance, tier FROM accounts WHERE id IN ({marks}) ORDER BY id", wanted).fetchall()
    return {int(i): [int(b), t] for i, b, t in source}


def _summary(conn: sqlite3.Connection) -> dict:
    rows = _rows(conn)
    return {
        "digest": row_digest(rows),
        "total": sum(b for b, _ in rows.values()),
        "accounts": len(rows),
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        "sqlite_version": sqlite3.sqlite_version,
    }


def info(state: dict) -> dict:
    with state["lock"]:
        s = _summary(state["conn"])
        pages = state["conn"].execute("PRAGMA page_count").fetchone()[0]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"],
        "accounts": s["accounts"],
        "total_balance": s["total"],
        "db_pages": pages,
        "pending": state["pending"],
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def _images(rows: dict) -> dict:
    return {str(i): {"balance": b, "tier": t} for i, (b, t) in sorted(rows.items())}


def _touched(txn: dict) -> list[int]:
    ids = [int(i) for tr in txn.get("transfers", []) for i in tr[:2]]
    ids += [int(i) for i, _ in txn.get("tiers", [])]
    return sorted(set(ids))


def _changes(before: dict, after: dict) -> dict:
    return {str(i): {"balance": [before[i][0], after[i][0]], "tier": [before[i][1], after[i][1]]}
            for i in sorted(before) if before[i] != after[i]}


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "state":
            if state["pending"] is not None:
                raise RuntimeError(f"transaction pending: {state['pending']}")
            return {"op": "state", **_summary(conn), "pending": False}
        if op == "read":
            return {"op": "read", "rows": _images(_rows(conn, cmd.get("ids")))}
        if op == "prepare":
            if state["pending"] is not None:
                raise RuntimeError(f"transaction already pending: {state['pending']}")
            txns = cmd["txns"]
            out = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                for txn in txns:
                    touched = _touched(txn)
                    before = _rows(conn, touched)
                    for src, dst, amount in txn.get("transfers", []):
                        cur = conn.execute(
                            "UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?",
                            (int(amount), int(src), int(amount)),
                        )
                        if cur.rowcount != 1:
                            raise RuntimeError(f"debit failed for account {src}")
                        cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (int(amount), int(dst)))
                        if cur.rowcount != 1:
                            raise RuntimeError(f"credit failed for account {dst}")
                    for account, tier in txn.get("tiers", []):
                        cur = conn.execute("UPDATE accounts SET tier = ? WHERE id = ?", (str(tier), int(account)))
                        if cur.rowcount != 1:
                            raise RuntimeError(f"tier update failed for account {account}")
                    out.append({"id": txn["id"], "touched": touched, "changes": _changes(before, _rows(conn, touched))})
            except Exception:
                conn.execute("ROLLBACK")
                raise
            state["pending"] = cmd.get("id") or [t["id"] for t in txns]
            return {"op": "prepare", "txn": state["pending"], "txns": out, **_summary(conn), "pending": True}
        if op == "commit":
            if state["pending"] is None:
                raise RuntimeError("no pending transaction")
            txn = state["pending"]
            conn.execute("COMMIT")
            state["pending"] = None
            return {"op": "commit", "txn": txn, **_summary(conn), "pending": False}
        if op == "abort":
            txn = state["pending"]
            if txn is not None:
                conn.execute("ROLLBACK")
            state["pending"] = None
            return {"op": "abort", "txn": txn, **_summary(conn), "pending": False}
        if op == "patch":
            updates = {int(k): dict(v) for k, v in cmd["updates"].items()}
            expect = {int(k): dict(v) for k, v in cmd["expect"].items()}
            conn.execute("BEGIN IMMEDIATE")
            try:
                for account in sorted(updates):
                    cols = sorted(updates[account])
                    if cols != sorted(expect[account]):
                        raise ValueError(f"patch {account}: expect must cover the same columns as updates")
                    marks = ", ".join(f"{c} = ?" for c in cols)
                    where = " AND ".join(f"{c} = ?" for c in cols)
                    values = [updates[account][c] for c in cols] + [account] + [expect[account][c] for c in cols]
                    cur = conn.execute(f"UPDATE accounts SET {marks} WHERE id = ? AND {where}", values)
                    if cur.rowcount != 1:
                        raise LookupError(f"compare-and-swap failed for account {account}")
                conn.execute("COMMIT")
            except Exception as exc:
                conn.execute("ROLLBACK")
                return {"op": "patch", "rejected": True, "error": f"{type(exc).__name__}: {exc}",
                        "applied": 0, **_summary(conn), "pending": False}
            return {"op": "patch", "rejected": False, "error": None, "applied": len(updates),
                    **_summary(conn), "pending": False}
        raise ValueError(f"unknown op: {op}")
