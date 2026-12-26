# MITOSIS v4 · PLASMOGAMY — fork-merge transactions across a VM cluster

**Status:** design + working proof-of-concept (live evidence: `evidence/plasmogamy_demo.json`).
**Question:** SYNGAMY merges memory inside one VM. Can one transaction fork, validate and merge
state across **two live machines** — with Virtax Points as the version pair?

## Model

- **Cluster state = one Point per node.** Two warm VMs (node `a`, node `b`) each own a SYNGAMY
  cell arena (lab: 4,096 cells × 4 KiB = 16 MiB per node, 32 MiB cluster state). A cluster version
  `Vn` is a tuple of Points `(pnt_a, pnt_b)` plus the full sha256 digest of each node's arena.
- **Transaction = per-node reads + writes.** `{"id": "tx-2", "reads": {"a": [5]}, "writes":
  {"a": [7], "b": [8]}}`. For every touched node the controller forks a clone from that node's
  current state Point; the clone hashes its **read set before writing**, applies
  `make_cell(cell, txn)` to its write cells, scans all cells against the inherited base hashes and
  returns the dirty-cell diff plus the read hashes.
- **OCC across machines.** A transaction is validated against all previously committed
  transactions in commit order. It conflicts if, in any node, its write set or its read set
  intersects a committed write set (`write-write` or `read-write`). A conflicting transaction is
  aborted and **rebased on the latest merged cluster version**, then re-validated, then merged.
- **Merge = parallel patch + capture.** For each node, a fresh VM is forked from the previous
  version's Point, receives only the dirty cells from the committed transactions, verifies every
  `blake2b(data) == hash`, writes them into its arena, updates its base hashes, and is captured as
  the node's new Point. The cluster version is the resulting Point pair.
- **Oracle.** The controller simulates both arenas serially with the deterministic cell bytes,
  recomputes `sha256` of each 16 MiB arena for every version, and probes the final version by
  forking both final Points and reading `/health`.

```
        V0 = (Point a, Point b)   ── 2 nodes × 16 MiB
             │
   fork ─────┼─────────────┬──────────────┬──────────────┐
        tx-0 a[5,6] b[1]  tx-1 a[10] b[2,3]  tx-2 r a[5] w a[7] b[8]  tx-3 r b[2] w a[20] b[9]
             │                 │                │                          │
             └──── commit ─────┘        read-write conflict          read-write conflict
                     │                     (tx-0 wrote a5)             (tx-1 wrote b2)
              merge a:3 cells b:3 cells          │ rebase on V1                │ rebase on V2
                     ▼                            ▼                             ▼
                 V1 = (Point a, Point b)     V2 = (Point a, Point b)      V3 = (Point a, Point b)
```

## Algorithm

```
apply(txn, Vn):
    for node in touched(txn) in parallel:
        clone = fork(Vn[node].point_id)
        reply = POST clone /apply {txn, cells: writes[node], reads: reads[node]}
        # reply.changed = dirty cells; reply.reads = hashes before writes
        cleanup clone
    return recorded diffs + read hashes

occ(commit_order):
    committed_writes = {node: {}}
    batch = {node: []}
    conflicts = []
    for txn in commit_order:
        if any(writes[node] ∩ committed_writes[node] or reads[node] ∩ committed_writes[node]):
            conflicts.append(txn); continue
        committed_writes[node] ∪= writes[node]
        batch[node] += diff(txn, node)
    merge(V0, batch) -> V1
    for txn in conflicts:
        re-apply txn on latest state Point (rebase)
        verify read hashes now equal committed values
        merge(latest, diff) -> Vnext
    probe(Vfinal) on every node  # fork again, /health digest == serial oracle
```

## Live proof (24 Dec 2026, nested Virtax 0.1.16 cluster)

Nodes: `a`, `b`; 4,096 cells × 4 KiB per node (16 MiB each; **32 MiB cluster state**).
Transactions: `tx-0 w a[5,6] b[1]`; `tx-1 w a[10] b[2,3]`; `tx-2 read a[5] → w a[7] b[8]`;
`tx-3 read b[2] → w a[20] b[9]`.

| Step | Result |
| --- | --- |
| Warm pair | 2 warm VMs in parallel: 12.19 s; digests `f701c884…` = oracle V0 on both ✓ |
| Parallel apply | 4 txns × 2 nodes = **8 clones** forked from V0; wall **19.36 s**; per-node ready ~2.8–3.1 s; apply ~1.1–1.3 s; every node changed exactly its written cells, no unexpected/missing cells, marker/nonce inherited, `/app/arena.key` absent ✓ |
| Read-set hash (V0) | tx-2 `a5` = `23760bb3d5d6c2bb57c71a8bca11768c`; tx-3 `b2` = `30cad4436aadcf823b4e1861694cb9d8` (= initial cell hashes) |
| Conflicts | **tx-2**: read-write on `a` cell 5 against tx-0; **tx-3**: read-write on `b` cell 2 against tx-1. Both aborted from the first batch |
| V1 merge | tx-0 + tx-1 committed; patches `a`: 3 cells, `b`: 3 cells; **4.76 s**; digests `a 44c3dcaa…`, `b c2638b6d…` = oracle V1 ✓; Points `a pnt_3c158f8d…`, `b pnt_b07210e8…` |
| tx-2 rebase | forked from V1; read `a5` hash is now `90a25505ae98ce0cd9b5a120c80dbbea` (= tx-0's value, not initial); diff `a7`, `b8`; apply 4.40 s |
| V2 merge | patches `a`: 1, `b`: 1; **4.28 s**; digests `a 388976b9…`, `b db2ee17f…` = oracle V2 ✓; Points `a pnt_bb17f763…`, `b pnt_4b4a1add…` |
| tx-3 rebase | forked from V2; read `b2` hash is now `d45b52fd24415787b3fadbb35eb882ab` (= tx-1's value); diff `a20`, `b9`; apply 3.15 s |
| V3 merge | patches `a`: 1, `b`: 1; **3.57 s**; digests `a 2b0ea5a7…`, `b 7e07ff19…` = oracle V3 ✓; Points `a pnt_9ba436aa…`, `b pnt_89c7d0ab…` |
| Final probe | fork **both V3 Points** again; `/health` digests equal oracle V3 on both nodes; marker/nonce inherited; arena key absent ✓ |
| Bytes moved | 131,136 bytes of base64 dirty cells for 33,554,432 bytes of cluster state = **0.39 %** |
| Cleanup | 2 machines, 8 Points, 2 networks, 0 errors; total 55.9 s |

The full per-node diffs, read hashes and timings are in `evidence/plasmogamy_demo.json`;
`scripts/verify_evidence.py` independently recomputes every version digest, checks the
read-write conflicts and verifies that the read hash changes to the committed value after rebase.

## What this proves / what it does not

**Proves:** fork-merge OCC works across two live VMs; a transaction can read in one node, write in
both, be aborted by a cross-node read-write conflict, rebase on a merged pair of Points, and merge
to a new Point pair whose 16 MiB digests equal a serial oracle; only dirty cells travel; both
nodes inherit the warm marker/nonce and lack the deleted key; only 0.39 % of state bytes move.

**Does not prove (limits, on purpose):**

- **Not an atomic two-node capture.** Each node's merge VM is patched and captured independently
  in parallel; a failure between the two captures can leave a mismatched Point pair. *(Superseded
  by v5 KARYOGAMY: staged Points, a durable intent and atomic publication.)* PLASMOGAMY's own
  version pair is a logical version, not a crash-atomic distributed snapshot.
- Cell arena contract only (fixed cells, whole-cell writes); read sets are used only for conflict
  detection (no reading values into results, no multi-version reads, no serializable snapshots
  under a different commit order).
- Single coordinator, single worker, trusted lab; nested timings (8 clones, 16 MiB arenas:
  parallel apply 19.4 s, merges ~3.6–4.8 s); no claim of throughput speedup.
- One recorded scenario on one lab; no host failure, no network partition, no node loss.

## Path to full v4

1. **Atomic pair commit**: intent record + two-phase "prepare (patch VM both nodes, capture
   staged Points) → commit (promote both Points)" with recovery on restart; test crash between
   phases.
2. **UI `PLASMOGAMY` tab**: two arena columns (cell grid per node), txn sparkline, conflict lines
   across nodes, version pair timeline `V0 → V1 → V2 → V3`, bytes-moved counter.
3. **Real workload**: a cross-node ledger (debit cell on `a`, credit cell on `b`, read balances as
   read-set), two concurrent conflicts, serializability check against an arithmetic oracle.
4. **Scale and failure tests**: 8 nodes, 8 concurrent transactions, one lost node, retry/abort
   policy, percent bytes moved and latency distributions.
5. **Version DAG**: allow committing to branches, 3-way cell merge with explicit conflict policy,
   and link to v2 lineage Points (descendant Points as branch heads).
