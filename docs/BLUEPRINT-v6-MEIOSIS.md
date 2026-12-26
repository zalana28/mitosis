# MITOSIS v6 · MEIOSIS — sexual reproduction of live cluster states

**Status:** design + working proof-of-concept (live evidence: `evidence/meiosis_demo.json`,
`evidence/meiosis_ledger/`), plus **real-SIGKILL validation of v5 KARYOGAMY**
(`evidence/karyogamy_sigkill_demo.json`, `evidence/karyogamy_sigkill_ledger/`).

The biological arc is now complete: **mitosis** (fork a machine) → **syngamy** (fuse the memory
of one clone family) → **plasmogamy** (fuse cells across two VMs) → **karyogamy** (atomic nuclear
fusion / commit) → **meiosis** (two parents recombine into a child).

## 1 · KARYOGAMY with real `SIGKILL` (closing v5's biggest gap)

`scripts/karyogamy_sigkill_demo.py` spawns a **child process** that performs the 2PC commit and,
at a chosen failpoint, sends itself `SIGKILL` (kernel return code `-9`, signal 9). A **separate
fresh process** then calls `recover()` from only `intent.json` + `versions.json` + Virtax Point
state (`ClusterView`); it never sees the dead process's memory.

| Scenario | Commit child | Intent before recovery | Recovery process | Outcome | Head after |
| --- | --- | --- | --- | --- | --- |
| A — killed after staging node `a` | `-9` (signal 9) | `preparing`, staged `[a]` | fresh process rc 0 | **rolled-back** — staged Point `pnt_64303d85…` deleted (`Missing`) | 1, versions `[0,1]` |
| B — killed after both staged, before publish | `-9` (signal 9) | `prepared`, staged `[a,b]` | fresh process rc 0 | **rolled-forward** — V2 committed by `recovery` | 2, versions `[0,1,2]` |
| C — killed after `versions.json` publish | `-9` (signal 9) | `prepared`, staged `[a,b]` | fresh process rc 0 | **already-committed** (idempotent) | 3, versions `[0,1,2,3]` |

- Ledger parents/committers: `0 [] bootstrap`, `1 [0] commit`, `2 [1] recovery`, `3 [2] commit`.
- Probes of V2 and V3 (fresh forks of both nodes) match the serial oracle digest, marker and boot
  nonce; arena key absent. Cleanup: 2 machines, 8 Points, 2 networks, 0 errors (57.5 s).
- Durable snapshots: `evidence/karyogamy_sigkill_ledger/{versions.json,intent-*-before-recovery.json,job-*.json}`.
- Still simulated as *failpoints* inside the child, but the child is really SIGKILLed and recovery
  is a different OS process. Not yet tested: power loss / disk flush failure. (Two controllers
  racing and orphan staged Point GC were closed later by v8 quorum/fencing/GC and v9.)

## 2 · MEIOSIS — recombination of two cluster versions

### Model

- **Parents** are cluster versions (Point pairs). **Child** is a new cluster version whose cells
  are inherited from both parents with a **3-way merge over the common ancestor**:
  - cell changed only in left → take left;
  - cell changed only in right → take right;
  - both changed, same content → take it, no conflict;
  - both changed, different content → **conflict**; policy here is *prefer right* (configurable),
    every conflict records `{node, cell, base_hash, a_hash, b_hash, resolution}`.
- **Read the alleles for real:** the controller forks each parent's Points and calls the new
  `POST /read` agent endpoint (`Plasmogamy.read_cells`) to fetch actual 4 KiB cell values and
  hashes; it verifies `blake2b(data) == hash` and cell geometry before choosing.
- **Birth is atomic:** the child's recombined patches are committed through **KARYOGAMY 2PC**
  (staged Points per node, fsynced intent, atomic `versions.json` rename) with
  `parents: [1, 2]`. Each node's full 8 MiB arena digest must equal the serial oracle.
- **Oracle:** `tx-a` then `tx-b` executed serially on the controller's simulated arenas — the
  child digest must equal it exactly on both nodes.

```
            V0 (ancestor, 2 nodes × 8 MiB)
            ├── V1  branch A: tx-a  a[5,6]  b[1,2]        Points (a pnt_130e9842…, b pnt_0f0c6138…)
            └── V2  branch B: tx-b  a[6,7]  b[3]          Points (a pnt_1c9a62f7…, b pnt_b68d513f…)
                         │
             3-way cell merge over V0 (conflict a6 → prefer B)
                         ▼
            V3  child, parents [1,2], born via KARYOGAMY 2PC
                a pnt_c5cca4d7…, b pnt_d5479b95…   digest a 5dbcaa06…, b c665c167… == oracle
```

### Live proof (`evidence/meiosis_demo.json`)

2 nodes, 2,048 cells × 4 KiB = 8 MiB/node (16,777,216-byte cluster).

| Step | Result |
| --- | --- |
| Ancestor V0 | digest `5bdae3d6…` = oracle V0 ✓ |
| Branch A — tx-a `a[5,6] b[1,2]` | apply diffs exactly `[5,6]` / `[1,2]`; KARYOGAMY commit V1 (`parents [0]`); digest `a 7576cc3a…`, `b 037d9c4f…` = oracle ✓ |
| Branch B — tx-b `a[6,7] b[3]` | apply diffs exactly `[6,7]` / `[3]`; KARYOGAMY commit V2 (`parents [0]`); digest `a 84447eeb…`, `b d87b9c81…` = oracle ✓ |
| Read alleles | fork V1 & V2; `/read` cells `a[5,6,7]`, `b[1,2,3]`; all hashes verified |
| 3-way decisions | node a: `5=left`, `6=conflict-prefer-right`, `7=right`; node b: `1=left`, `2=left`, `3=right` |
| Conflict | `node a, cell 6`: base `16746050c2eb67e80f528406bb58d7ac`, A `170bbd9e2ecd302f099649f16a95abe3`, B `a90dc4f1bd52d0ba7dbadc640e9398e8` → resolution **prefer right (B)** |
| Child V3 birth | KARYOGAMY commit with `parents [1,2]`: stages a (3 cells), b (3 cells); outcome **committed**; Points `a pnt_c5cca4d7…`, `b pnt_d5479b95…`; ledger parents `[1,2]` ✓ |
| Final probe | fresh forks of V3 both nodes: digest `a 5dbcaa06…`, `b c665c167…` = serial oracle ✓; marker/nonce inherited; key absent ✓ |
| Bytes moved | 71,032 bytes of base64 dirty cells for 16,777,216 bytes of state = **0.42 %** |
| Cleanup | 2 machines, 8 Points, 2 networks, errors `[]`; 48.3 s total |

Ledger: `evidence/meiosis_ledger/versions.json` (versions 0,1,2,3; parents `[], [0], [0], [1,2]`).
`scripts/verify_evidence.py` recomputes all version digests, checks conflict hashes/decisions and
asserts the child's parents and probe digests. The verifier has grown with every version since
(3,566 assertions over all evidence today).

## 3 · What this proves / what it still does not

**Proves:** two divergent cluster versions can be recombined cell-by-cell from real reads of both
parents; conflicts are detected with base/A/B hashes and resolved by an explicit policy; the child
is born atomically via 2PC with two parents (`[1,2]`) and its both-node digest equals a serial
oracle; the whole operation moves 0.42 % of state bytes. Combined with the real-SIGKILL KARYOGAMY
test, a parent's commit either rolls back or completes across a real process kill.

**Still not done (honest):**

- **Cell-arena only for MEIOSIS:** fixed 4 KiB cells, whole-cell writes, deterministic content; no
  arbitrary Python heap merge. Typed row/record arithmetic now exists separately (FORKBANK ledger
  and the SQL layer in v7, `evidence/ledger_demo.json`, `evidence/sql_demo.json`), but the MEIOSIS
  demo itself still recombines opaque cells.
- **Conflict policy** is static `prefer right`; no merge resolution UI, no CRDT/3-way object merge,
  no conflict-driven re-run policy.
- **No quorum/fencing ledger in this blueprint:** `versions.json` + `intent.json` lived on one
  controller's disk and abandoned staged Points were not GC'd; both were implemented later (v8
  quorum/fencing/GC, v9 4-replica signed Byzantine quorum).
- **No UI for v3–v6 at the time:** v8 added the FUSION evidence tabs; later versions added their
  own (SQL v7, BFT v9, SQLITE v10, SQLITE MERGE v11, HOT FORK v12, WHAT-IF v13, CLUSTER SQL v14,
  EVOLVE v15, CLUSTER FORK v17, REAL MEIOSIS v18, PRECOG v19, SENTINEL v20, EVOLVE v21 — twenty-two tabs total).
- Single worker, nested lab timings (branch commits ~5–6 s; read forks ~2–4 s each), one recorded
  scenario per feature; no host/network failure tests.
- Two parents are linear ancestor/branches only; no multi-parent (>2) merge and no time-travel
  query API beyond manual probe forks.

## 4 · Next (to finish the "magic" list)

1. **Quorum ledger + fencing**: replicate `versions.json`/`intent.json` over 3 local ledger
   processes (majority fsync, monotonically increasing term), kill one replica; test that no two
   controllers can publish different heads; orphan GC for `karyogamy-stage` Points.
2. **Real ledger workload**: cells as 8-byte integer balances; `/apply` supports `add` deltas;
   cross-node transfers with arithmetic read/write sets; MEIOSIS recombines two audit branches
   and checks balance invariants (sum conserved) with a serial arithmetic oracle.
3. **FUSION dashboard tab**: live evidence viewer for SYNGAMY/PLASMOGAMY/KARYOGAMY/MEIOSIS:
   cell grids for two nodes, conflict lines, version DAG (`0→1,0→2→3`), crash timeline A/B/C,
   bytes-moved counter; optional "run live" buttons.
4. **3-controller cluster**: if each ledger replica lives in its own tiny VM/process and the
   controller is itself forked, we get a **self-reproducing, self-committing cluster** — the
   most ambitious direction (not built; we make no "never existed" claim).
