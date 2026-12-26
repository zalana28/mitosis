"""Unit tests for MITOSIS that need no Virtax cluster.

Run with:  python3 -m unittest discover -s tests -v
They cover the deterministic workload, the independent oracle, the agent HTTP
protocol (a real local process), and the controller's pure helpers.
"""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "demo"))

import job  # noqa: E402
from mitosis.client import (  # noqa: E402
    _summarise,
    machine_address,
    wait_health,
)

KNOWN_SHA256 = "b84c11a760f70ab2867c3ddd976881839a361c8a2825811a46cf72348febaaef"
KNOWN_VECTORS = {
    0: "fe3e3786dc183c29723e06a387ea62ae",
    1: "5aef34cd46887693da1bffc8fe5fb378",
}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class DatasetTest(unittest.TestCase):
    data: bytes

    @classmethod
    def setUpClass(cls) -> None:
        cls.data = job.dataset_bytes()

    def test_dataset_size_and_digest(self) -> None:
        self.assertEqual(len(self.data), job.DATA_BYTES)
        self.assertEqual(hashlib.sha256(self.data).hexdigest(), KNOWN_SHA256)

    def test_known_vectors(self) -> None:
        state = {"data": self.data}
        for item, expected in KNOWN_VECTORS.items():
            self.assertEqual(job.solve(state, item), expected)

    def test_solve_depends_on_warm_data(self) -> None:
        state = {"data": self.data}
        baseline = job.solve(state, 7)
        key = hashlib.sha256(b"MITOSIS:" + str(7).encode()).digest()
        offset = int.from_bytes(key[:4], "big") % (len(self.data) - job.WINDOW_BYTES)
        changed = bytearray(self.data)
        changed[offset + 10] ^= 0xFF
        self.assertNotEqual(job.solve({"data": bytes(changed)}, 7), baseline)

    def test_info_contract(self) -> None:
        original = job.WARM_KEY_FILE
        with tempfile.TemporaryDirectory() as tmp:
            job.WARM_KEY_FILE = str(Path(tmp) / "warm.key")
            try:
                state = job.warm()
                info = job.info(state)
                self.assertEqual(info["data_bytes"], job.DATA_BYTES)
                self.assertEqual(info["data_sha256"], KNOWN_SHA256)
                self.assertEqual(len(info["boot_nonce"]), 16)
                self.assertEqual(len(info["memory_marker"]), 16)
                self.assertFalse(info["warm_key_on_disk"])
                self.assertFalse(Path(job.WARM_KEY_FILE).exists())
            finally:
                job.WARM_KEY_FILE = original


class AgentProtocolTest(unittest.TestCase):
    def test_local_agent_health_and_run(self) -> None:
        job_source = '''
import hashlib
def warm():
    return {"value": "warm-state", "nonce": "abc123", "secret": "hidden"}
def info(state):
    return {
        "boot_nonce": state["nonce"],
        "memory_marker": hashlib.sha256(state["secret"].encode()).hexdigest()[:16],
        "data_bytes": len(state["value"]),
        "data_sha256": hashlib.sha256(state["value"].encode()).hexdigest(),
    }
def solve(state, item):
    return f"{state['value']}:{item * 2}"
'''
        port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            job_file = Path(tmp) / "job.py"
            job_file.write_text(job_source)
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "src" / "mitosis" / "worker_agent.py"), "--port", str(port), "--job", str(job_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                health = wait_health("127.0.0.1", port, timeout=10)
                self.assertTrue(health["ok"])
                self.assertEqual(health["boot_nonce"], "abc123")
                self.assertEqual(health["memory_marker"], hashlib.sha256(b"hidden").hexdigest()[:16])
                self.assertEqual(health["data_bytes"], len("warm-state"))

                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/run",
                    data=json.dumps({"work": [{"index": 0, "item": 3}, {"index": 1, "item": 5}]}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=5) as reply:
                    body = json.loads(reply.read().decode())
                self.assertEqual([r["value"] for r in body["results"]], ["warm-state:6", "warm-state:10"])
                self.assertEqual([r["index"] for r in body["results"]], [0, 1])
                self.assertEqual(body["marker"], health["memory_marker"])
                self.assertEqual(body["boot_nonce"], "abc123")
                self.assertEqual(body["pid"], health["pid"])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                for stream in (proc.stdout, proc.stderr):
                    stream.close()                             # the parent owns the pipe ends

    def test_agent_rejects_bad_requests(self) -> None:
        port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            job_file = Path(tmp) / "job.py"
            job_file.write_text("def warm(): return {}\ndef info(state): return {}\ndef solve(state, item): return item\n")
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "src" / "mitosis" / "worker_agent.py"), "--port", str(port), "--job", str(job_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                wait_health("127.0.0.1", port, timeout=10)
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/run",
                    data=b'{"not_work": true}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(request, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                for stream in (proc.stdout, proc.stderr):
                    stream.close()                             # the parent owns the pipe ends


class HelperTest(unittest.TestCase):
    def test_machine_address(self) -> None:
        placed = SimpleNamespace(
            id="mch_1",
            shape=SimpleNamespace(
                devices=[
                    SimpleNamespace(name="boot"),
                    SimpleNamespace(name="main", address="10.64.0.7"),
                ]
            ),
        )
        self.assertEqual(machine_address(placed), "10.64.0.7")
        with self.assertRaises(RuntimeError):
            machine_address(SimpleNamespace(id="mch_2", shape=SimpleNamespace(devices=[])))

    def test_summarise(self) -> None:
        records = [
            {"worker": 0, "ready_ms": 100.0, "run_ms": 300.0, "descendant_capture_ms": 10.0},
            {"worker": 1, "ready_ms": 200.0, "run_ms": 100.0, "descendant_capture_ms": 20.0},
            {"worker": 2, "ready_ms": 300.0, "run_ms": 200.0, "descendant_capture_ms": 30.0},
            {"worker": 3, "error": "TimeoutError: boom"},
        ]
        summary = _summarise(records)
        self.assertEqual(summary["ready_ms"], {"n": 3, "min": 100.0, "median": 200.0, "max": 300.0})
        self.assertEqual(summary["descendant_capture_ms"]["median"], 20.0)
        self.assertEqual(summary["errors"], [{"worker": 3, "error": "TimeoutError: boom"}])


class EvidenceTest(unittest.TestCase):
    def test_evidence_verifier_passes(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verify_evidence.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK: oracle", result.stdout)


if __name__ == "__main__":
    unittest.main()
