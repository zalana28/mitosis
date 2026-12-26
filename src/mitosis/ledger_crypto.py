"""Signing helpers for the 4-replica Byzantine-tolerant ledger.

- Replica response authentication: HMAC-SHA256 with a per-replica secret.
- Controller write authentication: RSA-SHA256 via the `openssl` CLI (replicas
  only hold the public key, so a Byzantine replica cannot forge a write).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import tempfile
from pathlib import Path


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def mac(secret: str, term: int, value) -> str:
    msg = canonical({"term": int(term), "value": value})
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def mac_valid(secret: str, term: int, value, signature: str) -> bool:
    return hmac.compare_digest(mac(secret, term, value), signature or "")


def write_message(key: str, term: int, value) -> bytes:
    return canonical({"key": key, "term": int(term), "value": value})


def make_keypair(dirpath: str | Path) -> tuple[str, str]:
    d = Path(dirpath)
    d.mkdir(parents=True, exist_ok=True)
    priv, pub = d / "controller.key", d / "controller.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(priv)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    return str(priv), str(pub)


def sign_bytes(private_key: str, message: bytes) -> str:
    proc = subprocess.run(["openssl", "dgst", "-sha256", "-sign", private_key], input=message, capture_output=True, check=True)
    return proc.stdout.hex()


def verify_bytes(public_key: str, message: bytes, signature_hex: str) -> bool:
    """Verify a hex RSA-SHA256 signature.

    `public_key` may be a filesystem path or inline PEM text (the offline
    verifier passes PEM read from evidence JSON).
    """
    try:
        raw = bytes.fromhex(signature_hex)
    except ValueError:
        return False
    pub_path = public_key
    tmp_pub = None
    if "-----BEGIN" in public_key:
        tmp_pub = tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False)
        tmp_pub.write(public_key)
        tmp_pub.close()
        pub_path = tmp_pub.name
    try:
        with tempfile.NamedTemporaryFile() as sig:
            sig.write(raw)
            sig.flush()
            proc = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", pub_path, "-signature", sig.name],
                input=message, capture_output=True,
            )
            return proc.returncode == 0
    finally:
        if tmp_pub is not None:
            os.unlink(pub_path)
