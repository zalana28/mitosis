"""Child process for SQLite-cluster SIGKILL tests.

Usage: python3 sqlite_crash_worker.py <job.json> <commit|recover>

The commit action rebuilds the cluster view and the registry client from the
job file, stages Points, and at the requested failpoint kills itself with
SIGKILL. The recover action is a fresh process that reads only the durable
registry + Virtax Point state.
"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mitosis.karyogamy import ClusterView  # noqa: E402
from mitosis.quorum_ledger import QuorumLedger  # noqa: E402
from mitosis.sqlite_cluster import SqliteClusterCommit  # noqa: E402


def make_ledger(spec: dict):
    if spec.get("kind") == "quorum":
        return QuorumLedger(spec["urls"], secrets=spec["secrets"], signing_key=spec["signing_key"], token=spec["token"])
    return spec["dir"]


def main() -> int:
    job_path = pathlib.Path(sys.argv[1])
    action = sys.argv[2]
    job = json.loads(job_path.read_text())
    view = ClusterView(job["warms"], job["markers"], job["nonces"])
    try:
        k = SqliteClusterCommit(view, make_ledger(job["ledger"]))
        if action == "commit":
            result = k.commit(
                job["base_version"],
                job["plan"],
                version=job["version"],
                expect=job["expect"],
                failpoint=job.get("failpoint"),
                crash_mode="sigkill",
                parents=job.get("parents"),
            )
            print(json.dumps({"action": "commit", "result": result}))
            return 0
        if action == "recover":
            print(json.dumps({"action": "recover", "result": k.recover()}))
            return 0
        raise SystemExit(f"unknown action {action}")
    finally:
        view.close()


if __name__ == "__main__":
    raise SystemExit(main())
