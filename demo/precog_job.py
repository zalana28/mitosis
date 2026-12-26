"""PRECOG job: a stateful settlement service whose requests are expensive.

A request is a settlement batch: TRANSFERS real SQLite transfers over the
in-memory ledger, committed, followed by an exposure report. Batches are
deterministic in the request id, so an independent oracle can replay any
history of requests.

State that a forked universe inherits: the ledger, the number of batches this
universe has applied (`seq`) and the receipts of the batches it already ran.
`recall` returns the receipt of a batch this universe executed — the evidence
that the future already happened here.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/PRECOG/v1"
ACCOUNTS = 1024
TRANSFERS = 40_000
MAX_AMOUNT = 20
BUCKETS = 32
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def batch_for(req: int) -> list[tuple[int, int, int]]:
    """The deterministic transfer list of request `req` (src, dst, amount)."""
    out = []
    for k in range(TRANSFERS):
        h = hashlib.sha256(f"{SEED}/{int(req)}/{k}".encode()).digest()
        src = int.from_bytes(h[0:2], "big") % (ACCOUNTS - 1) + 1
        dst = int.from_bytes(h[2:4], "big") % (ACCOUNTS - 1) + 1
        if src == dst:
            dst = (dst % (ACCOUNTS - 1)) + 1
        out.append((src, dst, 1 + int.from_bytes(h[4:6], "big") % MAX_AMOUNT))
    return out


def digest(balances: dict[int, int]) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest()


def report(balances: dict[int, int]) -> dict:
    buckets = [sum(balances[i] for i in range(b * (ACCOUNTS // BUCKETS), (b + 1) * (ACCOUNTS // BUCKETS))) for b in range(BUCKETS)]
    payload = ",".join(str(x) for x in buckets)
    return {"buckets": buckets, "sha256": hashlib.sha256(payload.encode()).hexdigest()}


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
            "boot_epoch": time.time(), "gen_ms": (time.perf_counter() - t0) * 1000.0, "seq": 0, "receipts": {}}


def _balances(conn: sqlite3.Connection) -> dict[int, int]:
    return {int(i): int(b) for i, b in conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()}


def _summary(conn: sqlite3.Connection) -> dict:
    balances = _balances(conn)
    return {"digest": digest(balances), "total": sum(balances.values()), "accounts": len(balances),
            "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0], "sqlite_version": sqlite3.sqlite_version}


def info(state: dict) -> dict:
    with state["lock"]:
        s = _summary(state["conn"])
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"], "accounts": s["accounts"], "total_balance": s["total"],
        "seq": state["seq"], "receipts": len(state["receipts"]), "transfers_per_batch": TRANSFERS,
        "gen_ms": round(state["gen_ms"], 1), "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "batch":
            req = int(cmd["req"])
            t0 = time.perf_counter()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for src, dst, amount in batch_for(req):
                    cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (amount, src, amount))
                    if cur.rowcount != 1:
                        raise RuntimeError(f"debit failed for account {src}")
                    cur = conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, dst))
                    if cur.rowcount != 1:
                        raise RuntimeError(f"credit failed for account {dst}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            state["seq"] += 1
            s = _summary(conn)
            receipt = {"req": req, "seq": state["seq"], "digest": s["digest"], "total": s["total"], "report": report(_balances(conn)),
                       "transfers": TRANSFERS, "ms": round((time.perf_counter() - t0) * 1000.0, 3)}
            state["receipts"][req] = receipt
            return {"op": "batch", "receipt": receipt, "seq": state["seq"]}
        if op == "recall":
            req = int(cmd["req"])
            receipt = state["receipts"].get(req)
            return {"op": "recall", "req": req, "found": receipt is not None, "receipt": receipt, "seq": state["seq"]}
        if op == "state":
            return {"op": "state", **_summary(conn), "seq": state["seq"], "receipts": len(state["receipts"])}
        raise ValueError(f"unknown op: {op}")
