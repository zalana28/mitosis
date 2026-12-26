"""EVOLVE job: the ledger an individual is born into, lives in and is scored on.

One in-memory SQLite ledger per VM. A gene moves `amount` from `src` to `dst` and
pays `fee` to the house (account 0). The database itself is part of the experiment:
`CHECK(balance >= 0)` refuses an impossible mutant, and the application rule "no
account below the solvency floor" refuses an insolvent one. Fitness is the house
balance, read with a real query.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

ACCOUNTS = 1024
FLOOR = 30_000
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 0 if account == 0 else 100_000 + (account * 37) % 1000     # account 0 is the house: it starts empty


def initial_total() -> int:
    return sum(initial_balance(i) for i in range(ACCOUNTS))


def digest(balances: dict) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest()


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
            "boot_epoch": time.time(), "gen_ms": (time.perf_counter() - t0) * 1000.0}


def _balances(conn: sqlite3.Connection) -> dict[int, int]:
    return {int(i): int(b) for i, b in conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()}


def _summary(conn: sqlite3.Connection) -> dict:
    balances = _balances(conn)
    return {
        "digest": digest(balances),
        "house": balances[0],
        "below_floor": sum(1 for i, b in balances.items() if i != 0 and b < FLOOR),
        "min_balance": min(b for i, b in balances.items() if i != 0),
        "total": sum(balances.values()),
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        "sqlite_version": sqlite3.sqlite_version,
    }


def info(state: dict) -> dict:
    with state["lock"]:
        s = _summary(state["conn"])
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"], "accounts": ACCOUNTS, "total_balance": s["total"],
        "floor": FLOOR, "gen_ms": round(state["gen_ms"], 1), "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def close(state: dict) -> None:
    """Close the in-memory ledger. A VM's process exit does this for free; tests end earlier."""
    with state["lock"]:
        state["conn"].close()


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "state":
            return {"op": "state", **_summary(conn)}
        if op == "score":
            balances = _balances(conn)
            return {"op": "score", **_summary(conn), "rows": {str(i): {"balance": b} for i, b in sorted(balances.items())}}
        if op == "read":
            return {"op": "read", "rows": {str(i): {"balance": b} for i, b in sorted(_balances(conn).items())}}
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
            except Exception as exc:  # noqa: BLE001
                conn.execute("ROLLBACK")
                return {"op": "patch", "rejected": True, "error": f"{type(exc).__name__}: {exc}", "applied": 0, **_summary(conn)}
            return {"op": "patch", "rejected": False, "error": None, "applied": len(updates), **_summary(conn)}
        if op == "apply":
            transfers = [[int(src), int(dst), int(amount)] for src, dst, amount in cmd["transfers"]]
            conn.execute("BEGIN IMMEDIATE")
            try:
                for src, dst, amount in transfers:
                    cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (amount, src, amount))
                    if cur.rowcount != 1:
                        conn.execute("ROLLBACK")
                        return {"op": "apply", "rejected": True, "applied": 0,
                                "error": f"IntegrityError: CHECK constraint failed: balance >= 0 (account {src} cannot pay {amount})",
                                **_summary(conn)}
                    conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, dst))
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK")
                return {"op": "apply", "rejected": True, "applied": 0, "error": f"IntegrityError: {exc}", **_summary(conn)}
            return {"op": "apply", "rejected": False, "applied": len(transfers), "error": None, **_summary(conn)}
        raise ValueError(f"unknown op: {op}")
