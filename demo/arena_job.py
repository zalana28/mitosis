"""SYNGAMY arena job: a 64 MiB state that lives only in VM RAM.

The arena is a flat bytearray of CELLS cells x CELL_BYTES bytes. Every cell has
a deterministic initial value. A transaction rewrites whole cells with
`make_cell(cell, txn)`; the controller recomputes the same deterministic bytes
to build an independent serial oracle.

`SYNGAMY_CELLS` / `SYNGAMY_CELL_BYTES` exist so local unit tests can use a tiny
arena; the lab uses the defaults (16384 x 4096 = 64 MiB).
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time

CELLS = int(os.environ.get("SYNGAMY_CELLS", "16384"))
CELL_BYTES = int(os.environ.get("SYNGAMY_CELL_BYTES", "4096"))
KEY_FILE = os.environ.get("SYNGAMY_KEY_FILE", "/app/arena.key")


def make_cell(cell: int, txn: str) -> bytes:
    """Deterministic cell content for a transaction."""
    tag = hashlib.sha256(f"SYNGAMY/v1/{cell}/{txn}".encode()).digest()
    return (tag * ((CELL_BYTES + len(tag) - 1) // len(tag)))[:CELL_BYTES]


def initial_cell(cell: int) -> bytes:
    return make_cell(cell, "initial")


def cell_hash(cell_bytes: bytes) -> str:
    return hashlib.blake2b(cell_bytes, digest_size=16).hexdigest()


def warm() -> dict:
    t0 = time.perf_counter()
    arena = bytearray(CELLS * CELL_BYTES)
    for i in range(CELLS):
        start = i * CELL_BYTES
        arena[start : start + CELL_BYTES] = initial_cell(i)

    secret = secrets.token_hex(32)
    with open(KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(KEY_FILE)

    return {
        "arena": arena,
        "secret": secret,
        "nonce": secrets.token_hex(8),
        "boot_epoch": time.time(),
        "gen_ms": (time.perf_counter() - t0) * 1000.0,
        "initial_digest": hashlib.sha256(arena).hexdigest(),
    }


def info(state: dict) -> dict:
    arena = state["arena"]
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "data_bytes": len(arena),
        "cells": CELLS,
        "cell_bytes": CELL_BYTES,
        "data_sha256": hashlib.sha256(arena).hexdigest(),
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(KEY_FILE),
    }
