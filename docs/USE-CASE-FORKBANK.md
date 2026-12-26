# Use case · FORKBANK — branchable, crash-safe ledger transactions on live VM state

## 1 · Problem (why anyone cares)

Teams that operate stateful services (settlement ledgers, game economies, risk books,
feature-flag what-if simulations, in-memory indexes) constantly ask **“what happens if we apply
this batch of transactions from here?”** Today they must choose between:

- **run it serially on the live copy** — slow (no parallelism) and risky (partial state on bug/crash);
- **clone the whole state** — dump/restore a database or boot a cold sandbox; seconds to minutes,
  and the copy does not carry live in-memory process state;
- **fork without merge** — a VM fork can explore an alternative but its result is stuck in the
  fork; you cannot bring changes home without serialising the entire state;
- **commit without crash safety** — if the controller dies between two nodes' updates, a cluster
  version can be half-applied.

What is missing is a primitive that can **fork live state cheaply, execute mutations in parallel,
detect conflicts, merge only the dirty cells, commit a cluster version atomically, and survive a
controller crash**. That is exactly what MITOSIS v3–v6 built; **FORKBANK** is the first end-to-end
use case on top of it.

## 2 · Use case

**Persona:** settlement/risk engineer or SRE for a stateful ledger.

**Flow:**

1. A two-node warm ledger (one 4 KiB cell per account record, first 8 bytes an unsigned integer
   balance) lives in two Virtax VMs (node `a`, node `b`). Both hold 4 MiB arenas in RAM; a
   `memory_marker` and deleted `/app/arena.key` prove clones resume the same process.
2. The operator captures **V0** (a version pair = one Point per node).
3. Four cross-node transfers are submitted concurrently **from V0**:
   - `tx-1`: debit `a1 −500`, credit `b2 +500`
   - `tx-2`: debit `a1 −300`, credit `b3 +300`  ← reads `a1`, conflicts with tx-1
   - `tx-3`: debit `a4 −700`, credit `b5 +700`
   - `tx-4`: debit `a6 −200`, credit `b2 +200`  ← reads `b2`, conflicts with tx-1
4. Each transaction gets its own clone per touched node. Clone returns **dirty-cell diff**
   (new cell bytes + blake2b hash) plus **read hashes**; nothing but dirty cells crosses the wire.
5. OCC validates write sets **and** read sets against committed writes:
   - tx-2 and tx-4 are **aborted** (read-write conflicts on `a1` / `b2`);
   - tx-1 and tx-3 are merged into **V1** (fresh VMs forked from V0, `/patch` hash-verified cells,
     `capture` → new Point pair).
6. Rebase tx-2 on V1 → merge **V2**; rebase tx-4 on V2 → merge **V3**.
7. Every commit uses **KARYOGAMY** 2PC (staged Points, fsynced intent, atomic `versions.json`).
   The same protocol was validated with real `SIGKILL` of the commit child and a fresh recovery
   process (rolled-back / rolled-forward / already-committed; no partial version).
8. Final V3 is probed by forking both Points: full 4 MiB arena digests equal the controller's
   arithmetic serial oracle; `/read` returns concrete balances; total balance is conserved.

## 3 · Measured result (`evidence/ledger_demo.json`, live lab)

| Property | Value |
| --- | --- |
| Cluster state | 2 nodes × 1,024 cells × 4 KiB = 8,388,608 bytes |
| Transactions | 4 cross-node transfers from one V0; 2 committed in first batch, 2 aborted+rebased |
| Conflicts | tx-2: `a1` write-write + read-write; tx-4: `b2` write-write + read-write |
| Version chain | V0 → V1 (tx-1+tx-3, patches a:2 b:2) → V2 (tx-2) → V3 (tx-4); all KARYOGAMY 2PC |
| Final balances read via `/read` | `a1 99237`, `a4 99448`, `a6 100022`, `b2 100774`, `b3 100411`, `b5 100885` — all equal arithmetic oracle |
| V3 Points | `a pnt_d3ca89c704077a41b869`, `b pnt_25093d9ba66f8844846d` |
| V3 digests (probe) | `a 6d2638433e040f74738c6ffa3b7ef4776faac810a0ee2fc294697eea700c4da8`, `b fd7e9e6f67dc61551849a99ab2cfcb22f3747af49c2ba501df5caa03af9b0f79` = serial oracle ✓ |
| Invariant | total balance **205,819,424 before == after** — conserved ✓ |
| Bytes moved | 109,280 bytes (base64 dirty cells) for 8,388,608 bytes state = **1.30 %** |
| Runtime | 49.9 s in the nested lab; teardown 2 machines, 8 Points, 2 networks, errors `[]` |

Related evidence proving the building blocks for this use case: warm clone ready p50 **1.90 s**
vs cold 256 MiB worker **28.95 s** (≈15×, `cold_baseline.json`); 8 clones × 48 items
(`run-1582ef1e.json`); lineage/chaos runs (`runs.json`); branch recombination
(`meiosis_demo.json`); real-SIGKILL commit recovery (`karyogamy_sigkill_demo.json`).

## 4 · Why this solves a real problem (and not just a demo)

- **Stateful what-if at transaction granularity:** clones carry the live process + RAM; no
  snapshot serialisation, no cold rebuild. Only the changed cells (1.3 % here) are transferred.
- **Correctness under concurrency:** OCC checks both read and write sets across nodes; the two
  stale reads are rejected before they can corrupt the ledger; the final state matches a serial
  arithmetic oracle and the conservation invariant holds.
- **Crash safety:** commits are two-phase over staged Points with fsynced intent; a real SIGKILL
  at any of three points is recovered by a fresh process into a single consistent outcome.
- **Auditability / time travel:** every version is a pair of Virtax Points; any historical
  version can be forked again and probed without copying the cluster.
- **Composability:** the same engine can recombine two what-if branches (MEIOSIS) and the ledger
  state is ordinary cells, so a domain job can expose typed records/balances on top.

### Measured apply concurrency (from `evidence/ledger_demo.json`)

Four cross-node transfers forked from V0 ran their apply phase in **12.13 s wall**; the sum of
their individual apply walls is **48.22 s** → **3.98×** less wall in the apply phase. The whole
run — including two 2PC commits, two OCC conflict rebases and final probes — was **49.9 s**, moved
**109,280 bytes** for an **8 MiB** cluster state (**1.30 %**), and conserved the total balance
(`205,819,424`). This is a nested-lab observation on 1,024 cells/node, not a general database
benchmark.

## 5 · What this use case is *not* yet

Honest scope: balances are synthetic cells in a trusted single-lab cluster. A typed SQL subset
now exists (`ForkBankSQL`, `evidence/sql_demo.json`), and a real in-memory SQLite ACID workload was forked (`evidence/sqlite_demo.json`), two SQLite branch worlds were merged with account-5 conflict detection, CAS patch and rebased transaction (`evidence/sqlite_merge_demo.json`), a live SQLite DB was forked mid-write with 3 clones resuming its writer thread (`evidence/hot_sqlite_demo.json`), four what-if SQLite worlds were scored/selected with the winner promoted to canonical V1 (`evidence/whatif_sqlite_demo.json`), a two-node replicated SQLite cluster committed with 2PC after a SIGKILL abort (`evidence/sqlite_cluster_demo.json`), and two generations of counterfactual SQLite plans were searched with winners promoted to V1/V2 (`evidence/whatif_evolution_demo.json`), a two-node SQLite cluster was forked into two isolated 2PC clusters (`evidence/sqlite_cluster_fork_demo.json`), and the whole evidence set can be replayed offline without Virtax (`demo/replay_server.py`); versions/intent can use a 3-replica quorum
ledger with token auth, optional TLS and a cross-host (3 Boxd machine) proof, and a 4-replica
Byzantine-tolerant signed quorum (`evidence/quorum_bft_demo.json`,
`evidence/quorum_bft_karyogamy_demo.json`: controller RSA write signatures, per-replica HMAC
responses, strict 3-of-4 agreement, forged writes 403, fail-closed); `MITOSIS_TOKEN` protects the
dashboard's write endpoints. Still out of scope: multi-tenant auth, real payment rails, full
Raft/BFT consensus with untrusted writers (v9 is a signed single-writer quorum, not leader
election + replicated log), and the timings are nested-lab observations. The use case proves the
semantics end-to-end, not production readiness.

Production path: typed row/record API on top of cells → replicated ledger with term/fencing and
orphan GC → UI transaction console (version DAG, balance table, conflict/rebase/crash timeline)
→ benchmarks against serialised DB clones and repeated runs.
