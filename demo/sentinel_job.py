"""SENTINEL job: a stateful service whose requests can crash or corrupt it.

The handler updates three stores in a fixed order — a file on disk, a counter
in memory, then a SQLite transaction — and has no rollback, like a lot of real
services. Three kinds of request break it:

  bomb     the process kills itself after the file and the counter were updated
           but before the database committed (a half-finished write everywhere)
  mint     all three stores are updated consistently, but money is printed
  latent   a misconfigured bulk transfer; everything stays consistent and the
           total is conserved, so only an end-of-day rule ("no account below
           the solvency floor") can see it later

Which request is which is a pure function of the request id, so an oracle can
replay any history. The state file lives on the VM's disk, so it is part of a
Point together with memory and the database.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time

SEED = "MITOSIS/SENTINEL/v1"
ACCOUNTS = 1024
TRANSFERS = 1500
MAX_AMOUNT = 40
FLOOR = 50_000
BOMBS = frozenset({6, 21, 33})
MINTS = frozenset({11, 27})
LATENT = 19
LATENT_TRANSFERS = [[314, 777, 60_000], [120, 121, 300]]
MINT_ACCOUNT, MINT_AMOUNT = 900, 25_000
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")
STATE_FILE = os.environ.get("MITOSIS_STATE_FILE", "/app/ledger-state.json")
CRASH_NOTE = os.environ.get("MITOSIS_CRASH_NOTE", "/app/crash-note.json")
# Tests turn this off: the agent process must really die, the test runner must not.
CRASH_ENABLED = True


def initial_balance(account: int) -> int:
    return 100_000 + (account * 37) % 1000


def initial_total() -> int:
    return sum(initial_balance(i) for i in range(ACCOUNTS))


def kind_for(req: int) -> str:
    req = int(req)
    if req in BOMBS:
        return "bomb"
    if req in MINTS:
        return "mint"
    if req == LATENT:
        return "latent"
    return "transfer"


def transfers_for(req: int) -> list[list[int]]:
    """The database effects of a request as [src, dst, amount] rows (minting is extra)."""
    kind = kind_for(req)
    if kind == "bomb":
        return []
    if kind == "latent":
        return [list(t) for t in LATENT_TRANSFERS]
    out = []
    for k in range(TRANSFERS):
        h = hashlib.sha256(f"{SEED}/{int(req)}/{k}".encode()).digest()
        src = int.from_bytes(h[0:2], "big") % (ACCOUNTS - 1) + 1
        dst = int.from_bytes(h[2:4], "big") % (ACCOUNTS - 1) + 1
        if src == dst:
            dst = (dst % (ACCOUNTS - 1)) + 1
        out.append([src, dst, 1 + int.from_bytes(h[4:6], "big") % MAX_AMOUNT])
    return out


def digest(balances: dict) -> str:
    return hashlib.sha256("".join(f"{i}:{b}\n" for i, b in sorted(balances.items())).encode()).hexdigest()


def _write_state_file(processed: int, total: int) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as handle:
        json.dump({"processed": processed, "total": total}, handle)
        handle.flush()
        os.fsync(handle.fileno())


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
    _write_state_file(0, initial_total())
    return {"conn": conn, "lock": threading.Lock(), "secret": secret, "nonce": secrets.token_hex(8),
            "boot_epoch": time.time(), "gen_ms": (time.perf_counter() - t0) * 1000.0,
            # the committed counter travels with the database; the memory counter does not
            "processed": 0, "mem": {"processed": 0}}


def _balances(conn: sqlite3.Connection) -> dict[int, int]:
    return {int(i): int(b) for i, b in conn.execute("SELECT id, balance FROM accounts ORDER BY id").fetchall()}


def _read_state_file() -> dict | None:
    try:
        with open(STATE_FILE, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:  # noqa: BLE001
        return None


def _summary(state: dict) -> dict:
    balances = _balances(state["conn"])
    total = sum(balances.values())
    on_disk = _read_state_file()
    consistent = bool(on_disk) and on_disk.get("processed") == state["processed"] == state["mem"]["processed"] and on_disk.get("total") == total
    return {
        "digest": digest(balances),
        "total": total,
        "min_balance": min(balances.values()),
        "accounts": len(balances),
        "integrity": state["conn"].execute("PRAGMA integrity_check").fetchone()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "processed": state["processed"],
        "processed_mem": state["mem"]["processed"],
        "file": on_disk,
        "stores_consistent": consistent,
    }


def info(state: dict) -> dict:
    with state["lock"]:
        s = _summary(state)
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "sqlite_version": s["sqlite_version"], "accounts": s["accounts"], "total_balance": s["total"],
        "processed": state["processed"], "stores_consistent": s["stores_consistent"],
        "gen_ms": round(state["gen_ms"], 1), "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def close(state: dict) -> None:
    """Close the in-memory database. A VM's process exit does this for free; tests end earlier."""
    with state["lock"]:
        state["conn"].close()


def solve(state: dict, cmd: dict) -> dict:
    conn = state["conn"]
    op = cmd["op"]
    with state["lock"]:
        if op == "state":
            return {"op": "state", **_summary(state)}
        if op == "read":
            return {"op": "read", "rows": {str(i): {"balance": b} for i, b in sorted(_balances(conn).items())}}
        if op == "apply":
            req = int(cmd["req"])
            kind = kind_for(req)
            # Store 1 (file) and store 2 (memory) are written first and are never rolled back.
            _write_state_file(state["processed"] + 1, sum(_balances(conn).values()))
            state["mem"]["processed"] += 1
            if kind == "bomb":
                if CRASH_ENABLED:
                    with open(CRASH_NOTE, "w", encoding="utf-8") as handle:
                        json.dump({"req": req, "file_processed": state["mem"]["processed"], "db_committed": False}, handle)
                        handle.flush()
                    os._exit(70)
                raise RuntimeError(f"SimulatedCrash: request {req} died between the file and the database")
            conn.execute("BEGIN IMMEDIATE")
            try:
                for src, dst, amount in transfers_for(req):
                    cur = conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?", (amount, src, amount))
                    if cur.rowcount != 1:
                        raise RuntimeError(f"debit failed for account {src}")
                    conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, dst))
                if kind == "mint":
                    conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (MINT_AMOUNT, MINT_ACCOUNT))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            state["processed"] += 1
            _write_state_file(state["processed"], sum(_balances(conn).values()))
            return {"op": "apply", "req": req, "kind": kind, **_summary(state)}
        raise ValueError(f"unknown op: {op}")
