"""MEIOSIS: value-based three-way merge for forked state — `git merge` for live state.

Given three observed images of the same rows — the ancestor (`base`) and two
forks of it (`left`, `right`) — decide every (row, column) value from those
three values alone, never from what a transaction *says* it did:

    unchanged      left == right == base
    left / right   only one side differs from the ancestor -> take that side
    both-same      both sides made the identical change
    delta-compose  both changed an *additive* column differently: each change is
                   a delta and deltas commute -> base + (left - base) + (right - base)
    conflict       both changed an opaque column differently -> explicit policy:
                   "ours", "theirs" or "fail" (the conflict-marker case)
    left/right     one side deleted a row the other side left alone -> deleted
    conflict       one side deleted a row the other side modified (git's
                   modify/delete) -> the same explicit policy

Rows absent from a side are deleted on that side, so every image must be
complete for the row set it covers.

The output is the merged row image plus the exact decision trace. Whether a
merged value is *semantically* valid is not decided here: the child is born by
applying the merged image to a fresh fork of the ancestor inside the real
database, whose constraints are the final judge (a merge can be accepted by the
merge algebra and still be vetoed by a CHECK constraint — a semantic conflict).

This module is pure Python and needs no cluster, so the merge algebra is unit
tested on its own in tests/test_meiosis.py.
"""

from __future__ import annotations

from typing import Any

ADDITIVE = "additive"
OPAQUE = "opaque"
POLICIES = ("fail", "ours", "theirs")

UNCHANGED = "unchanged"
LEFT = "left"
RIGHT = "right"
BOTH_SAME = "both-same"
BOTH_DELETED = "both-deleted"
DELTA_COMPOSE = "delta-compose"
CONFLICT_OURS = "conflict-ours"
CONFLICT_THEIRS = "conflict-theirs"
CONFLICT_FAIL = "conflict-fail"


def _numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def merge3(
    base: dict[Any, dict[str, Any]],
    left: dict[Any, dict[str, Any]],
    right: dict[Any, dict[str, Any]],
    *,
    columns: dict[str, str],
    policy: str = "fail",
) -> dict[str, Any]:
    """Three-way merge of row images. Returns a JSON-friendly result dict.

    base/left/right: {row_key: {column: value}}; a missing row is an absent key.
    columns: {column_name: ADDITIVE | OPAQUE}.
    policy: what to do when both sides changed an opaque column differently.

    Returns {"rows", "changes", "decisions", "conflicts", "ok", "summary"} where
    "changes" holds only the (row, column) values that differ from the ancestor.
    """
    if policy not in POLICIES:
        raise ValueError(f"policy must be one of {POLICIES}, got {policy!r}")
    for name, kind in columns.items():
        if kind not in (ADDITIVE, OPAQUE):
            raise ValueError(f"column {name!r} has unknown kind {kind!r}")

    keys = list(base) + [k for k in list(left) + list(right) if k not in base]
    seen: set[Any] = set()
    decisions: list[dict[str, Any]] = []
    rows: dict[Any, dict[str, Any]] = {}
    changes: dict[Any, dict[str, Any]] = {}
    deletes: list[Any] = []
    summary: dict[str, int] = {}
    ok = True

    def note(decision: dict[str, Any]) -> None:
        decisions.append(decision)
        summary[decision["kind"]] = summary.get(decision["kind"], 0) + 1

    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        in_base, in_left, in_right = key in base, key in left, key in right
        b_row, l_row, r_row = base.get(key) or {}, left.get(key) or {}, right.get(key) or {}
        presence = {"key": key, "column": "*", "base": b_row if in_base else None,
                    "left": l_row if in_left else None, "right": r_row if in_right else None}

        if not in_left and not in_right:
            if in_base:
                note({**presence, "kind": BOTH_DELETED, "merged": None})
                deletes.append(key)
            continue
        if in_left != in_right:
            # One side deleted the row. If the other side left it alone the delete
            # wins; otherwise this is a modify/delete conflict and needs a policy.
            other_row = l_row if in_left else r_row
            if other_row == b_row:
                note({**presence, "kind": RIGHT if in_left else LEFT, "merged": None})
                deletes.append(key)
                continue
            if policy not in ("ours", "theirs"):
                ok = False
                note({**presence, "kind": CONFLICT_FAIL, "merged": None})
                continue
            kind = CONFLICT_OURS if policy == "ours" else CONFLICT_THEIRS
            if (policy == "ours") == in_left:  # the winning side is the one that modified the row
                note({**presence, "kind": kind, "merged": other_row})
                rows[key] = dict(other_row)
            else:
                note({**presence, "kind": kind, "merged": None})
                deletes.append(key)
            continue

        merged_row: dict[str, Any] = {}
        for column, kind in columns.items():
            b, l, r = b_row.get(column), l_row.get(column), r_row.get(column)
            decision: dict[str, Any] = {"key": key, "column": column, "base": b, "left": l, "right": r}
            if l == r:
                kind_name, merged = (BOTH_SAME if l != b else UNCHANGED), l
            elif l == b:
                kind_name, merged = RIGHT, r
            elif r == b:
                kind_name, merged = LEFT, l
            elif kind == ADDITIVE and all(_numeric(v) for v in (b, l, r)):
                kind_name, merged = DELTA_COMPOSE, b + (l - b) + (r - b)
            elif policy == "ours":
                kind_name, merged = CONFLICT_OURS, l
            elif policy == "theirs":
                kind_name, merged = CONFLICT_THEIRS, r
            else:
                kind_name, merged, ok = CONFLICT_FAIL, None, False
            note({**decision, "kind": kind_name, "merged": merged})
            merged_row[column] = merged
            if merged != b:
                changes.setdefault(key, {})[column] = merged
        rows[key] = merged_row

    conflict_kinds = (DELTA_COMPOSE, CONFLICT_OURS, CONFLICT_THEIRS, CONFLICT_FAIL)
    conflicts = [d for d in decisions if d["kind"] in conflict_kinds]
    return {
        "rows": rows,
        "changes": changes,
        "deletes": deletes,
        "decisions": decisions,
        "conflicts": conflicts,
        "ok": ok,
        "policy": policy,
        "columns": dict(columns),
        "summary": summary,
    }


def child_patch(merge: dict[str, Any], base: dict[Any, dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Turn a merge into a compare-and-swap patch against the ancestor image.

    Returns (updates, expect): only changed rows, only changed columns; `expect`
    holds the ancestor values those columns must still carry, so the apply is a
    true 3-way merge materialisation (base + merged diff), not an overwrite.
    Row deletions are refused explicitly: the patch format has no delete.
    """
    if merge.get("deletes"):
        raise ValueError(f"merge deletes {len(merge['deletes'])} row(s); this patch format cannot materialise deletions")
    updates: dict[str, dict[str, Any]] = {}
    expect: dict[str, dict[str, Any]] = {}
    for key, cols in merge["changes"].items():
        updates[str(key)] = dict(cols)
        expect[str(key)] = {column: (base.get(key) or {}).get(column) for column in cols}
    return updates, expect
