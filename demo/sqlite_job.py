"""Real SQLite workload inside the warm VM (stdlib sqlite3, in-memory DB).

Each clone inherits an open in-memory SQLite database (B-tree pages in the
Python process heap) through Virtax copy-on-write memory. `solve(item)` runs a
real ACID transaction (`BEGIN IMMEDIATE` ... `COMMIT`) of 8 transfers inside a
disjoint 64-account partition, then returns a deterministic digest of that
partition plus the conserved total. The controller oracle recomputes the same
values from the public partition rule without trusting the VM.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/SQLITE/v1"
ACCOUNTS = 4096
PARTITION = 64
TRANSFERS = 8
MAX_ITEMS = ACCOUNTS // PARTITION  # 64 disjoint partitions
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def transfers_for(item: int) -> list[tuple[int, int, int]]:
    """Deterministic 8 transfers inside item's disjoint 64-account partition."""
    part = int(item) % MAX_ITEMS
    base = part * PARTITION
    out = []
    for k in range(TRANSFERS):
        h = hashlib.sha256(f"{SEED}/transfer/{item}/{k}".encode()).digest()
        src = base + int.from_bytes(h[0:4], "big") % PARTITION
        dst = base + int.from_bytes(h[4:8], "big") % PARTITION
        if src == dst:
            dst = base + ((dst - base + 1) % PARTITION)
        amount = 1 + int.from_bytes(h[8:12], "big") % 500
        out.append((src, dst, amount))
    return out


def partition_digest(rows: list[tuple[int, int]]) -> str:
    payload = "".join(f"{i}:{b}\n" for i, b in sorted(rows)).encode()
    return hashlib.sha256(payload).hexdigest()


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


def info(state: dict) -> dict:
    conn = state["conn"]
    with state["lock"]:
        accounts = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        total = conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": sqlite3.sqlite_version,
        "accounts": accounts,
        "total_balance": total,
        "db_pages": pages,
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def solve(state: dict, item: int) -> dict:
    conn = state["conn"]
    part = int(item) % MAX_ITEMS
    base = part * PARTITION
    with state["lock"]:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for src, dst, amount in transfers_for(item):
                cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (amount, src, amount))
                if cur.rowcount != 1:
                    raise RuntimeError(f"debit constraint failed for account {src}")
                cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, dst))
                if cur.rowcount != 1:
                    raise RuntimeError(f"credit failed for account {dst}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        rows = [tuple(r) for r in conn.execute("SELECT id, balance FROM accounts WHERE id >= ? AND id < ? ORDER BY id", (base, base + PARTITION)).fetchall()]
        total = conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
    return {
        "item": int(item),
        "partition": base,
        "transfers": TRANSFERS,
        "partition_sum": sum(b for _, b in rows),
        "total_sum": total,
        "digest": partition_digest(rows),
    }
