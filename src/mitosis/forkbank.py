"""FORKBANK SQL — a typed query layer over fork-merge cell state.

Schema (one logical table):
    accounts(node TEXT, id INT, balance UINT64)   -- one 4 KiB cell per (node,id)

Supported statements (deliberately small, validated):
    BEGIN;
      UPDATE accounts SET balance = balance - 500 WHERE node = 'a' AND id = 1;
      UPDATE accounts SET balance = balance + 500 WHERE node = 'b' AND id = 2;
    COMMIT;

    SELECT balance FROM accounts WHERE node = 'a' AND id = 1;
    SELECT SUM(balance) AS total FROM accounts [WHERE node = 'a'];

Transactions compile to per-node `reads` + `adds` for
Plasmogamy.apply_transaction (OCC across nodes, rebased on conflict); SELECTs fork the
requested version Points and read real cell bytes via POST /read.
"""
from __future__ import annotations

import base64
import re
import struct
from typing import Any

_NODE = r"'(?P<node>[ab])'"
_UPD = re.compile(
    r"^UPDATE\s+accounts\s+SET\s+balance\s*=\s*balance\s*([+-])\s*(\d+)\s+"
    r"WHERE\s+node\s*=\s*" + _NODE + r"\s+AND\s+id\s*=\s*(\d+)$",
    re.I,
)
_SEL_BAL = re.compile(
    r"^SELECT\s+balance\s+FROM\s+accounts\s+WHERE\s+node\s*=\s*" + _NODE + r"\s+AND\s+id\s*=\s*(\d+)$",
    re.I,
)
_SEL_SUM = re.compile(
    r"^SELECT\s+SUM\(\s*balance\s*\)(?:\s+AS\s+\w+)?\s+FROM\s+accounts"
    r"(?:\s+WHERE\s+node\s*=\s*" + _NODE + r")?$",
    re.I,
)
_BEGIN = re.compile(r"^(BEGIN|START\s+TRANSACTION)$", re.I)
_COMMIT = re.compile(r"^COMMIT$", re.I)


def parse_update(statement: str) -> tuple[str, int, int]:
    """Return (node, id, delta)."""
    m = _UPD.match(statement.strip())
    if not m:
        raise ValueError(f"unsupported UPDATE: {statement!r}")
    sign, amount, node, cell = m.group(1), int(m.group(2)), m.group("node"), int(m.group(4))
    if amount <= 0 or cell < 0:
        raise ValueError("amount must be positive and id non-negative")
    return node, cell, (amount if sign == "+" else -amount)


def parse_transaction(sql: str) -> list[tuple[str, int, int]]:
    parts = [p.strip() for p in sql.split(";") if p.strip()]
    if len(parts) < 3 or not _BEGIN.match(parts[0]) or not _COMMIT.match(parts[-1]):
        raise ValueError("transaction must be BEGIN; <updates>; COMMIT;")
    updates = [parse_update(p) for p in parts[1:-1]]
    if not updates:
        raise ValueError("transaction has no UPDATE statements")
    return updates


def parse_select(sql: str) -> dict:
    s = sql.strip().rstrip(";").strip()
    m = _SEL_BAL.match(s)
    if m:
        return {"kind": "balance", "node": m.group("node"), "id": int(m.group(2))}
    m = _SEL_SUM.match(s)
    if m:
        return {"kind": "sum", "node": m.group("node")}
    raise ValueError(f"unsupported SELECT: {sql!r}")


class ForkBankSQL:
    """SQL layer over a Plasmogamy cluster using ledger_job cells."""

    def __init__(self, cluster: Any, *, cells: int, cell_bytes: int = 4096):
        self.p = cluster
        self.cells = cells
        self.cell_bytes = cell_bytes

    # ------------------------------------------------------------------ DML
    def run_transaction(self, state: dict, txn_id: str, sql: str) -> dict:
        updates = parse_transaction(sql)
        adds: dict[str, list[dict]] = {}
        reads: dict[str, list[int]] = {}
        for node, cell, delta in updates:
            adds.setdefault(node, []).append({"cell": cell, "delta": delta})
            if cell not in reads.setdefault(node, []):
                reads[node].append(cell)
        for node in adds:
            if any(cell >= self.cells for cell in reads[node]):
                raise ValueError("account id out of range")
        return self.p.apply_transaction(state, txn_id, writes={}, reads=reads, adds=adds)

    # ------------------------------------------------------------------ DQL
    def query(self, state: dict, sql: str) -> dict:
        parsed = parse_select(sql)
        if parsed["kind"] == "balance":
            node, cell = parsed["node"], parsed["id"]
            if cell >= self.cells:
                raise ValueError("account id out of range")
            reads = self.p.read_cells(state, {node: [cell]})
            if reads[node].get("error"):
                raise RuntimeError(reads[node]["error"])
            c = reads[node]["cells"].get(str(cell))
            if c is None:
                raise RuntimeError(f"cell {node}/{cell} missing")
            raw = base64.b64decode(c["data"])
            balance = struct.unpack_from("<Q", raw, 0)[0]
            return {"columns": ["balance"], "rows": [[balance]], "node": node, "id": cell, "hash_ok": bool(c["hash"])}
        nodes = [parsed["node"]] if parsed["node"] else ["a", "b"]
        wanted = {n: list(range(self.cells)) for n in nodes}
        reads = self.p.read_cells(state, wanted)
        total = 0
        scanned = 0
        for n in nodes:
            if reads[n].get("error"):
                raise RuntimeError(reads[n]["error"])
            for i in range(self.cells):
                c = reads[n]["cells"].get(str(i))
                if c is None:
                    raise RuntimeError(f"cell {n}/{i} missing")
                raw = base64.b64decode(c["data"])
                total += struct.unpack_from("<Q", raw, 0)[0]
                scanned += 1
        return {"columns": ["total"], "rows": [[total]], "scanned": scanned, "nodes": nodes}
