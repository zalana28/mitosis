# MITOSIS v5 · KARYOGAMY — atomic two-phase cluster commit with crash recovery

**Status:** design + working proof-of-concept (live evidence: `evidence/karyogamy_demo.json`,
durable ledger snapshots in `evidence/karyogamy_ledger/`).
**Question:** PLASMOGAMY merges two nodes into a Point pair by capturing them one after another.
What happens if the controller dies between the two captures, or between the second capture and
the version record? KARYOGAMY makes publishing a cluster version atomic with respect to controller
failure and proves recovery in three crash scenarios.

## Protocol

A cluster version is two Virtax Points (one per node) plus full arena digests. KARYOGAMY publishes
a version through a two-phase commit with **staged Points**, an fsynced **intent file** and an
**atomic version registry**:

1. **PREPARE — stage each node.** For node `a` then node `b`:
   - fork a fresh VM from that node's previous version Point;
   - `POST /patch` the dirty cells, verify every cell hash, check the full arena digest against
     the serial oracle;
   - `machine.capture(wait=True)` → a **staged Point** (real Virtax Point, labelled
     `plasmogamy.role=karyogamy-stage`);
   - append the staged Point to `intent.json`, fsync + atomic rename (status `preparing`, then
     `prepared` after the last node).
2. **COMMIT — atomic publish.** Replace `versions.json` with a temp-file + `fsync` + `rename`,
   pointing at both staged Points and setting `head = new version`. Then clear `intent.json`.
3. **Recovery** reads only durable files + Virtax Point state:
   - version already in `versions.json` → clear intent, outcome **already-committed**;
   - both nodes staged, status `prepared`, both Points `ready` → write version record, set head,
     clear intent, outcome **rolled-forward**;
   - anything less → delete every staged Point, clear intent, outcome **rolled-back**; the old
     head stays and no version record for the new version exists.

```
V_old (Point a, Point b)
   │ stage a → Point a' (staged)      intent{staged:{a}, status:preparing}   fsync
   │ stage b → Point b' (staged)      intent{staged:{a,b}, status:prepared}   fsync
   ├─ crash here (before publish) → recover(): both staged + ready → ROLL FORWARD (V_new published)
   │ publish versions.json (atomic rename)  head = V_new
   └─ crash here (after publish)  → recover(): version exists → ALREADY-COMMITTED (idempotent)
```

## Live proof (24 Dec 2026, two-node Virtax 0.1.16 lab)

Nodes `a`,`b`; 2,048 cells × 4 KiB each = 8 MiB per node, **16,777,216-byte cluster state**.
Transactions: `tx-1 w a[10] b[2,3]`, `tx-2 w a[7] b[8]`, `tx-3 w a[20] b[9]`.

| Step | Observation |
| --- | --- |
| Bootstrap V0 | Points `a pnt_0d5aca8e…`, `b pnt_e0f67d5d…`; digests `5bdae3d6…` = oracle V0 ✓ |
| Normal 2PC commit V1 (tx-1) | stage `a`: ready 1788 ms, patch 68 ms, capture 109 ms, digest ✓; stage `b`: ready 1856 ms, patch 69 ms, capture 130 ms, digest ✓; head 1; Points `pnt_2ac414dd…` / `pnt_e2cf7ad6…`; oracle V1 `a 76dde800…`, `b b715f9d1…` ✓ |
| **Scenario A** crash after staging only node `a` | intent `status=preparing`, staged `["a"]`; `SimulatedCrash(after_stage_a)`; recovery → **rolled-back**; removed `pnt_d2c7e99aaaf899c69612`; `point.get` afterwards → `Missing`; head stays 1; versions `[0,1]`; V2 never existed |
| **Scenario B** crash after both nodes staged, before publish | intent `status=prepared`, staged `["a","b"]`; `SimulatedCrash(after_prepared)`; recovery checks both Points `ready: true` → **rolled-forward**; V2 record `committed_by: "recovery"`; head 2; versions `[0,1,2]`; Points `a pnt_e23550d0…`, `b pnt_989057c8…`; probes of both Points equal oracle V2 (`a f5964e82…`, `b 9ae43543…`) ✓ |
| **Scenario C** crash after `versions.json` publish | `SimulatedCrash(after_publish)` leaves a stale intent; recovery sees V3 already in versions → **already-committed**; intent cleared; head 3; versions `[0,1,2,3]`; Points `a pnt_3659a98b…`, `b pnt_27bc0d14…`; probes equal oracle V3 (`a 3d9e2db6…`, `b 1d6e1b7e…`) ✓ |
| Historical probes | V1, V2 and V3 Points all forked again: digest/marker/boot-nonce ✓ on both nodes, arena key absent, `data_sha256` equals the serial oracle for each version |
| Bytes moved | 98,352 bytes of base64 dirty cells for 16,777,216 bytes of state = **0.59 %** (includes the rolled-back tx-2 attempt and its staging) |
| Cleanup | 2 machines, 8 Points (V0–V3 × 2 nodes), 2 networks, errors `[]`; 53.1 s total |

Durable ledger snapshots: `evidence/karyogamy_ledger/versions.json`,
`intent-A-before-recovery.json`, `intent-B-before-recovery.json`,
`intent-C-before-recovery.json`. `scripts/verify_evidence.py` recomputes every version digest from
the deterministic cell formula and asserts the three recovery outcomes and head transitions.

## What this proves / what it does not

**Proves:** a cluster version is a pair of staged Points whose publication is atomic in the
controller's durable registry; an interrupted commit is recovered from durable files alone into
exactly one of three outcomes (rolled-back / rolled-forward / already-committed); rolled-back
staged Points are deleted; rolled-forward and committed versions probe equal to the serial oracle;
historical Points remain forkable (time travel); only 0.59 % of state bytes moved.

**Does not prove (limits, on purpose):**

- **Crash is simulated** by raising `SimulatedCrash` at named failpoints in the same process, then
  calling `recover()`. A later version added real `SIGKILL` + fresh-process recovery
  (`karyogamy_sigkill_demo.json`); power-loss/fsync-failure testing on real storage is still missing.
- **Staged Points can be orphaned** if the controller dies and never runs recovery; this blueprint
  had no GC. `Karyogamy.gc_orphans()` was added later, and the ledger gained monotonic fencing
  terms and a 3-replica quorum (v8) plus a 4-replica Byzantine-tolerant signed quorum (v9).
- A version pair is atomic in the **version registry**, not a hardware-atomic two-VM snapshot:
  the two Points are captured at different instants during staging.
- Cell arena/whole-cell semantics, whole transaction model, single worker, trusted nested lab;
  timings are not performance claims.
- No time-travel query API for arbitrary versions; FORKBANK SQL (v7) answers `SELECT` against a
  chosen version, and the FUSION panel shows every version.

## Path to full v5

1. **Real crash tests**: child process performs the commit and is `SIGKILL`ed at each failpoint;
   a fresh process runs `recover()`; measure no partial version visible.
2. **Durable quorum ledger**: replicate `versions.json`/`intent.json` over 3 controllers (or use
   Virtax hosted storage) with fencing so two controllers cannot commit different versions.
3. **Orphan GC**: TTL labels for `karyogamy-stage` Points; sweep on startup.
4. **UI `KARYOGAMY`**: two timeline columns (node a/b), staged → published animation, crash
   markers A/B/C, recovery outcome cards, version DAG with time-travel probe button.
5. **Real ledger workload**: cells holding integer balances (`add` ops), cross-node transfer
   reads balances on both nodes, serial arithmetic oracle; run under the same three crash points.
6. **Branch & merge**: two children of Vn, 3-way cell merge back to one version, atomic publish.

KARYOGAMY closes the loop: **fork (MITOSIS) → merge within a VM (SYNGAMY) → merge across VMs
(PLASMOGAMY) → atomic, recoverable cluster commits (KARYOGAMY)**.
