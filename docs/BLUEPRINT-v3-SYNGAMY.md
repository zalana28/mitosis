# MITOSIS v3 · SYNGAMY — fork, mutate, merge live VM state

**Status:** design + working proof-of-concept (live evidence: `evidence/syngamy_demo.json`).
**Question:** if cloning a warm VM is easy, can we make the clones' **memory come back together**?

MITOSIS v2 forks a warm 128 MiB process into parallel universes and every clone returns
answers + a descendant Point. But the universes only ever diverge: there is no way for state
mutated in clone A and clone B to rejoin. Results travel as JSON, not as memory.

SYNGAMY adds the missing half of cell biology: after **mitosis** comes **syngamy** (fusion).
A transaction mutates cells inside a forked VM, the clone returns a **dirty-cell diff** from
copy-on-write memory, conflicting transactions are aborted and **rebased on the merged Point**,
and non-conflicting pages are **patched into a fresh VM whose Point becomes the next version of
the state**. Virtax Points become version numbers of a 64 MiB live state; forks become
transactional memory at machine granularity.

```
                 ┌─────────────── V0 Point (64 MiB state) ───────────────┐
                 │  arena = cells × 4 KiB, base cell hashes in RAM        │
                 └───────┬───────────────┬───────────────┬───────────────┘
             fork        │               │               │        fork
                    ┌────▼────┐     ┌────▼────┐     ┌────▼────┐     ┌────▼────┐
                    │ txn-0   │     │ txn-1   │     │ txn-2   │     │ txn-3   │
                    │ cells   │     │ cells   │     │ cells   │     │ cells   │
                    │ 10,11,12│     │ 20-22   │     │ 30-32   │     │ 11,40,41│
                    └────┬────┘     └────┬────┘     └────┬────┘     └────┬────┘
                         │ dirty diff: 3 cells × 4 KiB (hash + base64)    │
                         └──────────────┼──────────────┘                  │
                                        │ conflict: cell 11 ∩ tx-0        │
                                   ┌────▼────┐                             │
                                   │ merger  │ patch 9 cells              │
                                   │  from V0│ ──► capture V1 Point        │
                                   └─────────┘                             │
                                                                           │ rebase from V1
                                    ┌──────────────┐  patch 3 cells       │
                                    │ merger from V1│ ◄───────────────────┘
                                    └──────┬───────┘
                                           ▼ capture V2 Point
                              fork V2 → /health digest == serial oracle ✓
```

## 1 · Model

- **Arena.** A fixed `cells × cell_bytes` bytearray in the warm process (lab: 16,384 × 4 KiB =
  64 MiB). Cells are deterministic: `make_cell(cell, txn) = expand(sha256("SYNGAMY/v1/<cell>/<txn>"))`.
  Initial state is `txn = "initial"`. The arena is never written to disk; `/app/arena.key` is a
  random key file created and unlinked at warm time (same inheritance marker trick as v2).
- **Snapshot = Point.** `V0` is captured from the warm machine. Every version `Vn` is a Virtax
  Point of a VM that contains the merged arena.
- **Transaction.** `txn-id` + a set of whole-cell writes. A clone is forked from a version
  Point, applies `make_cell(cell, txn)` to its cells, and returns a **diff** relative to the base
  cell hashes it inherited: for every cell whose `blake2b(cell, 16)` changed it reports
  `{cell, offset, hash, base64(cell bytes)}`. Unchanged cells are not sent.
- **Patch = merge.** A fresh VM is forked from the same base Point, receives the diff pages over
  `/patch`; the agent verifies `blake2b(data) == hash`, writes the cell into its own arena, and
  updates its base hashes. Capturing that VM produces the next version Point.
- **Oracle.** The controller keeps a serial simulation of the same arena and the same deterministic
  `make_cell`; it compares full `sha256(arena)` digests at every version and after a final probe
  fork. Nothing in the VM is trusted to self-report correctness.

## 2 · Isolation and transaction semantics

- **Cell granularity.** Two transactions conflict iff their write sets intersect on a cell.
  Disjoint cells are independent and merge in one batch; a conflicting transaction is
  **aborted and re-executed from the latest merged Point** (optimistic concurrency control,
  commit order = declared order). This yields a serializable history of cell writes: the final
  state equals executing transactions one at a time in commit order.
- **Physical, not logical, merge.** The diff is computed by scanning all cells in the clone's
  memory after mutation (`memoryview` + `blake2b`) and comparing with the base hashes resident in
  that clone. The patch writes raw bytes into a restored process's memory. Only dirty cells
  cross the network. There is no whole-state serialization and no workspace file.
- **Marker / nonce inheritance.** Every clone reports the warm `memory_marker` and `boot_nonce`;
  `/app/arena.key` is `Missing` in clones. A world that did not resume the warm process cannot
  forge the marker.
- **Version DAG.** `V0 → V1 → V2` are Points with recorded digests. Any later transaction can
  fork any version; a branch that loses a race can be rebased on a newer version or kept in the
  DAG as a stale branch (future work: merge graph + abort counters).

## 3 · Protocol (guest agent, `src/mitosis/syngamy_agent.py`)

| Route | Request | Response |
| --- | --- | --- |
| `GET /health` | — | `{ok, pid, hostname, memory_marker, boot_nonce, data_bytes, cells, cell_bytes, data_sha256, warm_key_on_disk, uptime_seconds}` |
| `POST /apply` | `{txn, cells:[int,…]}` | writes the cells, scans every cell against `BASE_HASHES`, returns `{txn, written, changed:[{cell,offset,hash,data}], changed_cells, unexpected_changed, missing_changed, bytes_sent, digest_after, scan_ms, ms}` |
| `POST /patch` | `{patches:[{offset,hash,data}]}` | verifies each `blake2b(data) == hash` and length/offset, writes into the arena, updates `BASE_HASHES` for that cell, returns `{applied, rejected, digest_after, ms}` |

`/apply` fails a transaction if any cell outside the writes changed (`unexpected_changed`) or a
written cell did not change (`missing_changed`) — both are asserted in the demo.

## 4 · OCC + rebase algorithm

```
fork all txns from V0 in parallel → diff_i
committed_cells = {}
batch = []
for txn in commit_order:
    if writes(txn) ∩ committed_cells ≠ ∅:
        conflicts.append(txn); continue
    committed_cells ∪= writes(txn)
    batch += diff(txn)
V1 = merge(V0, batch, expect_digest = serial_digest(V0 + committed txns))
for txn in conflicts (in order):
    diff = apply(fork(V1 or latest, txn))
    Vk = merge(latest, diff, expect_digest = serial_digest(…, txn))
final = probe(latest)                       # fork again, GET /health
assert final.digest == serial_digest(all txns)
```

`merge` = fork fresh VM from base Point → `/patch` → verify new digest → `machine.capture` →
cleanup. The merge VM is ephemeral; the Point is the durable version.

## 5 · Live proof (this lab, 24 Dec 2026)

Run: `scripts/syngamy_demo.py` on the nested Virtax 0.1.16 cluster. State: **16,384 cells × 4 KiB
= 64 MiB (67,108,864 bytes)**. Four transactions from V0:
`tx-0 [10,11,12]`, `tx-1 [20,21,22]`, `tx-2 [30,31,32]`, `tx-3 [11,40,41]`.

| Step | What happened | Result |
| --- | --- | --- |
| Warm | 64 MiB arena built in RAM, key file deleted, 16,384 base hashes computed | boot 5.44 s (12.02 s incl. image/machine), digest `0acb5e9c…` = oracle V0 ✓ |
| Parallel apply | 4 clones forked from V0, each applies 3 cells; full 16,384-cell diff scan in every clone | wall 16.15 s; each diff has **exactly** its 3 written cells, no unexpected/missing; 3 × 4 KiB base64 = 16,392 bytes per txn; markers/nonces inherited ✓; `/app/arena.key` absent ✓ |
| Conflict | tx-3's write set `{11,40,41}` intersects committed tx-0 on cell 11 | conflict recorded `{txn: tx-3, cells: [11]}`; tx-3 aborted and not merged |
| V1 merge | fresh VM from V0 patched with 9 cells from tx-0/1/2 | 9 applied, 0 rejected; digest `dfc79faa…` == oracle V1 ✓; capture 199 ms; Point `pnt_f299d8a3a918d56a22b6` |
| Rebase tx-3 | fresh clone forked from **V1**, re-applies tx-3 → diff `{11,40,41}` (overwrites 11, adds 40,41) | ready 4.15 s, apply 388 ms, digest matches |
| V2 merge | fresh VM from V1 patched with 3 cells | 3 applied, 0 rejected; digest `4b349eaa468549d635629b65f4b21639256e608bb7313fff73c4af16c21d90f3` == oracle V2 ✓; Point `pnt_cc050816956b03ebc140` |
| Final probe | **fork again from V2** and read `/health` | digest `4b349eaa…` == serial oracle ✓; marker/boot nonce inherited; arena key absent; ready 3.52 s |
| Bytes moved | diffs + patches carried only dirty cells (base64) | **147,528 bytes vs 67,108,864-byte state = 0.22 %** |
| Cleanup | `Syngamy.teardown()` | machines 1, points 3, networks 1; errors `[]` |

Oracle digests (`sha256` of the serial arena):
`v0 0acb5e9c0145…b67f`, `v1 dfc79faa33c2…8e09`, `v2 4b349eaa4685…90f3`.
The V2 digest read from a fresh fork of the merged Point equals the oracle exactly.

## 6 · What the PoC proves — and what it does not

**Proves (in this nested lab):**

- Dirty-cell diffs from forked VM memory can be validated and **written back into another VM's
  arena**; the merged bytes survive `machine.capture` and re-forking as a new Point.
- Cell-level OCC catches a real overlap, aborts the conflicting transaction, rebases it on the
  merged Point, and produces a serializable final state verified against an independent oracle.
- A 64 MiB state can be merged across forks while moving only **0.22 %** of its bytes; every
  patch is hash-verified; all clones inherit the warm marker/nonce and lack the deleted key.
- Virtax Point = version; diff scan + patch = merge primitive; fresh VM from base Point = merge
  target; `capture` = commit.

**Does not prove / limits (documented, not hidden):**

- The merge unit is a **fixed cell arena**, not an arbitrary Python heap: merging malloc-allocated
  objects would corrupt allocators. A general v3 needs a container/slab contract or a typed API.
- Only **whole-cell writes**; no read-set validation (added in v4), no multi-version reads, no crash-consistency
  across controller failure between patch and capture; conflict policy is simple abort+rebase in
  declared order; no deadlock/wound-wait yet.
- The arena job's `make_cell` is deterministic and shared with the oracle; a real workload needs
  application-defined cell encoding and validators.
- Timings are nested-lab timings (parallel apply wall 16.15 s for 4 clones; merge VM ready ~4 s;
  scan ~0.6–1.1 s per clone in a 1-vCPU VM). No claim of speedup over a serial in-memory run;
  the point is the **data-movement and state-versioning primitive**.
- Single controller, single worker, trusted lab; no multi-tenant/egress hardening; one conflict
  scenario in the recorded PoC.

## 7 · Why this is harder than forkmap

`forkmap` is a controller that calls four public Virtax operations and an HTTP map. SYNGAMY needs:

1. a stable memory layout and deterministic cell semantics that survive process restore;
2. full-state diff vs base hashes inside each clone, with unexpected/missing-change detection;
3. hash-verified in-memory page patching inside a restored VM (physical merge, not a JSON round
   trip) and base-hash maintenance for the next generation;
4. an OCC protocol with conflict detection, abort, rebase on a merged Point, and serial-order
   serializability;
5. version Points with digest equality against an independent controller-side oracle, including
   a final probe fork;
6. byte accounting and proof that only dirty cells cross the network.

That is a memory/state-versioning layer, not a fan-out wrapper. It is the natural bridge from
"fork a machine" to "branch and merge a running system's state".

## 8 · Path to full v3 (next)

1. **UI tab `SYNGAMY`** (shipped in v8 as an evidence tab; no live endpoint was added): version
   DAG V0→V1→V2; 3-minute video beat: "only 0.22 % of 64 MiB moved".
2. **Typed state API**: `CellStore` / fixed slab for key-value, vector index, or ledger rows;
   read-set tracking + optimistic validation (not only write-write conflicts).
3. **Multi-VM state**: merge diffs into two-node services (coordinated commit Points) and a
   proper version DAG with stale-branch policy + merge lineage (link to v2 descendant Points).
4. **Failure tests**: kill merger before capture, lost patch VM, conflicting 3-way writes, CRDT
   entries; report all failures.
5. **Scale & benchmarks**: 256 MiB arena, 8 concurrent txns, repeated rounds; compare bytes moved
   vs full-state copy and serial baseline.
6. **Workload**: an in-memory inverted index or ledger where transactions update rows; oracle
   checks full index digest.

MITOSIS v3 + SYNGAMY is the "12/10" story: **fork a warm machine, mutate in parallel, merge the
dirty memory pages back, and capture the next version as a Point — with the whole state proven by
an independent oracle.**
