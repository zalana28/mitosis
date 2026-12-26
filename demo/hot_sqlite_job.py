"""Hot SQLite job: a live in-memory SQLite DB with a background writer thread.

While the warm VM runs, a daemon thread commits real SQLite transactions
(journal row + debit/credit in one BEGIN IMMEDIATE ... COMMIT). A Virtax Point
captured during this workload freezes the open DB *and the running writer
thread*; clones resume both and keep writing independently. `status` checks
PRAGMA integrity_check, journal contiguity, non-negative balances and the
conserved total.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/HOT-SQLITE/v1"
ACCOUNTS = 1024
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def _transfer(txn_id: int) -> tuple[int, int, int]:
    h = hashlib.sha256(f"{SEED}/{txn_id}".encode()).digest()
    src = int.from_bytes(h[0:4], "big") % ACCOUNTS
    dst = int.from_bytes(h[4:8], "big") % ACCOUNTS
    if src == dst:
        dst = (dst + 1) % ACCOUNTS
    amount = 1 + int.from_bytes(h[8:12], "big") % 50
    return src, dst, amount


def _writer_loop(state: dict) -> None:
    conn = state["conn"]
    lock = state["lock"]
    stop = state["stop"]
    while not stop.is_set():
        with lock:
            if stop.is_set():
                break
            txn = state["next_txn"]
            src, dst, amount = _transfer(txn)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("INSERT INTO journal(txn, src, dst, amount) VALUES(?, ?, ?, ?)", (txn, src, dst, amount))
                cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (amount, src, amount))
                if cur.rowcount != 1:
                    raise RuntimeError("debit failed")
                cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, dst))
                if cur.rowcount != 1:
                    raise RuntimeError("credit failed")
                conn.execute("COMMIT")
                state["next_txn"] = txn + 1
                state["committed"] = txn
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
        time.sleep(0.008)


def warm() -> dict:
    t0 = time.perf_counter()
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=MEMORY")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("CREATE TABLE accounts(id INTEGER PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0))")
    conn.execute("CREATE TABLE journal(txn INTEGER PRIMARY KEY, src INTEGER NOT NULL, dst INTEGER NOT NULL, amount INTEGER NOT NULL)")
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany("INSERT INTO accounts(id, balance) VALUES(?, ?)", [(i, initial_balance(i)) for i in range(ACCOUNTS)])
    conn.execute("COMMIT")
    secret = secrets.token_hex(32)
    with open(WARM_KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(WARM_KEY_FILE)
    state = {
        "conn": conn,
        "lock": threading.Lock(),
        "stop": threading.Event(),
        "secret": secret,
        "nonce": secrets.token_hex(8),
        "boot_epoch": time.time(),
        "gen_ms": 0.0,
        "next_txn": 1,
        "committed": 0,
    }
    writer = threading.Thread(target=_writer_loop, args=(state,), daemon=True, name="hot-sqlite-writer")
    state["writer"] = writer
    writer.start()
    state["gen_ms"] = (time.perf_counter() - t0) * 1000.0
    return state


def _status(conn: sqlite3.Connection) -> dict:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    count = conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
    lo = conn.execute("SELECT MIN(txn) FROM journal").fetchone()[0]
    hi = conn.execute("SELECT MAX(txn) FROM journal").fetchone()[0]
    negative = conn.execute("SELECT COUNT(*) FROM accounts WHERE balance < 0").fetchone()[0]
    total = conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
    rows = conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()
    digest = hashlib.sha256("".join(f"{i}:{b}\n" for i, b in rows).encode()).hexdigest()
    return {
        "integrity": integrity,
        "journal_count": count,
        "journal_min": lo,
        "journal_max": hi,
        "contiguous": count == hi and (lo == 1 if count else True),
        "negative_accounts": negative,
        "total": total,
        "accounts": len(rows),
        "digest": digest,
    }


def info(state: dict) -> dict:
    with state["lock"]:
        s = _status(state["conn"])
        pages = state["conn"].execute("PRAGMA page_count").fetchone()[0]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": sqlite3.sqlite_version,
        "accounts": s["accounts"],
        "total_balance": s["total"],
        "journal_count": s["journal_count"],
        "db_pages": pages,
        "writer_alive": state["writer"].is_alive(),
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def solve(state: dict, cmd: dict) -> dict:
    if cmd.get("op") != "status":
        raise ValueError(f"unknown op: {cmd.get('op')}")
    with state["lock"]:
        s = _status(state["conn"])
        s["op"] = "status"
        s["writer_alive"] = state["writer"].is_alive()
        s["next_txn"] = state["next_txn"]
        return s
