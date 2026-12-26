"""SQLite branch-merge job: real in-memory database with apply/patch/state commands.

Warm state is an open SQLite connection (in-memory B-tree). Every operation is
a real SQL transaction with CHECK(balance >= 0); `apply` runs transfer batches,
`patch` applies a compare-and-swap row image for merging branches, and `state`
returns a deterministic digest of the full account table.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/SQLITE-MERGE/v1"
ACCOUNTS = 1024
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def db_digest(rows: list[tuple[int, int]]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(rows)).encode()).hexdigest()


def warm() -> dict:
    t0 = time.perf_counter()
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=MEMORY")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("CREATE TABLE accounts(id INTEGER PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0))")
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany("INSERT INTO accounts(id, balance) VALUES(?, ?)", [(i, initial_balance(i)) for i in range(ACCOUNTS)])
    conn.execute("COMMIT")
    secret = secrets.token_hex(32)
    with open(WARM_KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(WARM_KEY_FILE)
    return {
        "conn": conn,
        "lock": threading.Lock(),
        "secret": secret,
        "nonce": secrets.token_hex(8),
        "boot_epoch": time.time(),
        "gen_ms": (time.perf_counter() - t0) * 1000.0,
    }


def _rows(conn: sqlite3.Connection) -> list[tuple[int, int]]:
    return [tuple(r) for r in conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()]


def _summary(conn: sqlite3.Connection) -> dict:
    rows = _rows(conn)
    return {
        "digest": db_digest(rows),
        "total": sum(b for _, b in rows),
        "accounts": len(rows),
        "sqlite_version": sqlite3.sqlite_version,
    }


def info(state: dict) -> dict:
    conn = state["conn"]
    with state["lock"]:
        s = _summary(conn)
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"],
        "accounts": s["accounts"],
        "total_balance": s["total"],
        "db_pages": pages,
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def _apply_txns(conn: sqlite3.Connection, txns: list[dict]) -> list[dict]:
    out = []
    for txn in txns:
        touched = sorted({int(i) for tr in txn["transfers"] for i in (tr[0], tr[1])})
        marks = ",".join("?" for _ in touched)
        before = {int(i): int(b) for i, b in conn.execute(f"SELECT id, balance FROM accounts WHERE id IN ({marks})", touched).fetchall()}
        conn.execute("BEGIN IMMEDIATE")
        try:
            for src, dst, amount in txn["transfers"]:
                cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (int(amount), int(src), int(amount)))
                if cur.rowcount != 1:
                    raise RuntimeError(f"debit failed for account {src}")
                cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (int(amount), int(dst)))
                if cur.rowcount != 1:
                    raise RuntimeError(f"credit failed for account {dst}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        after = {int(i): int(b) for i, b in conn.execute(f"SELECT id, balance FROM accounts WHERE id IN ({marks})", touched).fetchall()}
        changes = {str(i): [before[i], after[i]] for i in touched if before[i] != after[i]}
        out.append({"id": txn["id"], "touched": touched, "changes": changes})
    return out


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "state":
            return {"op": "state", **_summary(conn)}
        if op == "apply":
            txns = _apply_txns(conn, cmd["txns"])
            return {"op": "apply", "txns": txns, **_summary(conn)}
        if op == "patch":
            updates = {int(k): int(v) for k, v in cmd["updates"].items()}
            expect = {int(k): int(v) for k, v in cmd["expect"].items()}
            conn.execute("BEGIN IMMEDIATE")
            try:
                for account, value in sorted(updates.items()):
                    cur = conn.execute("UPDATE accounts SET balance = ? WHERE id = ? AND balance = ?", (value, account, expect[account]))
                    if cur.rowcount != 1:
                        raise RuntimeError(f"compare-and-swap failed for account {account}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return {"op": "patch", "applied": len(updates), **_summary(conn)}
        raise ValueError(f"unknown op: {op}")
