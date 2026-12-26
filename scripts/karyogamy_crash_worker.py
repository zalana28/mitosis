"""Child process for KARYOGAMY SIGKILL tests.

Usage: python3 karyogamy_crash_worker.py <job.json> <commit|recover>

The commit action reconstructs a ClusterView from the job (warm markers were
saved by the parent), stages Points, and at the requested failpoint the process
kills itself with SIGKILL (Karyogamy crash_mode="sigkill"). The recover action
is a fresh process that reads only durable ledger files + Virtax Point state.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.karyogamy import ClusterView, Karyogamy  # noqa: E402


def main() -> int:
    job_path = pathlib.Path(sys.argv[1])
    action = sys.argv[2]
    job = json.loads(job_path.read_text())
    view = ClusterView(job["warms"], job["markers"], job["nonces"])
    try:
        k = Karyogamy(view, job["ledger_dir"])
        if action == "commit":
            result = k.commit(
                job["base_version"],
                job["patches"],
                version=job["version"],
                expect=job["expect"],
                failpoint=job.get("failpoint"),
                crash_mode="sigkill",
                parents=job.get("parents"),
            )
            print(json.dumps({"action": "commit", "result": result}))
            return 0
        if action == "recover":
            result = k.recover()
            print(json.dumps({"action": "recover", "result": result}))
            return 0
        raise SystemExit(f"unknown action {action}")
    finally:
        view.close()


if __name__ == "__main__":
    raise SystemExit(main())
