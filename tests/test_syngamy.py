"""Unit tests for SYNGAMY (arena job + dirty-diff/patch agent), no Virtax needed.

Uses a tiny arena via SYNGAMY_CELLS / SYNGAMY_CELL_BYTES so the whole test is
local and fast. Mirrors the DoD of the lab: diff only touched cells, verify
hashes, patch into memory, next diff is relative to the patched base.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Tiny arena for this test process (arena_job reads these at import).
os.environ.setdefault("SYNGAMY_CELLS", "64")
os.environ.setdefault("SYNGAMY_CELL_BYTES", "256")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import arena_job as job  # noqa: E402
from mitosis.client import wait_health  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def post_json(port: int, path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as reply:
        return json.loads(reply.read().decode())


class ArenaJobTest(unittest.TestCase):
    def test_cells_are_deterministic_and_txn_specific(self) -> None:
        self.assertEqual(len(job.initial_cell(7)), job.CELL_BYTES)
        self.assertEqual(job.initial_cell(7), job.initial_cell(7))
        self.assertNotEqual(job.initial_cell(7), job.initial_cell(8))
        self.assertNotEqual(job.make_cell(7, "tx-0"), job.make_cell(7, "tx-1"))
        self.assertEqual(job.make_cell(7, "tx-0"), job.make_cell(7, "tx-0"))

    def test_warm_builds_arena_and_removes_key(self) -> None:
        original = job.KEY_FILE
        with tempfile.TemporaryDirectory() as tmp:
            job.KEY_FILE = str(Path(tmp) / "arena.key")
            try:
                state = job.warm()
                info = job.info(state)
                self.assertEqual(len(state["arena"]), job.CELLS * job.CELL_BYTES)
                self.assertEqual(info["data_bytes"], job.CELLS * job.CELL_BYTES)
                self.assertEqual(info["memory_marker"], hashlib.sha256(state["secret"].encode()).hexdigest()[:16])
                self.assertFalse(info["warm_key_on_disk"])
                self.assertFalse(Path(job.KEY_FILE).exists())
            finally:
                job.KEY_FILE = original


class AgentDiffPatchTest(unittest.TestCase):
    def test_apply_diff_and_patch_roundtrip(self) -> None:
        port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                **os.environ,
                "SYNGAMY_CELLS": "64",
                "SYNGAMY_CELL_BYTES": "256",
                "SYNGAMY_KEY_FILE": str(Path(tmp) / "arena.key"),
            }
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "src" / "mitosis" / "syngamy_agent.py"), "--port", str(port), "--job", str(ROOT / "demo" / "arena_job.py")],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                health = wait_health("127.0.0.1", port, timeout=15)
                self.assertTrue(health["ok"])
                self.assertEqual(health["cells"], 64)
                self.assertEqual(health["cell_bytes"], 256)
                self.assertEqual(health["data_bytes"], 64 * 256)
                initial_read = post_json(port, "/read", {"cells": [3, 5]})
                self.assertEqual([c["cell"] for c in initial_read["cells"]], [3, 5])
                self.assertEqual(initial_read["cells"][0]["hash"], job.cell_hash(job.initial_cell(3)))

                # tx-0 writes cells 3 and 5; diff must contain exactly those.
                first = post_json(port, "/apply", {"txn": "tx-0", "cells": [3, 5], "reads": [3]})
                self.assertEqual(sorted(first["changed_cells"]), [3, 5])
                self.assertEqual([r["cell"] for r in first["reads"]], [3])
                self.assertEqual(first["reads"][0]["hash"], job.cell_hash(job.initial_cell(3)))
                self.assertEqual(first["unexpected_changed"], [])
                self.assertEqual(first["missing_changed"], [])
                self.assertEqual(first["bytes_sent"], 2 * len(first["changed"][0]["data"]))
                for patch in first["changed"]:
                    data = __import__("base64").b64decode(patch["data"])
                    self.assertEqual(len(data), 256)
                    self.assertEqual(job.cell_hash(data), patch["hash"])
                    self.assertEqual(patch["offset"], patch["cell"] * 256)

                # Patch those cells in place; digest must match first digest_after.
                patched = post_json(port, "/patch", {"patches": first["changed"]})
                self.assertEqual(patched["applied"], 2)
                self.assertEqual(patched["rejected"], [])
                self.assertEqual(patched["digest_after"], first["digest_after"])

                # Base hashes were updated: re-applying tx-0 is a no-op diff;
                # tx-1 on cell 3 reports exactly cell 3 (relative to patched base).
                repeat = post_json(port, "/apply", {"txn": "tx-0", "cells": [3, 5]})
                self.assertEqual(repeat["changed_cells"], [])
                second = post_json(port, "/apply", {"txn": "tx-1", "cells": [3]})
                self.assertEqual(second["changed_cells"], [3])
                self.assertEqual(second["unexpected_changed"], [])
                patched2 = post_json(port, "/patch", {"patches": second["changed"]})
                self.assertEqual(patched2["applied"], 1)
                self.assertEqual(patched2["rejected"], [])

                # Arithmetic add: read 8-byte LE integer, add delta, diff only cell 10.
                adds = post_json(port, "/apply", {"txn": "tx-add", "adds": [{"cell": 10, "delta": 7}]})
                self.assertEqual(adds["changed_cells"], [10])
                got = adds["adds_result"][0]
                self.assertEqual(got["after"], (got["before"] + 7) & ((1 << 64) - 1))
                self.assertEqual(got["cell"], 10)

                # Tampered patch must be rejected.
                bad = dict(second["changed"][0])
                bad["data"] = __import__("base64").b64encode(b"\x00" * 256).decode()
                rejected = post_json(port, "/patch", {"patches": [bad]})
                self.assertEqual(rejected["applied"], 0)
                self.assertEqual(len(rejected["rejected"]), 1)
                self.assertIn("hash mismatch", rejected["rejected"][0]["error"])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                for stream in (proc.stdout, proc.stderr):
                    stream.close()                             # the parent owns the pipe ends


if __name__ == "__main__":
    unittest.main()
