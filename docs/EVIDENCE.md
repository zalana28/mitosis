# MITOSIS evidence (v1–v21)

All records were produced by real runs against the Virtax 0.1.16 single-node cluster inside the
Boxd `mitosis-rig` nested Ubuntu 26.04 KVM guest (8 vCPU / 32 GiB outer, 20 GiB nested, Frankfurt),
driven by the official `virtax` Python SDK 0.1.18. No VM output is mocked. Raw JSON is preserved
as written by the controller.

## Files

| File | Made by | What it contains |
| --- | --- | --- |
| `evidence/run-a36e584e.json` | dashboard API + browser | 4 clones × 24 items, **chaos**: replica 0 killed after boot → healed (attempt 2); 4 descendants |
| `evidence/run-f42223c1.json` | dashboard API | 4 × 24, **chaos** repeat (API); healed; 4 descendants |
| `evidence/run-1582ef1e.json` | dashboard API | **8 clones × 48 items** scale run; 8 descendants |
| `evidence/run-a6ad3740.json` | dashboard API | 4 × 24 baseline with descendant Points |
| `evidence/run-421a9ccf.json` | dashboard API | 4 × 24 repeat |
| `evidence/run-245a0baa.json` | dashboard API | 6 clones × 36 items |
| `evidence/run-82a434de.json` | dashboard API | first 4 × 24, before descendant capture existed |
| `evidence/lineage.json` | `POST /api/lineage` | 4 lineage nodes: two GEN 1 → GEN 2 chains of descendant forks |
| `evidence/runs.json` | `demo/server.py` | dashboard run history |
| `evidence/cold_baseline.json` | `demo/cold_baseline.py` | 4 fresh 256 MiB VMs from the same image, no Point |
| `evidence/descendant_check.json` | `scripts/verify_descendant.py` | an older descendant Point re-forked; `/health` verified |
| `evidence/state-snapshot.json` | `GET /api/state` | raw dashboard state at collection time |
| `evidence/syngamy_demo.json` | `scripts/syngamy_demo.py` | v3 SYNGAMY PoC: 4 txns, conflict, merges V1/V2, oracle digests, bytes moved |
| `evidence/plasmogamy_demo.json` | `scripts/plasmogamy_demo.py` | v4 PLASMOGAMY PoC: 2 nodes, 4 cross-node txns, 2 read-write conflicts, V0→V3 Point pairs |
| `evidence/karyogamy_demo.json` | `scripts/karyogamy_demo.py` | v5 KARYOGAMY PoC: 2PC commit + 3 simulated crashes + recovery + oracle probes |
| `evidence/karyogamy_ledger/` | Karyogamy `ClusterLedger` | durable `versions.json`, `intent-{A,B,C}-before-recovery.json` |
| `evidence/karyogamy_sigkill_demo.json` | `scripts/karyogamy_sigkill_demo.py` | real SIGKILL of 3 commit child processes + separate recovery processes |
| `evidence/karyogamy_sigkill_ledger/` | `ClusterLedger` | `versions.json`, `intent-*-sigkill-*-before-recovery.json`, crash job files |
| `evidence/meiosis_demo.json` | `scripts/meiosis_demo.py` | v6: two branches, 3-way recombination, conflict a6, KARYOGAMY-born child |
| `evidence/meiosis_ledger/versions.json` | Karyogamy ledger | versions 0,1,2,3 with parents `[] [0] [0] [1,2]` |
| `evidence/ledger_demo.json` | `scripts/ledger_demo.py` | FORKBANK use case: cross-node arithmetic transfers, conflicts, balances, invariant |
| `evidence/ledger_ledger/versions.json` | Karyogamy ledger | ledger versions V0..V3 |
| `evidence/quorum_demo.json` | `scripts/quorum_demo.py` | 3-replica quorum ledger, replica kill, fencing, orphan GC, no-quorum |
| `evidence/quorum_replicas/r{1,2,3}/` | `scripts/ledger_replica.py` | durable replica records (`versions.json`, `intent.json`) |
| `evidence/quorum_crosshost_demo.json` | `scripts/quorum_crosshost_demo.py` | 3 Boxd machines as HTTPS ledger replicas; host taken offline, fencing, GC, no-quorum |
| `evidence/quorum_bft_demo.json` | `scripts/quorum_bft_demo.py` | 4-replica 3f+1 signed protocol: 3 honest + 1 Byzantine liar, forged writes 403, fail closed; archives controller public key + signed records + response HMAC samples |
| `evidence/quorum_bft_karyogamy_demo.json` | `scripts/quorum_bft_karyogamy_demo.py` | KARYOGAMY 2PC over 4-replica signed quorum in nested lab: V1/V2 committed, liar ignored, fencing, fail closed; archives signed records |
| `evidence/quorum_bft_crosshost_demo.json` | `scripts/quorum_bft_crosshost_demo.py` + `scripts/ledger_byzantine.py` | KARYOGAMY 2PC over 3 honest + 1 Byzantine replicas on 4 separate Boxd hosts over HTTPS: V1/V2 committed, liar ignored, fencing, fail closed; archives signed records |
| `evidence/sql_demo.json` | `scripts/sql_demo.py` | FORKBANK SQL: UPDATE txn across nodes, OCC conflict, SELECT/SUM, time-travel SELECT |
| `evidence/sqlite_demo.json` | `scripts/sqlite_demo.py` + `demo/sqlite_job.py` | real in-memory SQLite database inherited by 4 clones; 12 independent ACID batches, oracle digests, total conserved, 4 descendant Points |
| `evidence/sqlite_merge_demo.json` | `scripts/sqlite_merge_demo.py` + `demo/sqlite_merge_job.py` | real SQLite fork into two worlds, row conflict on account 5, merged V1 via CAS SQL patch, rebased B1 on V1 → V2, probes |
| `evidence/sqlite_merge_ledger/versions.json` | SQLite merge controller | V0→V1→V2 version Points, branch points, digest/total, merged/rebased txns |
| `evidence/hot_sqlite_demo.json` | `scripts/hot_sqlite_demo.py` + `demo/hot_sqlite_job.py` | live SQLite DB + writer thread captured mid-write; 3 clones resume writer independently, integrity/contiguous/total checks |
| `evidence/whatif_sqlite_demo.json` | `scripts/whatif_sqlite_demo.py` + `demo/whatif_sqlite_job.py` | 4 parallel SQLite what-if worlds from one Point; real SQL scores; winner P3 promoted to canonical V1 |
| `evidence/whatif_ledger/versions.json` | WHAT-IF controller | V0 + V1 winner Point with selected plan and candidate ranking |
| `evidence/sqlite_cluster_demo.json` | `scripts/sqlite_cluster_demo.py` + `demo/sqlite_cluster_job.py` | 2-node replicated SQLite, real prepare/abort/commit, SIGKILL during prepared, retry from V0 pair → V1 pair |
| `evidence/sqlite_cluster_ledger/versions.json` | cluster controller | V0/V1 pairs of Points and digests |
| `evidence/whatif_evolution_demo.json` | `scripts/whatif_evolution_demo.py` | 2 generations × 4 real SQLite what-if worlds; P3 → V1, Q3 → V2; 8 descendant Points |
| `evidence/whatif_evolution_ledger/versions.json` | evolution controller | V0→V1→V2 Points with selected plans and rankings |
| `evidence/sqlite_cluster_fork_demo.json` | `scripts/sqlite_cluster_fork_demo.py` | V0 pair forked into two isolated 2-node SQLite clusters; T1/T2 2PC commits; 4 V1 Points probed |
| `evidence/sqlite_cluster_fork_ledger/versions.json` | cluster fork controller | V0 pair + `branch-T1`/`branch-T2` pairs and transaction metadata |
| `evidence/MANIFEST.sha256` · `MANIFEST.tsq` · `MANIFEST.tsr` · `timestamp.json` | `scripts/stamp_evidence.py` | RFC 3161 timestamp (DigiCert) over 85-file evidence manifest; verified in verifier |
| `evidence/sql_ledger/versions.json` | Karyogamy ledger | SQL demo versions V1/V2 |
| `evidence/dashboard.log` | controller log | boot, pre-clean inventory, warm health, oracle timing |
| `docs/dashboard.png`, `docs/mobile.png` | headless Chromium | rendered v2 dashboard at 1440 px and 390 px |

## Run results

| Run | Clones × items | Capture | Ready p50 | Compute p50 | Wall | Oracle | Notes |
| --- | ---: | ---: | ---: | ---: | ---: | :---: | --- |
| `a6ad3740` | 4 × 24 | 102.9 ms | 1904.9 ms | 2844.1 ms | 5752.2 ms | 24/24 ✓ | descendants ✓ |
| `421a9ccf` | 4 × 24 | 495.4 ms | 1917.2 ms | 2826.4 ms | 6255.9 ms | 24/24 ✓ | repeat |
| `245a0baa` | 6 × 36 | 97.8 ms | 3282.2 ms | 3775.9 ms | 9335.4 ms | 36/36 ✓ | 6 descendants |
| `f42223c1` | 4 × 24 | 562.9 ms | 2990.2 ms | 2334.8 ms | 8341.3 ms | 24/24 ✓ | **chaos** — replica 0 lost → healed in 2 attempts |
| `a36e584e` | 4 × 24 | 127.7 ms | 1774.8 ms | 2271.8 ms | 6216.4 ms | 24/24 ✓ | **chaos** — replica 0 lost → healed; browser run |
| `1582ef1e` | 8 × 48 | 150.6 ms | 3754.8 ms | 8295.0 ms | 14410.4 ms | 48/48 ✓ | scale run; 8 descendants |
| `82a434de` | 4 × 24 | 492.9 ms | 2130.7 ms | 2484.4 ms | 5763.1 ms | 24/24 ✓ | first run, pre-lineage |

All runs: `proof.all_workers_ok = true`; `timings.errors = []`; markers/nonces/key-absent all true.
Runs after the v2 restart share warm marker `908f944587094076` and boot nonce `59aacdbf3f8b277e`.
Older runs use `69fda591b531dfe6` / `99c1f0e9ab4064b8`.

### Chaos recovery detail

| Run | Worker 0 lost machine | Attempts | Recovered | Previous attempt error | Healed ready | Healed compute |
| --- | --- | ---: | :---: | --- | ---: | ---: |
| `f42223c1` | `mch_6a6da46cb2f1d72a115e` | 2 | ✓ | `RuntimeError: InjectedLoss: clone lost after boot` | 2782.0 ms | 1133.3 ms |
| `a36e584e` | `mch_e52a61e353a2ccef58e8` | 2 | ✓ | `RuntimeError: InjectedLoss: clone lost after boot` | 1791.5 ms | 1530.2 ms |

Both runs have `proof.fault_injection = {requested: true, worker: 0, triggered: true, recovered:
true, recover_attempts: 2, lost_machine_id: …}`. Workers 1–3 completed on attempt 1. Every worker
(including the healed one) reports the warm marker/nonce and `/app/warm.key` absent; all 24 oracle
answers passed.

### 8 × 48 detail (`1582ef1e`)

Per-worker `ready_ms` 3420–4366 ms (p50 3755 ms); `run_ms` 6742–8494 ms (p50 8295 ms); descendant
capture p50 670 ms; cleanup p50 378 ms. All 8 workers on attempt 1, 6 items each, 48/48 oracle.
This is a contention observation on an 8-vCPU nested host, not a speedup claim.

## Proof fields

Every v2 run carries:

```
"markers_match": true, "boot_nonces_match": true, "warm_key_absent": true,
"descendant_points": true, "all_workers_ok": true,
"marker": "908f944587094076", "boot_nonce": "59aacdbf3f8b277e",
"data_sha256": "b84c11a760f70ab2867c3ddd976881839a361c8a2825811a46cf72348febaaef",
"data_bytes": 134217728
```

Chaos runs additionally carry `proof.fault_injection` as above.

## Lineage (`evidence/lineage.json`)

| Node | GEN | Origin | Parent Point → child Point | Item | Verified | Ready | Run |
| --- | ---: | --- | --- | ---: | :---: | ---: | ---: |
| `lin-7e4915ff` | 1 | run `f42223c1` | `pnt_b4162abd90ad3994bff8` → `pnt_67e239ec930148cb206c` | 100001 | ✓ | 761 ms | 301 ms |
| `lin-2b051acf` | 2 | parent gen 1 | `pnt_67e239ec930148cb206c` → `pnt_072fc54ab3badc0f4efa` | 100003 | ✓ | 682 ms | 304 ms |
| `lin-760f6982` | 1 | run `a36e584e` replica 0 | `pnt_def6637de80ec9f69874` → `pnt_355adaf0e3a9a143d6e1` | 100003 | ✓ | 1350 ms | 300 ms |
| `lin-17be0437` | 2 | parent gen 1 `lin-760f69…` | `pnt_355adaf0e3a9a143d6e1` → `pnt_95beeba47143af424630` | 100005 | ✓ | 738 ms | 308 ms |

Every node: `marker = 908f944587094076` (`marker_ok: true`), `boot_nonce = 59aacdbf3f8b277e`
(`boot_nonce_ok: true`), `warm_key_absent: true`, `verified: true` against the oracle, and a
non-empty `child_point`. Generation 2's `parent_point` is generation 1's `child_point`. That is
four live universes hatched from completed clones, two generations deep, each with inherited RAM
and a new child Point.

The older `evidence/descendant_check.json` re-forked `pnt_aace1b83aef1c3751a64` (a descendant of
the 6 × 36 run) and recorded `/health` with the same marker `69fda591b531dfe6`/nonce
`99c1f0e9ab4064b8`, PID 1, full 128 MiB dataset, uptime continuing from the clone.

## SYNGAMY v3 PoC (`evidence/syngamy_demo.json`)

State: 16,384 cells × 4,096 bytes = 67,108,864 bytes. Transactions:
`tx-0 [10,11,12]`, `tx-1 [20,21,22]`, `tx-2 [30,31,32]`, `tx-3 [11,40,41]`.

| Step | Result |
| --- | --- |
| Warm | 64 MiB arena in RAM; boot 5.44 s; V0 digest `0acb5e9c…` = oracle ✓ |
| Parallel apply (4 clones from V0) | wall 16.15 s; each diff exactly its 3 cells; 16,392 base64 bytes each; no unexpected/missing cells; marker/nonce inherited; `/app/arena.key` absent |
| Conflict | tx-3 write set ∩ tx-0 = `{11}`; tx-3 aborted (not merged) |
| V1 merge (fresh VM from V0 + 9 cells) | 9 applied, 0 rejected; digest `dfc79faa33c2320d29ed93e76ed23b136501796401dec90f1e059125a7ab8e09` = oracle ✓; Point `pnt_f299d8a3a918d56a22b6`; capture 199 ms |
| Rebase tx-3 on V1 | 3 cells diff `{11,40,41}`; ready 4.15 s; apply 388 ms |
| V2 merge (fresh VM from V1 + 3 cells) | 3 applied, 0 rejected; digest `4b349eaa468549d635629b65f4b21639256e608bb7313fff73c4af16c21d90f3` = oracle ✓; Point `pnt_cc050816956b03ebc140` |
| Final probe fork from V2 | `/health` digest `4b349eaa…` = oracle ✓; marker/boot nonce inherited; key absent |
| Bytes | 147,528 moved / 67,108,864 state = **0.22 %** |
| Cleanup | machines 1, points 3, networks 1; errors `[]`; total 48.8 s |

Full design and limits: `docs/BLUEPRINT-v3-SYNGAMY.md`. Local tests include SYNGAMY arena
determinism and a real local `syngamy_agent.py` `/apply`→`/patch` roundtrip (64 tests in the suite today).

## PLASMOGAMY v4 PoC (`evidence/plasmogamy_demo.json`)

Two nodes `a`, `b`; 4,096 cells × 4 KiB each (16 MiB per node, 32 MiB cluster state).
`tx-0 w a[5,6] b[1]`; `tx-1 w a[10] b[2,3]`; `tx-2 r a[5] w a[7] b[8]`; `tx-3 r b[2] w a[20] b[9]`.

| Step | Result |
| --- | --- |
| Warm pair | 12.19 s parallel; both digests `f701c884…` = oracle V0 ✓ |
| Parallel apply | 4 txns × 2 nodes = 8 clones; wall 19.36 s; changed cells exactly written sets; reads: tx-2 `a5 = 23760bb3…`, tx-3 `b2 = 30cad443…` (initial hashes) |
| Conflicts | tx-2 read-write on `a5` vs tx-0; tx-3 read-write on `b2` vs tx-1 → both aborted from the first batch |
| V1 (tx-0+tx-1) | patches a:3, b:3; 4.76 s; digests `a 44c3dcaa…`, `b c2638b6d…` = oracle ✓; Points `pnt_3c158f8d…` / `pnt_b07210e8…` |
| tx-2 rebase on V1 | `a5` read hash now `90a25505…` (= tx-0 value); apply 4.40 s; V2 merge 4.28 s; digests `a 388976b9…`, `b db2ee17f…` = oracle ✓; Points `pnt_bb17f763…` / `pnt_4b4a1add…` |
| tx-3 rebase on V2 | `b2` read hash now `d45b52fd…` (= tx-1 value); apply 3.15 s; V3 merge 3.57 s; digests `a 2b0ea5a7…`, `b 7e07ff19…` = oracle ✓; Points `pnt_9ba436aa…` / `pnt_89c7d0ab…` |
| Final probe | both V3 Points forked; digest/marker/nonce ✓; arena key absent ✓ |
| Bytes | 131,136 / 33,554,432 = **0.39 %** |
| Cleanup | 2 machines, 8 Points, 2 networks, errors `[]`; 55.9 s total |

`scripts/verify_evidence.py` recomputes both nodes' version digests, checks the read-write
conflicts and the read-hash transition (`initial → committed`) after rebase.

## KARYOGAMY v5 PoC (`evidence/karyogamy_demo.json`)

2 nodes, 2,048 cells × 4 KiB = 8 MiB/node (16 MiB cluster). Transactions:
`tx-1 w a[10] b[2,3]`, `tx-2 w a[7] b[8]`, `tx-3 w a[20] b[9]`.

| Step | Result |
| --- | --- |
| Bootstrap V0 | Points `a pnt_0d5aca8e…`, `b pnt_e0f67d5d…`; digests `5bdae3d6…` = oracle V0 ✓ |
| Normal 2PC commit V1 | stage `a` + `b` (patch → digest ✓ → staged Point); head 1; Points `a pnt_2ac414dd…`, `b pnt_e2cf7ad6…`; oracle V1 `a 76dde800…`, `b b715f9d1…` ✓ |
| **A** crash after staging only `a` | intent `preparing`, staged `[a]`; recovery **rolled-back**, removed `pnt_d2c7e99a…` (later `Missing`); head 1; versions `[0,1]` |
| **B** crash after both staged before publish | intent `prepared`, staged `[a,b]`; recovery **rolled-forward**; V2 `committed_by: recovery`; head 2; versions `[0,1,2]`; probes equal oracle V2 ✓ |
| **C** crash after publish | stale intent present; recovery **already-committed** (idempotent); head 3; versions `[0,1,2,3]`; probes equal oracle V3 ✓ |
| Historical probes | V1/V2/V3 Points forked again: digest/marker/nonce ✓, arena key absent |
| Bytes | 98,352 / 16,777,216 = **0.59 %** (includes rolled-back tx-2 attempt + staging) |
| Cleanup | 2 machines, 8 Points, 2 networks, errors `[]`; 53.1 s |

Durable ledger: `evidence/karyogamy_ledger/versions.json`; intent snapshots
`intent-A-before-recovery.json`, `intent-B-before-recovery.json`, `intent-C-before-recovery.json`.
The offline verifier recomputes all four version digests and asserts the three recovery outcomes
and head transitions.

## KARYOGAMY real-SIGKILL proof (`evidence/karyogamy_sigkill_demo.json`)

Commit runs in a child process; at the failpoint it sends itself SIGKILL. Recovery runs in a new
process with only durable files + Point state.

| Scenario | Commit child | Intent | Recovery process | Outcome | Head after |
| --- | --- | --- | --- | --- | --- |
| A after first stage | rc -9, signal 9 | `preparing`, staged `[a]` | rc 0 | **rolled-back**; removed `pnt_64303d85…` (`Missing`) | 1, `[0,1]` |
| B after prepared | rc -9, signal 9 | `prepared`, staged `[a,b]` | rc 0 | **rolled-forward**; V2 `committed_by: recovery` | 2, `[0,1,2]` |
| C after publish | rc -9, signal 9 | `prepared`, staged `[a,b]` | rc 0 | **already-committed** (idempotent) | 3, `[0,1,2,3]` |

Probes V2/V3 both nodes: digest/marker/boot-nonce ✓, key absent. 57.5 s; teardown 2 machines,
8 Points, 2 networks, errors `[]`.

## MEIOSIS v6 (`evidence/meiosis_demo.json`)

V0 ancestor; branch A `tx-a a[5,6] b[1,2]` → V1; branch B `tx-b a[6,7] b[3]` → V2 (both KARYOGAMY
commits, parents `[0]`). Real reads via `POST /read`; 3-way merge decisions:

- node a: `5=left, 6=conflict-prefer-right, 7=right`; node b: `1=left, 2=left, 3=right`.
- conflict `a6`: base `16746050…`, A `170bbd9e…`, B `a90dc4f1…` → prefer right (B).
- child V3 KARYOGAMY commit `parents [1,2]`: Points `a pnt_c5cca4d7…`, `b pnt_d5479b95…`;
  probe digests `a 5dbcaa06…`, `b c665c167…` = serial oracle ✓; 71,032 / 16,777,216 bytes = 0.42 %.
- ledger parents: `0 [] 1 [0] 2 [0] 3 [1,2]`; cleanup 2 machines, 8 Points, 2 networks, errors
  `[]`; 48.3 s.

## FORKBANK ledger use case (`evidence/ledger_demo.json`)

Two nodes × 1,024 cells × 4 KiB = 8,388,608 bytes; first 8 bytes of each cell = unsigned balance.
`tx-1` `a1 −500, b2 +500`; `tx-2` `a1 −300, b3 +300`; `tx-3` `a4 −700, b5 +700`;
`tx-4` `a6 −200, b2 +200`.

| Step | Result |
| --- | --- |
| Parallel apply (4 transfers) | changed cells exactly the add cells per node; `adds_result` before/after matches arithmetic oracle |
| Conflicts | tx-2 `a1` (write-write + read-write vs tx-1); tx-4 `b2` (vs tx-1); both aborted from first batch |
| V1 (tx-1+tx-3) | KARYOGAMY 2PC commit; patches a:2, b:2; digest oracle ✓ |
| V2 (tx-2 rebased) / V3 (tx-4 rebased) | commits ✓; V3 Points `a pnt_d3ca89c7…`, `b pnt_25093d9b…`; V3 digests `a 6d263843…`, `b fd7e9e6f…` = oracle ✓ |
| Readback `/read` | `a1 99237, a4 99448, a6 100022, b2 100774, b3 100411, b5 100885` — all match oracle |
| Invariant | total balance `205,819,424 == 205,819,424` conserved ✓ |
| Bytes | 109,280 / 8,388,608 = **1.30 %** |
| Cleanup | 2 machines, 8 Points, 2 networks, errors `[]`; 49.9 s |

Problem/solution/limits: `docs/USE-CASE-FORKBANK.md`.

## QUORUM ledger (`evidence/quorum_demo.json`)

3 local replica processes (`r1`,`r2`,`r3`) behind `QuorumLedger` (majority 2/3, monotonic term fencing).

| Step | Result |
| --- | --- |
| V1 via 2PC on quorum | committed; heads `r1=1 r2=1 r3=1` |
| Kill r3 (SIGKILL, rc -9) → V2 commit | committed with 2/3; heads `r1=2 r2=2` |
| Fencing | stale-term PUT (term 1) → **409 `stale-term`** (replica term 10); head stays 2 |
| Orphan GC | orphan staged Point `pnt_93a3f248…` removed; 6 committed Points kept; `point.get` → Missing |
| Kill r2 too (1/3 alive) | commit → `QuorumUnavailable: only 1 replicas answered for versions`; read → same; r1 head stays 2; intent not written (`value: null`) |
| Teardown | 2 machines, 6 Points, 2 networks, errors `[]`; 39.3 s |

## Repeatability (`evidence/repeatability.json`)

Three independent runs each: forkmap 4×24 wall 7.81 / 8.49 / 10.08 s (24/24 verified each);
FORKBANK ledger 49.9 / 58.7 / 60.3 s (all ok, invariant conserved, 1.30 % bytes each);
KARYOGAMY real SIGKILL 57.5 / 61.1 / 63.0 s (three children killed signal 9, outcomes
`rolled-back / rolled-forward / already-committed` each). Raw repeat files:
`evidence/repeats/ledger-run-{1,2,3}.json`, `repeats/sigkill-run-{1,2,3}.json`, plus the three
new forkmap run files `run-{fb2aefb1,219bc2b1,93685c59}.json`.

## Cross-host quorum (`evidence/quorum_crosshost_demo.json`)

Replicas on three separate Boxd machines (`https://mitosis-q1-60888a.boxd.sh`, `...q2...`, `...q3...`).

| Step | Result |
| --- | --- |
| Replica health | all 3 `ok: true` before start |
| V1 via KARYOGAMY 2PC | committed; heads all 3 = 1 |
| q3 `/admin/offline` (503) → V2 commit | committed with 2/3 hosts; `r1=2 r2=2 r3=None` |
| Fencing | stale-term PUT → 409 `stale-term`; head stays 2 |
| Orphan GC | staged Point removed; 6 committed kept; `Missing` after |
| q2 offline too (1/3) | commit/read → `QuorumUnavailable`; r1 head 2; intent value `null` |
| Teardown | 2 machines, 6 Points, 2 networks, errors `[]`; 49.8 s |

## Byzantine 4-replica signed quorum (3f+1, f=1)

`evidence/quorum_bft_demo.json` — protocol-level run: 3 honest replica processes with per-replica
HMAC response keys + controller RSA write signatures, and 1 Byzantine HTTP replica that holds a
valid key for itself, returns **term 999** fake `versions` (vs honest term 1000+) and fake 200
acks without storing.

| Check | Result |
| --- | --- |
| Raw PUT without controller signature | **403 bad controller signature** |
| Raw PUT with garbage signature | **403** |
| V0 commit through signed 3-of-4 quorum (liar present) | head 0 read back (bucket `3×honest` beats `1×liar` regardless of term) |
| Intent prepared / cleared | read `prepared` / tombstone read `None` |
| V1 commit despite liar | head 1; liar served 6 GETs, gave 3 fake acks, changed nothing |
| One honest replica killed (2 honest + 1 liar = 2 faults) | read → `QuorumUnavailable: no signed quorum of 3 agrees for versions` (fail closed) |

`evidence/quorum_bft_karyogamy_demo.json` — live nested-lab KARYOGAMY 2PC over the same topology
(3 honest replicas + 1 Byzantine; `SYNGAMY_CELLS=1024`, 2 nodes; 36.9 s, teardown clean):

| Step | Result |
| --- | --- |
| Forged PUT (no sig / garbage sig) | 403 / 403 on honest replica |
| Bootstrap V0 | head 0, term 1000 (liar's fake term 999 is below honest fencing term) |
| Commit V1 (`tx-1`) | `committed`; heads honest1/2/3 = 1/1/1; state digests = oracle |
| Commit V2 (`tx-2`) | `committed`; heads honest1/2/3 = 2/2/2; state digests = oracle |
| Byzantine participation | 27 GETs served with valid own-key lies, 9 PUTs + 2 DELETEs fake-acked; honest reads unchanged |
| Fencing | validly-signatured stale-term PUT (term 1) → 409 `stale-term`; head stays 2 |
| Kill honest3 (2 honest + 1 liar) | read → `QuorumUnavailable: no signed quorum of 3 agrees for versions`; honest1/2 still head 2, honest3 connection refused |

## Cross-host 4-replica BFT (`evidence/quorum_bft_crosshost_demo.json`)

Four separate Boxd machines (`mitosis-bft1..4`, 1 vCPU/4 GiB each, 120m TTL, destroyed after the
run): three honest `ledger_replica.py` instances with distinct HMAC secrets + controller public
key, and one malicious `ledger_byzantine.py`; all four published through their own HTTPS Boxd
edge proxies with `X-Ledger-Token` (data + separate admin token). `SYNGAMY_CELLS=1024`, 2 nested
Virtax nodes, 119.7 s, Virtax teardown clean.

| Step | Result |
| --- | --- |
| Health before start | all 4 hosts `ok: true` over HTTPS; host 4 `role: byzantine` |
| Forged PUT (no signature / garbage signature) | 403 / 403 on honest host 1 |
| Bootstrap V0 | head 0, term 1000 |
| Commit V1 (`tx-1`) | `committed`; honest1/2/3 `{status: 200, term: 1004, head: 1}`; state digests = oracle |
| Commit V2 (`tx-2`) | `committed`; honest1/2/3 `{status: 200, term: 1009, head: 2}`; state digests = oracle |
| Byzantine host 4 | 30 GET lies signed with its own valid HMAC + 9 PUT / 2 DELETE fake acks; `byzantine_ignored: true` |
| Fencing | validly-signed stale term 1 PUT → 409 `stale-term`; head stays 2 |
| honest3 `/admin/offline` (503) | read → `QuorumUnavailable: no signed quorum of 3 agrees for versions`; honest1/2 still head 2, honest3 503 |
| Admin lifecycle | `/admin/online` restores honest3 after capture |

**Offline cryptographic replay:** all three BFT evidence files archive the controller RSA public
key, every signed write envelope (`signed_records`: 4 in the protocol run, 11 in the nested
Karyogamy run, 11 in the cross-host run) and 3 per-replica signed GET samples
(`response_signing_samples`, using ephemeral demo-only secrets labeled as such).
`scripts/verify_evidence.py` re-verifies every RSA-SHA256 controller signature with OpenSSL and
every HMAC-SHA256 response signature offline — no cluster and no private key needed. The
live-browser FUSION panel has twenty-two tabs (REAL MEIOSIS, PRECOG, SENTINEL and GENETIC were added with v18–v21) and the BFT
views are captured in `docs/fusion-bft.png`, `docs/fusion-bftx.png` (`docs/fusion-sql.png` for SQL).

Honest limit: this is a **single-writer signed-record quorum** (controller-signed writes + 3f+1
signed reads), not full Raft/BFT consensus. The newer 4-host BFT run is cross-host; the older
3-machine cross-host quorum run predates signing.

## FORKBANK SQL (`evidence/sql_demo.json`)

2 nodes × 512 cells × 4 KiB = 4 MiB cluster; typed table `accounts(node,id,balance)`.
T1 `a1−500 / b2+500`, T2 `a1−300 / b3+300`, T3 `a4−700 / b5+700` via SQL transactions; T2 is
rejected as read-write/write-write conflict on `a1` and rebased. SQL DQL after commit:
`SELECT balance a1 = 99237`, `b2 = 100574`, `SELECT SUM(balance) = 102,918,384` (scanned 1024
cells), `SELECT balance a1` at V1 = 99537 (time travel) — all equal arithmetic oracle; V1/V2 KARYOGAMY
digests equal oracle; teardown clean (53.1 s). Replication auth: replica `--token`, `--admin-token`
and `--tls-cert/--tls-key` covered by 6 quorum unit tests. The legacy 3-replica quorum tolerates
one unreachable replica; a 4-replica Byzantine-tolerant signed protocol was added afterwards
(`quorum_bft_demo.json`, `quorum_bft_karyogamy_demo.json`). It is a signed single-writer quorum,
not a full Raft leader-election/log-replication implementation.

## Cold baseline

`python3 demo/cold_baseline.py --workers 4` on the same lab (256 MiB machines, same agent + job):

| Worker | Disk copy | Create → running | Post-go (dataset built) | Ready total | Dataset warm | Run 1 item |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 25.7 ms | 11 837.6 ms | 17 329.0 ms | 29 285.3 ms | 13.99 s | 14.8 ms |
| 1 | 21.2 ms | 11 425.1 ms | 16 990.1 ms | 28 683.0 ms | 13.55 s | 33.0 ms |
| 2 | 28.0 ms | 11 600.1 ms | 16 580.1 ms | 28 749.2 ms | 13.51 s | 18.3 ms |
| 3 | 26.2 ms | 12 290.7 ms | 16 583.5 ms | 28 950.2 ms | 13.52 s | 18.0 ms |

- Cold median ready: **28 950.15 ms**; all four returned `fe3e3786dc183c29723e06a387ea62ae`.
- Warm clone ready p50 in `a6ad3740`: **1904.9 ms** → ~15× faster to ready, no state serialization.
- First touch of inherited COW pages faults from the Point's memory pool, so warm clones' per-item
  compute includes page-fault time; cold workers just wrote their dataset, so their single-item run
  is 15–33 ms. Both are reported; the warm advantage measured is time-to-ready + no rebuild.

## Real SQLite workload (`evidence/sqlite_demo.json`)

Warm VM opens a real in-memory `sqlite3` database: 4,096 accounts, 14 B-tree pages; 4 clones
inherit it through one Point and execute 12 independent items × 8 real `BEGIN IMMEDIATE ... COMMIT`
transfers inside disjoint 64-account partitions.

| Check | Result |
| --- | --- |
| Controller oracle | 12/12 passed; per-item partition digest + partition sum + total = arithmetic oracle |
| Conservation | global total `411,643,720` unchanged in every item/worker |
| Real SQLite | VM engine version `3.46.1`; `CHECK(balance >= 0)` enforced; warm key absent |
| Inheritance proof | 4/4 markers & boot nonces match the warm process; 4 descendant Points captured |
| Timing | forkmap wall **7.33 s**, total elapsed **27.65 s**; teardown 1 machine/5 Points/1 net, errors `[]`; inventory after = all zero |


## SQLite branch merge — SQLITE MEIOSIS (`evidence/sqlite_merge_demo.json`)

Real in-memory SQLite DB (1,024 accounts, engine `3.46.1`), V0 Point; two branches fork from V0
and run real ACID transactions; conflict on account 5 is resolved by merging non-conflicting rows
into V1 and rebasing the conflicting right transaction on V1 into V2. Full ledger:
`evidence/sqlite_merge_ledger/versions.json`.

| Step | Result |
| --- | --- |
| Branch A (`A1–A4`) | real SQLite txns; digest `abd3418a…`; marker/nonce match warm; descendant Point captured |
| Branch B (`B1+B2`) | real SQLite txns; distinct digest `0675f9b9…`; descendant Point captured; branch wall 3.62 s |
| Conflict | account 5: A3 `100185→99485` vs B1 `100185→99785`; resolution prefer-left, rebase right on V1 |
| Merge V1 | fork V0 + CAS SQL patch of 10 rows (A + B2); digest = oracle V1; V1 Point captured |
| Rebase V2 | fork V1 + real SQLite `apply` B1; digest = oracle V2 (`A + B2 + B1`); total `102,909,712` conserved |
| Probes | fresh V1/V2 forks return oracle digests + conserved total + warm markers; 27.2 s; teardown clean; inventory 0 |


## HOT FORKCAST — live SQLite database captured mid-write (`evidence/hot_sqlite_demo.json`)

Warm VM has an in-memory SQLite DB (1,024 accounts) plus a daemon writer thread committing
journal+transfer transactions continuously. Point capture happened while the writer was active
(journal **5 → 16** during 285.6 ms capture). Three clones forked from that Point inherited the
open DB and the resumed writer thread; each continued writing independently.

| Check | Result |
| --- | --- |
| Capture | `writer_kept_writing: true`; `journal_before 5 → journal_after 16`; point `pnt_62f9c530…` |
| Clone 0 | journal `72 → 78` in 250 ms; `PRAGMA integrity_check=ok`; contiguous `1..78`; total conserved |
| Clone 1 | journal `75 → 101`; integrity ok; contiguous; total conserved |
| Clone 2 | journal `71 → 79`; integrity ok; contiguous; total conserved |
| Worlds | 3 distinct status digests; markers + boot nonces match warm process; 3 descendant Points |
| Timing/cleanup | 15.8 s; teardown 2 machines / 4 Points / 2 networks, errors `[]`, inventory 0 |

Honest limit: single-VM SQLite + writer thread, not a multi-node cluster; resume integrity is
verified after capture, not claimed as a universal crash-consistency proof.


## WHAT-IF SQLITE — counterfactual world search (`evidence/whatif_sqlite_demo.json`)

One real SQLite DB (1,024 accounts, total `102,909,712`) forked from V0 into four parallel worlds,
each executing a different real ACID plan; scored by final fee-account balance.

| Plan | Score | Rank | Digest (short) | Point |
| --- | ---: | ---: | --- | --- |
| P3 (winner V1) | **100,087** | 1 | c3a0adae… | `pnt_84f162fc…` |
| P2 | 100,074 | 2 | `b7509c52…` | `pnt_7e88b172…` |
| P1 | 100,027 | 3 | `f6017387…` | `pnt_b74f4002…` |
| P4 | 100,009 | 4 | `cf352b71…` | `pnt_71653f6d…` |

Branches wall **5.67 s**, total **18.5 s**; all 4 digest/total/score + per-txn row changes equal
the oracle; all markers/boot nonces match; fresh fork from winner Point re-reads digest, total,
score and markers; teardown 2 machines / 5 Points / 2 networks, errors `[]`, inventory 0.
`whatif_ledger/versions.json` records V0 → V1 (`selected_plan: P3`, candidates P3>P2>P1>P4).


## CLUSTER SQL — two-node SQLite 2PC + SIGKILL (`evidence/sqlite_cluster_demo.json`)

Two replicated SQLite VMs (1,024 accounts, total `102,909,712`) behind paired Points. Real
`prepare` leaves a SQLite `BEGIN IMMEDIATE` transaction open; `commit` commits; `abort` rolls back.

| Phase | Result |
| --- | --- |
| V0 pair | both replicas digest `6a1a9f62…`; `pnt_0544bb07…` / `pnt_25e7661d…` |
| Crash | prepare T1 on both (row changes = oracle), SIGKILL node A, abort node B → digest back to `6a1a9f62…`, pending cleared, total conserved |
| Retry | fresh pair from V0: prepare both → commit both → V1 digest = oracle (`f3865698…`), markers/nonces inherited |
| V1 pair | `pnt_f9705fcd…` / `pnt_ba93662d…`; fresh forks re-read digest/total/markers |
| Cleanup | 36.7 s; 3 machines / 4 Points / 3 networks, errors `[]`, inventory 0 |


## WHAT-IF EVOLUTION — two generations (`evidence/whatif_evolution_demo.json`)

V0 → 4 real SQLite plans (P1–P4) → winner P3 = V1 Point → 4 new plans (Q1–Q4) → winner Q3 = V2
Point. Eight real ACID runs, all oracle-checked (round 1 wall 5.43 s, round 2 wall 6.97 s; total
25.5 s), all 8 descendant Points distinct; fresh fork from V2 reads digest, total `102,909,712`,
score `100,167` and markers correctly; teardown 2 machines / 9 Points / 2 networks, errors `[]`,
inventory 0; `whatif_evolution_ledger/versions.json` records V0→V1(P3)→V2(Q3).


## ETERNAL MODE — offline replay + negative controls

`python3 demo/replay_server.py --port 4748` (or `make replay`) serves the existing dashboard from
`evidence/` with **no Virtax, no cloud account and no network**: `/api/replay` reports
`runs=10, fusion_tabs=22`; `/api/state` combines `runs.json` + `lineage.json` +
`cold_baseline.json` + `state-snapshot.json`; `/api/fusion` serves all 22 tabs; `POST /api/run`
returns 503 replay mode. Headless Chromium renders `/?tab=cluster` from `127.0.0.1:4748`.

`tests/test_verifier_negative.py` proves the verifier rejects tampered evidence: a clean copy of
`evidence/` passes; changing `sqlite_merge_demo.json` `merge_v1.run.value.digest` or
`hot_sqlite_demo.json` clone `advanced` to false makes `verify_evidence.py` exit non-zero and
report `sqmerge`/`hotfork` failures.


## CLUSTER MULTIVERSE — two isolated 2-node SQLite clusters (`evidence/sqlite_cluster_fork_demo.json`)

V0 pair (`pnt_76a8b22b…` / `pnt_0cb618c6…`) forked into two 2-node clusters:

| Branch | Real 2PC txn | V1 Point pair | Digest |
| --- | --- | --- | --- |
| T1 | `[1→2 500, 3→4 300]` | `pnt_276739d8…` / `pnt_717a17b4…` | `f3865698…` |
| T2 | `[5→6 700, 7→8 200]` | `pnt_4c302e64…` / `pnt_f436b74d…` | `e85ac890…` |

Both branches prepare/commit on both replicas with oracle row changes and markers; all 4 V1
Points distinct; fresh forks from all four re-read oracle digest/total/markers; 42.4 s; teardown
3 machines / 6 Points / 3 networks, errors `[]`, inventory 0.

## RFC 3161 evidence timestamp (`evidence/timestamp.json`)

`scripts/stamp_evidence.py` hashes every evidence file (87 files) into `MANIFEST.sha256`, sends an
RFC 3161 query to DigiCert, and saves the Granted response + metadata. The timestamp covers the
manifest digest at **Dec 25 20:38:44 2026 GMT**, serial `0x6100489C34A8E6DB03B9886848F6B8FC`,
policy `2.16.840.1.114412.7.1`. `verify_evidence.py` checks every manifest hash and runs
`openssl ts -verify -in MANIFEST.tsr -queryfile MANIFEST.tsq -CAfile <local CA>` (locally and in
the guest: **Verification: OK**). Scope: proves the manifest existed at that time, not that the
operator's observations are true; re-stamp with `make stamp` after evidence changes.

## Independent verifier

```
$ python3 scripts/verify_evidence.py
MITOSIS evidence check: 10 runs, 4 lineage nodes, 2 cluster nodes, 4 cluster versions, 3 SIGKILL scenarios, 1 meiosis child, 1 ledger run, 1 quorum run, 3 repeat sets, 1 cross-host quorum run, 1 SQL run, 3 Byzantine BFT runs, 1 SQLite real-workload run, 1 SQLite merge run, 1 hot-fork SQLite run, 1 what-if SQLite run, 1 cluster SQLite 2PC run, 1 what-if evolution run, 1 cluster fork run, 1 real SQLite three-way merge run,
1 PRECOG speculative-futures run, 1 SENTINEL guard-and-bisect run,
1 EVOLVE genetic-search run, 4671 assertions
OK: oracle, proof, lineage, descendant check and cold baseline all verified
```

It rebuilds the 128 MiB dataset from the public seed and independently recomputes every expected
value for 10 runs (24×8 + 36 + 48 = 276 items), checks per-worker attribution/coverage, proof
flags, fault injection records, lineage chain/generation rules, and the baseline item. It runs
inside `tests/test_mitosis.py` (`EvidenceTest`).

## Local tests

```
$ python3 -m unittest discover -s tests -v
... 64 tests ...
Ran 64 tests — OK
```

Covers dataset digest + known vectors, mutation sensitivity, warm info contract, the real agent
HTTP protocol (local subprocess), bad-request handling, helper functions, the evidence verifier,
SYNGAMY arena/agent, KARYOGAMY ledger, FORKBANK SQL parsing, real SQLite job/oracle + merge/hot-fork/what-if/evolve/cluster jobs, the three-way merge algebra (including modify/delete) and the SQLite MEIOSIS job,
the PRECOG predictor/traces/job, the SENTINEL service/guard/bisect/blame, the EVOLVE genes/operators/seeded search and its live birth path through the real job, quorum tests, and verifier negative controls (tampered evidence must fail): majority write/kill,
fencing against a stale writer, intent roundtrip, token/admin auth, TLS with a self-signed CA, and the 4-replica
Byzantine test (liar ignored, forged writes 403, fail closed with 2 honest + 1 liar).

## One-command checks & CI

```sh
make verify      # compile + 64 unit tests + offline verifier (oracles + RSA/HMAC replay + RFC3161)
make bft         # signed 4-replica Byzantine protocol proof (no cluster)
make stamp       # re-hash evidence manifest and request a fresh RFC 3161 timestamp
make replay      # offline replay dashboard from evidence (no cluster/no network)
```

`.github/workflows/verify.yml` runs compile, all 64 tests, the offline verifier, and `scripts/quorum_bft_demo.py`
on every push/PR. It has not run on GitHub yet because the repository has no commits/push — the
same steps pass locally and in the nested lab.

## Browser verification (v2)

Playwright 1.66.1 / Chromium 1260 against `https://mitosis-rig.boxd.sh`:

1. Selected 4 workers / 24 items, toggled **Inject one clone loss**, pressed **Fork & map**.
2. Observed pending → done cards; exactly **1 `.worker-card.has-recovery`** with pink chip
   `♻ healed from injected loss · 2 attempts`; proof body contained `killed after boot` and
   `recovered`; timeline `POINT CAPTURE 128 ms · CLONE READY p50 1.77 s · COMPUTE p50 2.27 s ·
   WALL 6.22 s · VERIFIED 24/24`.
3. Clicked **⇥ Fork descendant** on a replica: lineage cards grew 2 → 3; newest showed
   `GEN 1 · ✓ inherited`, marker `908f944587094076 ✓`, item verified, child Point. Clicked
   **⇥ Fork again → GEN 2**: cards grew 3 → 4; newest showed `GEN 2 · ✓ inherited`, same marker,
   new child Point.
4. Console errors: `[]`; page errors: `[]`. Mobile viewport 390×844: horizontal overflow `0 px`.

## What is not in evidence

- Bare-metal Virtax timings; everything is from the nested lab.
- External host failure or network partitions; fault injection is controller-induced clone loss.
- Multi-tenant or hostile-tenant isolation; network egress is default.
- Automated lineage chaining beyond what the UI/script clicked (four nodes are recorded); no
  prioritization or selection policy over descendants is implemented.
- Independent/provider attestation; operator-collected JSON and screenshots only.

## v18 — REAL MEIOSIS: a true three-way merge of a live SQLite cluster

`evidence/sqlite_meiosis_demo.json` + `evidence/sqlite_meiosis_registry/` (the durable, signed
records of the three honest registry replicas). Recorded 26 Dec 2026 on the nested lab, SQLite
`3.46.1` inside the VMs, 71.9 s.

Two VMs each hold a replica of `accounts(id, balance, tier)` — 1,024 rows, `balance` additive,
`tier` opaque. V0 is the pair `pnt_e4b62fbc…` / `pnt_26b9b394…`.

| Step | Result |
| --- | --- |
| Branch A → V1 | real 2PC commit of `A1 [1→2 500]`, `A2 [5→6 700] + tier(5)=gold`; Points `pnt_69bfa59b…` / `pnt_6a46e34c…` |
| Branch B → V2 | `B1 [5→9 400] + tier(5)=frozen`, `B2 [7→8 200]`; Points `pnt_2443f646…` / `pnt_de309cd7…` |
| Three live reads | forks of V0, V1 and V2 return full row images; the SHA-256 of each image equals the oracle's image (`merge.inputs[*].sha256`) |
| Three-way merge | `merge3` over 2,048 (row, column) pairs: 2,040 unchanged, 3 left, 3 right, **1 delta-compose** (account 5: 100,185 / 99,485 / 99,785 → 99,085), **1 conflict** (tier: gold vs frozen → `theirs` = frozen) |
| Child V3 | compare-and-swap patch of 396 bytes on a fresh fork of V0; digest `957c001c…` = serial oracle; Points `pnt_0b3f3a00…` / `pnt_c6b40561…`; `parents [1, 2]` |
| Controller SIGKILL #1 | commit child killed with signal 9 after staging node A only; a separate process recovers **rolled-back** (staged Point deleted, head stays 2) |
| Controller SIGKILL #2 | killed after both nodes staged; recovery **rolled-forward** — V3 exists with `committed_by: recovery`, honest heads 3/3/3 |
| Probes | fresh forks of both V3 Points: digest, total, `integrity_check = ok`, markers/nonces inherited |
| Branch C → V4, D → V5 | each withdraws from account 20 (60 % and 50 %); D's commit child is SIGKILLed *after* publish and recovery reports **already-committed** |
| Semantic conflict | C leaves 40,296, D leaves 50,370; composed **−10,074**; SQLite answers `CHECK constraint failed: balance >= 0`; outcome `db-rejected`, head stays 5, no V6, nothing staged |
| Registry | 3 honest replicas + 1 Byzantine (`ledger_byzantine.py`): 77 forged reads, 24 fake PUT and 7 fake DELETE acks served, zero effect; forged writes `403`; every stored record keeps its controller signature (`write_sig`) |
| Cleanup | 12 Points kept (V0 + 4 branches + child), 0 orphans, teardown 2 machines / 12 Points / 2 networks, errors `[]`, inventory 0 |

How to read it: `merge.decisions` lists every non-trivial (row, column) decision with base/left/right
and the merged value; `crash[*].commit_child.signal` is 9 and `recovery_result.outcome` is the
recovery decision; `semantic_conflict.commit.rejected.error` is SQLite's own veto.

## v19 — PRECOG: speculative futures for a stateful service

`evidence/precog_demo.json`. Recorded 26 Dec 2026 on the nested lab, 315.4 s. A request is a batch of
40,000 real SQLite transfers plus an exposure report (median 904 ms inside a VM here).

| Stream | Requests | Predicted | Served on a hit | Served on a miss | Longest promoted chain | Discarded universes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| skewed (bursty, drifting hot set, seed 20261226) | 30 | **20** | **median 8.70 ms** (4.58–21.09) | median 981.69 ms | 6 | 64 |
| uniform over 5,000 ids (control) | 14 | 0 | — | median 908.13 ms | 0 | 46 |

- Callers waited 10.9 s in total on the skewed stream instead of 33.9 s had nothing been predicted.
  On the control stream they waited 13.4 s instead of 9.8 s (+37 %): idle universes were resident.
- Speculation cost a median 4.34 s of background time per request (Point capture ≈ 136 ms, fork
  ≈ 1.5–2.2 s to ready, then the batch). 18 of 30 skewed requests were ready within 5 s.
- `steps[*]` records, per request: the predicted list, hit/miss, served time, the batch time inside
  the universe, speculation time, the resulting digest/seq and the oracle checks — all `true`.
- `state.traces.*.requests` are regenerated from the seed by the offline verifier, which also
  re-derives every prediction from the past alone and replays the whole trace sequentially.

## v20 — SENTINEL: transactions for a service that has none, then bisect and heal

`evidence/sentinel_demo.json`. Recorded 26 Dec 2026 on the nested lab, 121.8 s. The service writes a
file, a memory counter and SQLite in a fixed order and cannot roll back. Requests 6, 21 and 33 kill
the process mid-write; 11 and 27 print 25,000 consistently in all three stores; 19 drains account 314
below the 50,000 solvency floor while staying consistent and conserved.

| Phase | Result |
| --- | --- |
| GUARD | 40 requests: 35 futures promoted, 3 crashed futures destroyed, 2 corrupt futures rejected. Reality untouched after every discard and equal to the sequential oracle after every step. Guard cost median 2,052.76 ms per request (fork ready median 1,612.32 ms; the request itself median 119.29 ms). 36 commits — one Point per promotion plus the initial state (capture median 117 ms). |
| AUDIT | HEAD: minimum balance 40,650 < 50,000 — a rule the guard did not know about. |
| BISECT | probes of commits 17 (bad), 8, 13, 15, 16 (good) → first bad commit 17 → request **#19**; 8.0 s. A linear scan would need up to 34 forks. Every probed commit equalled the oracle digest. |
| BLAME | commit 16 → 17: account 314 100,441 → 40,441, account 777 +60,000, accounts 120/121 ±300 — exactly the oracle's difference. |
| HEAL | fork of commit 16 (ready 973 ms), replay of the 18 later requests (1.65 s): minimum balance 99,443, total conserved, stores consistent, `processed` 34, digest equal to the oracle of the history without #19. |
| CONTROL | unprotected: `RemoteDisconnected` at request #6 after 5 requests; the agent never answers again (the cluster still listed the VM as `running`). With crashes patched out: 37 requests, +50,000 minted, minimum balance 40,672, all three stores consistent, `integrity_check = ok`. |
| teardown | 4 machines, 38 Points, 4 networks, no errors; inventory 0 afterwards. |

The offline verifier re-derives every transfer from `MITOSIS/SENTINEL/v1`, replays the guarded
history, checks that each discarded request left reality untouched, re-runs the bisect against the
oracle's own predicate, recomputes the blame rows and the healed digest — 265 assertions.

## v21 — EVOLVE: a genetic search whose individuals are running machines

`evidence/evolve_genetic_demo.json`. Recorded 26 Dec 2026 on the nested lab, 195.4 s: 128 organisms
forked from one ancestor Point (organism ready median 3,707 ms with four forks in flight).

| | Result |
| --- | --- |
| champion | individual #121, generation 8: **54,357** fees |
| random search (64 genomes) | best 48,902 (#37) |
| fitness by generation | 38,857 · 39,335 · 42,566 · 43,163 · 48,545 · 49,744 · 50,951 · 54,357 |
| viability | 117 of 128. Lethal: 2 by `CHECK(balance >= 0)` (#42 "account 93 cannot pay 4439", #53 "account 74 cannot pay 45151"), 9 by the floor — all eleven in the random arm; every evolved organism was viable |
| births | 56 children from `merge3(gamete A, gamete B)` + compare-and-swap patch (first child: 2 delta-compose, 7 left, 7 right, 1,008 unchanged cells; 16 rows patched), then one mutation as guarded SQL; 77 cells composed in total |
| checks | every individual: verdict equal to the oracle, viable ledger digest equal to the oracle's, ancestor process inherited, destroyed without errors |
| offline sweep | 400 other seeds: evolution ahead 375, random ahead 25, median margin 11,007 |
| teardown | 1 machine, 1 Point, 1 network, no errors; inventory 0 |

The verifier replays the seeded search — every genome, crossover mask, zygote and mutation must equal
its own replay, every live verdict must equal the oracle's, each child's merge summary is recomputed
from its parents' oracle images, and the sweep is re-derived (836 assertions).
