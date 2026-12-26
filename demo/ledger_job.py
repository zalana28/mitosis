"""KARYOGAMY ledger job: 4 KiB cells whose first 8 bytes are an unsigned balance."""
from __future__ import annotations
import hashlib, os, secrets, struct, time

CELLS = int(os.environ.get("SYNGAMY_CELLS", "1024"))
CELL_BYTES = int(os.environ.get("SYNGAMY_CELL_BYTES", "4096"))
BASE_BALANCE = int(os.environ.get("LEDGER_BASE_BALANCE", "100000"))
KEY_FILE = os.environ.get("SYNGAMY_KEY_FILE", "/app/arena.key")


def initial_balance(cell: int) -> int:
    return BASE_BALANCE + (cell * 37) % 1000


def initial_cell(cell: int) -> bytes:
    return struct.pack("<Q", initial_balance(cell)) + b"\x00" * (CELL_BYTES - 8)


def make_cell(cell: int, txn: str) -> bytes:
    tag = hashlib.sha256(f"LEDGER/v1/{cell}/{txn}".encode()).digest()
    return (tag * ((CELL_BYTES + len(tag) - 1) // len(tag)))[:CELL_BYTES]


def cell_hash(cell_bytes: bytes) -> str:
    return hashlib.blake2b(cell_bytes, digest_size=16).hexdigest()


def read_balance(cell_bytes: bytes) -> int:
    return struct.unpack_from("<Q", cell_bytes, 0)[0]


def warm() -> dict:
    t0 = time.perf_counter()
    arena = bytearray(CELLS * CELL_BYTES)
    for i in range(CELLS):
        arena[i * CELL_BYTES : (i + 1) * CELL_BYTES] = initial_cell(i)
    secret = secrets.token_hex(32)
    with open(KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(KEY_FILE)
    return {"arena": arena, "secret": secret, "nonce": secrets.token_hex(8), "boot_epoch": time.time(), "gen_ms": (time.perf_counter() - t0) * 1000.0}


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
