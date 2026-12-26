"""Two-node replicated SQLite cluster job with real 2PC primitives.

Each VM holds a full in-memory SQLite replica (`accounts`). `prepare` starts a
real `BEGIN IMMEDIATE`, applies the transfer list inside the open transaction
and leaves it pending; `commit` commits it, `abort` rolls it back, and `state`
reports digest/total only when no transaction is pending.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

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
    return {"conn": conn, "lock": threading.Lock(), "secret": secret, "nonce": secrets.token_hex(8),
            "boot_epoch": time.time(), "gen_ms": 0.0, "pending": None}


def _summary(conn: sqlite3.Connection) -> dict:
    rows = [tuple(r) for r in conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()]
    return {"digest": db_digest(rows), "total": sum(b for _, b in rows), "accounts": len(rows),
            "sqlite_version": sqlite3.sqlite_version}


def info(state: dict) -> dict:
    with state["lock"]:
        s = _summary(state["conn"])
        pages = state["conn"].execute("PRAGMA page_count").fetchone()[0]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"], "accounts": s["accounts"], "total_balance": s["total"],
        "db_pages": pages, "pending": state["pending"],
        "gen_ms": round(state["gen_ms"], 1), "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "prepare":
            if state["pending"] is not None:
                raise RuntimeError(f"transaction already pending: {state['pending']}")
            txns = cmd["txns"]
            out = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                for txn in txns:
                    touched = sorted({int(i) for tr in txn["transfers"] for i in tr[:2]})
                    marks = ",".join("?" for _ in touched)
                    before = {int(i): int(b) for i, b in conn.execute(f"SELECT id, balance FROM accounts WHERE id IN ({marks})", touched).fetchall()}
                    for src, dst, amount in txn["transfers"]:
                        cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (int(amount), int(src), int(amount)))
                        if cur.rowcount != 1:
                            raise RuntimeError(f"debit failed for account {src}")
                        cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (int(amount), int(dst)))
                        if cur.rowcount != 1:
                            raise RuntimeError(f"credit failed for account {dst}")
                    after = {int(i): int(b) for i, b in conn.execute(f"SELECT id, balance FROM accounts WHERE id IN ({marks})", touched).fetchall()}
                    changes = {str(i): [before[i], after[i]] for i in touched if before[i] != after[i]}
                    out.append({"id": txn["id"], "touched": touched, "changes": changes})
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
        if op == "state":
            if state["pending"] is not None:
                raise RuntimeError(f"transaction pending: {state['pending']}")
            return {"op": "state", **_summary(conn), "pending": False}
        raise ValueError(f"unknown op: {op}")
