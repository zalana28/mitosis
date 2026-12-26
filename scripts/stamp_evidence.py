"""Create an evidence manifest and RFC 3161 timestamp it via a public TSA.

Standard tooling only (`openssl ts` + HTTP POST). Run after evidence is final:

    python3 scripts/stamp_evidence.py

Writes:
  evidence/MANIFEST.sha256   sha256 of every evidence file except the stamp files
  evidence/MANIFEST.tsq      RFC 3161 time-stamp query (sha256, cert requested)
  evidence/MANIFEST.tsr      RFC 3161 response from the TSA
  evidence/timestamp.json    metadata + local verification result
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "evidence"
TSA_URL = os.environ.get("MITOSIS_TSA_URL", "http://timestamp.digicert.com")
STAMP_FILES = {"MANIFEST.sha256", "MANIFEST.tsq", "MANIFEST.tsr", "timestamp.json"}
CA_CANDIDATES = [
    os.environ.get("MITOSIS_CA_BUNDLE", ""),
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/opt/homebrew/etc/openssl@3/cert.pem",
]


def ca_bundle() -> str | None:
    for candidate in CA_CANDIDATES:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def build_manifest() -> tuple[pathlib.Path, int]:
    lines = []
    for path in sorted(EVIDENCE.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(EVIDENCE).as_posix()
        if rel in STAMP_FILES or path.name.startswith("._") or path.name == ".DS_Store":
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  evidence/{rel}")
    manifest = EVIDENCE / "MANIFEST.sha256"
    manifest.write_text("\n".join(lines) + "\n")
    return manifest, len(lines)


def main() -> int:
    if not shutil.which("openssl"):
        raise SystemExit("openssl CLI not found")
    manifest, count = build_manifest()
    query = EVIDENCE / "MANIFEST.tsq"
    response = EVIDENCE / "MANIFEST.tsr"
    subprocess.run(
        ["openssl", "ts", "-query", "-data", str(manifest), "-sha256", "-cert", "-out", str(query)],
        check=True, capture_output=True,
    )
    request = query.read_bytes()
    req = urllib.request.Request(TSA_URL, data=request, method="POST", headers={
        "Content-Type": "application/timestamp-query",
        "Content-Length": str(len(request)),
    })
    with urllib.request.urlopen(req, timeout=60) as reply:
        body = reply.read()
        status = reply.status
    if status != 200 or len(body) < 500:
        raise SystemExit(f"TSA failed: http={status} bytes={len(body)}")
    response.write_bytes(body)

    ca = ca_bundle()
    verify_cmd = ["openssl", "ts", "-verify", "-in", str(response), "-queryfile", str(query)]
    if ca:
        verify_cmd += ["-CAfile", ca]
    verified = subprocess.run(verify_cmd, capture_output=True, text=True).returncode == 0
    reply_text = subprocess.run(["openssl", "ts", "-reply", "-in", str(response), "-text"], capture_output=True, text=True).stdout
    detail = {}
    for key, pattern in {
        "status": r"Status:\s*(.+)",
        "serial": r"Serial number:\s*(.+)",
        "gen_time": r"Time stamp:\s*(.+)",
        "policy": r"Policy OID:\s*(.+)",
        "hash_algorithm": r"Hash Algorithm:\s*(.+)",
    }.items():
        m = re.search(pattern, reply_text)
        detail[key] = m.group(1).strip() if m else None
    metadata = {
        "kind": "rfc3161_timestamp",
        "tsa_url": TSA_URL,
        "manifest": "evidence/MANIFEST.sha256",
        "query": "evidence/MANIFEST.tsq",
        "response": "evidence/MANIFEST.tsr",
        "manifest_files": count,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "query_sha256": hashlib.sha256(request).hexdigest(),
        "response_bytes": len(body),
        "response_sha256": hashlib.sha256(body).hexdigest(),
        "ca_bundle": ca,
        "verified_locally": verified,
        "tsa_reply": detail,
        "note": "RFC 3161 response attests that the manifest digest existed at gen_time; it does not attest to the truth of operator observations.",
    }
    (EVIDENCE / "timestamp.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(json.dumps({"manifest_files": count, "manifest_sha256": metadata["manifest_sha256"],
                      "tsa_reply": detail, "verified": verified, "response_bytes": len(body)}, indent=2))
    return 0 if verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
