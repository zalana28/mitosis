"""The MITOSIS demo workload: one warm 128 MiB dataset, many tiny proofs.

`warm()` builds the dataset once inside the warm machine. The dataset exists
only in Python's memory: it is never written to disk. A small random key file
IS written and immediately deleted, to prove that filesystem state does not
travel with a clone the way memory does.

`solve(state, item)` depends on a 4 MiB window of the dataset plus a few
chained 256 KiB windows. The result is a compact hex digest.

The dataset is deterministic (shake_256 of a fixed seed) so an independent
verifier can recompute every answer from scratch without trusting any VM.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time

SEED = b"MITOSIS/v1/warm-dataset"
DATA_BYTES = 128 * 1024 * 1024
WINDOW_BYTES = 4 * 1024 * 1024
TRAIL_BYTES = 256 * 1024
ROUNDS = 8
WARM_KEY_FILE = os.environ.get("MITOSIS_WARM_KEY_FILE", "/app/warm.key")


def dataset_bytes() -> bytes:
    """The whole warm dataset, regenerated from the public seed."""
    return hashlib.shake_256(SEED).digest(DATA_BYTES)


def warm() -> dict:
    t0 = time.perf_counter()
    data = dataset_bytes()
    secret = secrets.token_hex(32)

    # A tiny key file exists for an instant, then is unlinked. It never holds
    # the dataset; that stays in RAM only. Clones prove they inherited the
    # secret through memory, because the file is gone.
    with open(WARM_KEY_FILE, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.unlink(WARM_KEY_FILE)

    return {
        "data": data,
        "secret": secret,
        "nonce": secrets.token_hex(8),
        "boot_epoch": time.time(),
        "gen_ms": (time.perf_counter() - t0) * 1000.0,
        "data_sha256": hashlib.sha256(data).hexdigest(),
    }


def info(state: dict) -> dict:
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "data_bytes": len(state["data"]),
        "data_sha256": state["data_sha256"],
        "gen_ms": round(state["gen_ms"], 1),
        "boot_epoch": round(state["boot_epoch"], 3),
        "warm_key_on_disk": os.path.exists(WARM_KEY_FILE),
    }


def solve(state: dict, item) -> str:
    data = state["data"]
    key = hashlib.sha256(b"MITOSIS:" + str(item).encode()).digest()
    offset = int.from_bytes(key[:4], "big") % (len(data) - WINDOW_BYTES)
    acc = hashlib.blake2b(
        data[offset : offset + WINDOW_BYTES], key=key[:16], digest_size=16
    ).digest()
    for _ in range(ROUNDS):
        acc = hashlib.blake2b(
            acc + data[offset : offset + TRAIL_BYTES], digest_size=16
        ).digest()
    return acc.hex()
