"""Quorum-replicated KARYOGAMY ledger with fencing terms and signed records.

2f+1 replica design (4 replicas => f=1: one Byzantine replica tolerated):
- Every stored record is controller-signed (RSA-SHA256); replicas verify the
  controller signature before accepting a write, so one compromised replica
  cannot forge writes into the honest replicas.
- Every replica signs its GET responses with its own HMAC secret. The client
  verifies each response against the replica's key, ignores invalid ones, and
  requires a strict majority (>= 3 of 4) of valid responses agreeing on the
  same (term, value). A lying replica with a higher term or fake value cannot
  form that majority.
- Replicas reject terms <= stored term (stale writers are fenced).
- With 3 replicas the same rules give majority=2 (crash tolerance, legacy
  evidence); with 4 replicas majority=3 (Byzantine tolerance, f=1).
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Any

from .ledger_crypto import mac_valid, sign_bytes, write_message


class QuorumUnavailable(RuntimeError):
    pass


class QuorumLedger:
    def __init__(
        self,
        urls: list[str],
        *,
        timeout: float = 5.0,
        token: str | None = None,
        ca_file: str | None = None,
        secrets: dict[str, str] | None = None,
        signing_key: str | None = None,
    ):
        if len(urls) < 1:
            raise ValueError("need at least one replica url")
        self.urls = [u.rstrip("/") for u in urls]
        self.timeout = timeout
        self.majority = len(self.urls) // 2 + 1  # 3 for 4 replicas, 2 for 3
        self.term = 0
        self.token = token
        self.ssl_context = ssl.create_default_context(cafile=ca_file) if ca_file else None
        self.secrets = {k.rstrip("/"): v for k, v in (secrets or {}).items()}
        self.signing_key = signing_key
        self.trace: list[dict] = []  # signed write envelopes (for offline audit/evidence)

    # ---------------------------------------------------------------- HTTP
    def _call(self, base: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict | None]:
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if self.token:
            headers["X-Ledger-Token"] = self.token
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_context) as reply:
                return reply.status, json.loads(reply.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode()
            exc.close()                                 # the error object owns the response's file pointer
            try:
                parsed = json.loads(body or "{}")
            except Exception:  # noqa: BLE001
                parsed = {"raw": body[:200]}
            return exc.code, parsed
        except Exception:  # noqa: BLE001 - unreachable replica
            return 0, None

    def _reachable(self) -> list[str]:
        out = []
        for base in self.urls:
            status, body = self._call(base, "GET", "/health")
            if status == 200 and body and body.get("ok"):
                out.append(base)
        return out

    # ------------------------------------------------------------ records
    @staticmethod
    def _bucket_key(term: int, value: Any, present: bool) -> str:
        return json.dumps([int(term), value, bool(present)], sort_keys=True)

    def _valid_replies(self, key: str) -> list[dict]:
        """GET the key from every replica, drop invalid/forged responses."""
        replies: list[dict] = []
        for base in self.urls:
            status, body = self._call(base, "GET", f"/data/{key}")
            if status == 200 and body is not None:
                term = int(body.get("term", 0))
                value = body.get("value")
                secret = self.secrets.get(base)
                if secret is not None and not mac_valid(secret, term, value, str(body.get("sig", ""))):
                    continue  # forged or corrupted response from this replica
                replies.append({"term": term, "value": value, "present": True, "source": base})
            elif status == 404:
                replies.append({"term": 0, "value": None, "present": False, "source": base})
        return replies

    def _quorum_bucket(self, key: str, replies: list[dict]) -> dict:
        if len(replies) < self.majority:
            raise QuorumUnavailable(f"only {len(replies)} valid replicas answered for {key}")
        buckets: dict[str, list[dict]] = {}
        for r in replies:
            buckets.setdefault(self._bucket_key(r["term"], r["value"], r["present"]), []).append(r)
        qualified = [b for b in buckets.values() if len(b) >= self.majority]
        if not qualified:
            raise QuorumUnavailable(f"no signed quorum of {self.majority} agrees for {key}")
        best = max(qualified, key=lambda b: (b[0]["term"], len(b)))
        return best[0]

    def _read_key(self, key: str) -> Any:
        replies = self._valid_replies(key)
        top = self._quorum_bucket(key, replies)
        return top["value"] if top["present"] else None

    def _write_key(self, key: str, value: Any, *, delete: bool = False) -> int:
        reachable = self._reachable()
        if len(reachable) < self.majority:
            raise QuorumUnavailable(f"only {len(reachable)} of {len(self.urls)} replicas reachable")
        # Learn the current max term only from validly signed replies.
        replies = self._valid_replies(key)
        if len(replies) < self.majority:
            raise QuorumUnavailable(f"only {len(replies)} valid replicas answered for {key}")
        max_term = max([self.term] + [int(r["term"]) for r in replies])
        term = max_term + 1
        payload: dict[str, Any] = {"term": term}
        if not delete:
            payload["value"] = value
        if self.signing_key:
            payload["sig"] = sign_bytes(self.signing_key, write_message(key, term, None if delete else value))
        acks = 0
        stale = 0
        for base in reachable:
            if delete:
                status, body = self._call(base, "DELETE", f"/data/{key}", payload)
            else:
                status, body = self._call(base, "PUT", f"/data/{key}", payload)
            if status == 200:
                acks += 1
            elif status == 409:
                stale += 1
        if acks < self.majority:
            if stale:
                raise QuorumUnavailable("term conflict: retry")
            raise QuorumUnavailable(f"write {key} acked by {acks} < majority {self.majority}")
        self.term = term
        self.trace.append({
            "key": key,
            "term": term,
            "value": json.loads(json.dumps(None if delete else value)),
            "sig": payload.get("sig"),
        })
        return term

    # -------------------------------------------- ClusterLedger interface
    def load_versions(self) -> dict:
        value = self._read_key("versions")
        if value is None:
            return {"head": None, "versions": {}}
        return value

    def save_versions(self, obj: dict) -> None:
        self._write_key("versions", obj)

    def load_intent(self) -> dict | None:
        value = self._read_key("intent")
        if value is None:
            return None
        return value

    def save_intent(self, obj: dict) -> None:
        self._write_key("intent", obj)

    def clear_intent(self) -> None:
        self._write_key("intent", None, delete=True)

    # ------------------------------------------------------------- helper
    def health(self) -> list[dict]:
        out = []
        for base in self.urls:
            status, body = self._call(base, "GET", "/health")
            out.append({"url": base, "status": status, "ok": bool(status == 200 and body and body.get("ok")), "body": body})
        return out
