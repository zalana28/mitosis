"""Negative controls: the offline verifier must reject tampered evidence."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / "scripts" / "verify_evidence.py"
EVIDENCE = ROOT / "evidence"


class VerifierNegativeTest(unittest.TestCase):
    def _copy_evidence(self, tmp: Path) -> Path:
        dst = tmp / "evidence"
        shutil.copytree(EVIDENCE, dst)
        for name in ("MANIFEST.sha256", "MANIFEST.tsq", "MANIFEST.tsr", "timestamp.json"):
            p = dst / name
            if p.exists():
                p.unlink()
        return dst

    def _run(self, evidence_dir: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(VERIFIER), str(evidence_dir)],
                              capture_output=True, text=True, timeout=120)

    def test_tampered_evidence_fails_while_clean_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            clean = self._copy_evidence(tmp)
            ok = self._run(clean)
            self.assertEqual(ok.returncode, 0, ok.stdout[-500:] + ok.stderr[-500:])
            # Tamper with the SQLite merge oracle result: verifier must fail.
            path = clean / "sqlite_merge_demo.json"
            data = json.loads(path.read_text())
            data["merge_v1"]["run"]["value"]["digest"] = "00" * 32
            path.write_text(json.dumps(data))
            bad = self._run(clean)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("sqmerge", bad.stdout + bad.stderr)
            # Tamper with a hot-fork journal count: verifier must fail.
            path2 = clean / "hot_sqlite_demo.json"
            data2 = json.loads(path2.read_text())
            data2["clones"][0]["advanced"] = False
            path2.write_text(json.dumps(data2))
            bad2 = self._run(clean)
            self.assertNotEqual(bad2.returncode, 0)
            self.assertIn("hotfork", bad2.stdout + bad2.stderr)


if __name__ == "__main__":
    unittest.main()
