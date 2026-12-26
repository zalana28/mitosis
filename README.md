# MITOSIS — git and speculative futures for running machines

**Fork a live machine. Merge two of its futures back together. Answer requests before they arrive.**

[Live dashboard](https://mitosis-rig.boxd.sh) · [Architecture](docs/ARCHITECTURE.md) · [Evidence](docs/EVIDENCE.md) · [Pitch & 3-minute demo script](docs/PITCH.md)

![MITOSIS dashboard](docs/dashboard.png)

### Hackathon submission (Virtax Holiday Hackathon · 21 Dec 2026 – 2 Jan 2027)

- **What it does:** treats a Virtax Point — a snapshot of a whole running machine — as a version
  and execution primitive for live state: branch, three-way merge, crash-safe cluster commit,
  what-if search, speculative pre-execution, a service that runs every request in the future
  first and bisects and rewrites its own history when something still gets through, and evolution
  in which every individual is a running machine. Everything runs on the official `virtax` Python SDK.
- **What is new:** everything in this repository. It was built from scratch during the hackathon
  window (repo initialised 24 Dec 2026); no prior code was reused. v1–v17 were built 24 Dec, the
  real-database merge (v18), PRECOG (v19), SENTINEL (v20) and EVOLVE (v21) on 26 Dec.
- **How to run:** `make verify` (no cluster: compile + 64 unit tests + an offline verifier that
  replays 4,671 assertions over the evidence); `make replay` (the whole dashboard from archived
  evidence, no network); `lab/` (rebuild the live lab on any Linux + KVM host and re-run every demo).
- **Live demo:** [mitosis-rig.boxd.sh](https://mitosis-rig.boxd.sh) runs on a temporary lab that
  auto-destroys at its TTL. Every run is archived under `evidence/`, so the proof outlives the host.
  The FUSION panel has twenty-two tabs (deep links such as `/?tab=precog`, `/?tab=sentinel`, `/?tab=genetic`).

## The idea

A Virtax **Point** freezes a running computer — memory, CPU, disk, every thread — and a machine
started from it resumes exactly there. MITOSIS uses that as version control *and* execution for live
state:

| git, for source code | MITOSIS, for a running machine |
| --- | --- |
| `commit` | capture a Point of a live VM |
| `branch` | fork a machine from a Point (copy-on-write; ~1.9 s to ready in our lab) |
| `merge` (3-way) | **MEIOSIS**: merge two forks over their ancestor, value by value — additive changes compose, the rest become explicit conflicts |
| atomic push | **KARYOGAMY**: publish a cluster version (a pair of Points) through 2PC, a durable intent, crash recovery and a signed 3-of-4 registry |
| "what if?" | **WHAT-IF**: fork several futures of a database, score them, promote the winner — for generations |
| *(no equivalent)* | **PRECOG**: while the service is idle, live in the predicted future; when the request arrives, the universe that guessed right is already finished |
| *(no equivalent)* | **GUARD**: run every request in the future first; one that crashes or corrupts the service dies in a universe that is then destroyed |
| `bisect` | every promotion leaves a Point, so a rule that fails at HEAD can be traced to one request by forking the middle commit — log₂ probes |
| `revert` | fork the last good commit and replay the rest of the history without the culprit |
| *(no equivalent)* | **EVOLVE**: fork = birth, MEIOSIS = crossover, selection = the fittest universes parent the next generation; the database itself vetoes lethal mutants |

Nothing serialises application state. A fork inherits an open SQLite database, a running writer
thread and the Python heap, because it *is* the same process.

## Proof 1 — PRECOG: a service that answers before it is asked

A settlement service (SQLite in RAM) is idle between requests. PRECOG captures it as a Point, forks
one universe per predicted next request and lets each universe **execute** its request — a batch of
40,000 real SQLite transfers, writes included. When the real request arrives, the universe that
guessed right already holds the answer *and* the post-request state: it is promoted to primary. The
others are discarded. There is no rollback and no compensation log, because a speculative write only
ever happened inside a throwaway copy of the machine.

| Request stream (fixed seed) | Predicted | Served on a hit | Served on a miss | Batch execution |
| --- | ---: | ---: | ---: | ---: |
| skewed (bursty, hot set drifts) · 30 requests | **20 / 30** | **median 8.70 ms** | median 981.69 ms | median 904.46 ms |
| uniform over 5,000 ids (control) · 14 requests | 0 / 14 | — | median 908.13 ms | median 653.86 ms |

- A hit is served about **125× faster** than executing its batch. The longest run of consecutive
  promoted universes was **6**; 64 speculative universes were discarded.
- Total time callers waited: **10.9 s instead of 33.9 s** on the skewed stream. The price is
  background work during idle time: a median **4.34 s** of speculation per request.
- Every step's state equals a sequential oracle, so a hit is indistinguishable from having run the
  request in order. The predictor (least-frequent-surprise over the last 8 requests) never sees the
  future; the traces are generated from fixed seeds and the offline verifier regenerates them and
  re-derives every prediction.
- Honest cost: on the unpredictable control stream nothing is predicted and callers waited 37 %
  *longer* (13.4 s vs 9.8 s) because idle universes were resident on the shared host.

![PRECOG: 20 of 30 requests already answered in a forked universe](docs/fusion-precog.png)

Evidence: `evidence/precog_demo.json` · dashboard tab **PRECOG** · `src/mitosis/precog.py`,
`demo/precog_job.py`, `scripts/precog_demo.py`.

## Proof 2 — REAL MEIOSIS: merging two futures of a live database cluster

Two VMs hold a replica each of the same in-memory SQLite database; a cluster version is a **pair of
Points**. From V0, branch A and branch B each commit their own transactions. The child is a true
three-way merge: base, left and right images are **read out of the three live worlds** and decided
value by value.

| Account | base · V0 | left · A | right · B | three-way decision → merged |
| --- | ---: | ---: | ---: | --- |
| 5 · balance | 100,185 | 99,485 | 99,785 | both changed it: deltas commute → **99,085** |
| 5 · tier | standard | gold | frozen | both changed it, not composable → **conflict**, policy picks the fraud hold |

- The merged image equals the serial oracle; the child is born by a compare-and-swap patch on a fresh
  fork of the ancestor (396 bytes for a 2 × 28 KiB database) and published as V3 with `parents [1, 2]`.
- The controller is **really SIGKILLed** during the child's commit — twice. A separate process
  recovers from the durable registry: after one staged node → **rolled-back** (staged Point deleted,
  head unchanged); after both → **rolled-forward** (V3 exists, `committed_by: recovery`).
- **A conflict a text merge cannot express:** branch C withdraws 60 % of account 20 and branch D
  withdraws 50 %. Each is valid alone (40,296 and 50,370); composed they give **−10,074**, and
  SQLite's own `CHECK constraint failed: balance >= 0` vetoes the child. Nothing is published.
- The registry is 4 replicas — 3 honest, 1 Byzantine. The liar served 77 forged reads and 24 fake
  write acks without changing a single read; forged writes got `403`; every stored record keeps its
  controller signature, which the offline verifier re-checks.

![REAL MEIOSIS: three-way decisions, controller crashes, and a merge SQLite refuses](docs/fusion-realmeiosis.png)

Evidence: `evidence/sqlite_meiosis_demo.json`, `evidence/sqlite_meiosis_registry/` · dashboard tab
**REAL MEIOSIS** · `src/mitosis/meiosis.py` (pure, unit-tested merge algebra),
`src/mitosis/sqlite_cluster.py`, `demo/sqlite_meiosis_job.py`, `scripts/sqlite_meiosis_demo.py`.

## Proof 3 — fork, lineage, self-healing

One Python machine loads 128 MiB of state into RAM and stays warm. `Mitosis.forkmap(items,
workers=N)` captures one Point, starts N clones, hands each a slice, and collects independently
verified answers. Every clone resumes the *same warm process* — no pickle, no reload, no cold start —
proves it (same random in-memory marker, same boot nonce, deleted key file absent) and leaves its
final state as a **descendant Point** that can be forked again.

| Run | Clones × items | Point capture | Clone ready p50 | Compute p50 | Wall | Verified | Notes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `a6ad3740` | 4 × 24 | 103 ms | 1.90 s | 2.84 s | 5.75 s | 24 / 24 | baseline + 4 descendants |
| `421a9ccf` | 4 × 24 | 495 ms | 1.92 s | 2.83 s | 6.26 s | 24 / 24 | repeat + 4 descendants |
| `245a0baa` | 6 × 36 | 98 ms | 3.28 s | 3.78 s | 9.34 s | 36 / 36 | 6 descendants |
| `a36e584e` | 4 × 24 | 128 ms | 1.77 s | 2.27 s | 6.22 s | 24 / 24 | **chaos: replica 0 lost → healed** |
| `f42223c1` | 4 × 24 | 563 ms | 2.99 s | 2.33 s | 8.34 s | 24 / 24 | **chaos: replica 0 lost → healed** |
| `1582ef1e` | 8 × 48 | 151 ms | 3.75 s | 8.29 s | 14.41 s | 48 / 48 | **8-way scale run** |
| `82a434de` | 4 × 24 | 493 ms | 2.13 s | 2.48 s | 5.76 s | 24 / 24 | first run, before descendants |

- **Cold vs warm:** a cold worker (fresh VM + rebuild the dataset) is ready in p50 **28.95 s**; a
  warm clone in **1.90 s** — about 15× in this nested lab, with zero serialization.
- **Lineage:** 4 recorded generations of forks-of-forks (GEN 1 → GEN 2, two chains), each answering
  with the inherited memory and leaving its own child Point.
- **Chaos:** with `inject_loss=0` the controller kills clone 0 after boot and re-forks it from the
  same Point; its slice still finishes and `proof.fault_injection` records `recovered: true`.
- **A real database rides along:** in `evidence/sqlite_demo.json` four clones inherit an open SQLite
  database and each runs real `BEGIN IMMEDIATE … COMMIT` transfers (12/12 match the oracle); in
  `evidence/hot_sqlite_demo.json` the Point is captured while a writer thread is committing.

## Proof 4 — SENTINEL: run every request in the future first

The service (`demo/sentinel_job.py`) writes to a file, a counter in memory and SQLite in a fixed
order and cannot roll back — like a lot of real services. MITOSIS gives it transactions anyway:
before reality runs a request, the service is captured as a Point and forked; the request runs in
that one universe; only a future that answers and passes every check (SQLite's own integrity check,
three stores agree, money conserved, exactly one request processed) is promoted. Nothing is ever
rolled back — a failed write only ever happened inside a machine that no longer exists.

Then the part no guard can do: a rule nobody had written down in advance.

| Step | What happened (one recorded run, 122 s) | Where |
| --- | --- | --- |
| GUARD | 40 requests → 35 futures promoted. 3 requests killed the process mid-write: the universe never answered again and was destroyed. 2 requests printed 25,000 *consistently in all three stores*: rejected. Reality was untouched after every discard and equal to the sequential oracle after every step. | `guard.steps` |
| price | 2,053 ms per guarded request, of which 1,612 ms is the fork; the request itself runs in 119 ms | `guard.summary` |
| AUDIT | a rule added later — no account below 50,000 at close of day — fails at HEAD: 40,650 | `audit` |
| BISECT | 36 commits (one Point per promotion). Fork the middle commit, halve the range: **5 probes → request #19**; a linear scan would need up to 34. Every probed commit equalled the oracle. | `bisect` |
| BLAME | the rows #19 changed: account 314 100,441 → 40,441 (−60,000), account 777 +60,000 | `blame` |
| HEAL | fork commit 18, replay the 18 later requests without #19: 1.65 s; minimum balance 99,443; equal to the oracle; passes the audit | `heal` |
| CONTROL | the same trace without MITOSIS: the service **dies at request #6**. With crashes patched out it prints 50,000 and drains an account to 40,672 while every store agrees | `control` |

![SENTINEL: one box per request — promoted, died in its universe, or rejected — then the bisect and the rows it blames](docs/fusion-sentinel.png)

Evidence: `evidence/sentinel_demo.json` · dashboard tab **SENTINEL** · `src/mitosis/sentinel.py`,
`demo/sentinel_job.py`, `scripts/sentinel_demo.py` (≈2 min).

## Proof 5 — EVOLVE: evolution in which every individual is a running machine

A small bank earns fees by moving money between its 128 most active accounts. A **gene** moves an
amount from one account to another and pays a fee to the house; a **genome** has 8 genes; **fitness**
is the house balance, read with a real query. An account below zero is impossible — SQLite's own
`CHECK` refuses the write — and an account below the solvency floor is insolvent. Lethal either way.

Every individual is a machine forked from one ancestor Point. Two arms, same budget, same machines:

- **random search** — 64 random genomes, each expressed in its own fork as guarded SQL;
- **evolution** — 8 founders, then 7 generations of 8 children. A child inherits each locus from one
  of the two fittest parents: each parent's gamete is its *live* image minus the genes not inherited,
  the child is born from a **three-way merge** of the two gametes plus a compare-and-swap patch, and
  one locus mutates — as SQL the database may refuse.

| | Result (one recorded run, 195 s, 128 machines) |
| --- | --- |
| champion | **54,357** in fees, generation 8 |
| random search, same budget | 48,902 |
| fitness by generation | 38,857 → 39,335 → 42,566 → 43,163 → 48,545 → 49,744 → 50,951 → **54,357** (+40 % from the founders) |
| lethal | 11 of 128: 2 refused by `CHECK(balance >= 0)`, 9 by the floor — all 11 in the random arm; **all 64 evolved organisms were viable** |
| born from a merge | 56 children; 77 account cells composed by `merge3` |
| honesty | the seed was fixed before the run (the date), not chosen afterwards; on 400 other seeds run offline, evolution beat random search **375 times** (94 %) |

![EVOLVE: fitness by generation, and the champion's ancestry](docs/fusion-genetic.png)

Evidence: `evidence/evolve_genetic_demo.json` · dashboard tab **GENETIC** · `src/mitosis/evolve.py`,
`demo/evolve_job.py`, `scripts/evolve_genetic_demo.py` (≈3 min). The verifier replays every genome,
crossover mask, mutation and verdict from the seed.

## Everything else that is proven

Each row is one recorded live run on the nested lab, re-verified by the offline verifier, and has
its own dashboard tab. Details and byte counts: `docs/EVIDENCE.md`.

| Version | What it proves | Evidence | Tab |
| --- | --- | --- | --- |
| v3 SYNGAMY | fork → mutate → merge of a 64 MiB cell arena; write-write conflict on cell 11, loser rebased; 0.22 % of state bytes moved | `syngamy_demo.json` | SYNGAMY |
| v4 PLASMOGAMY | transactions across two VMs; read-write OCC across nodes; cluster versions as Point pairs | `plasmogamy_demo.json` | PLASMOGAMY |
| v5 KARYOGAMY | atomic cluster commit: staged Points, fsynced intent, atomic publish; crash → rolled-back / rolled-forward / already-committed | `karyogamy_demo.json` | KARYOGAMY |
| v6 MEIOSIS + SIGKILL | 3-way cell recombination; the commit process is SIGKILLed at three failpoints and recovered by a separate process | `meiosis_demo.json`, `karyogamy_sigkill_demo.json` | MEIOSIS, SIGKILL |
| v7 FORKBANK + SQL | ledger use case: four transfers from one version, two read-write conflicts rebased, V1 → V2 → V3, balance conserved; typed SQL with time travel | `ledger_demo.json`, `sql_demo.json` | FORKBANK, SQL |
| v8 quorum ledger | 3-replica fencing quorum, orphan-Point GC, the same on three separate hosts over HTTPS | `quorum_demo.json`, `quorum_crosshost_demo.json` | QUORUM |
| v9 Byzantine quorum | 4 replicas (3f+1): controller-signed records, per-replica signed reads, strict 3-of-4; a Byzantine liar is outvoted; cross-host run over HTTPS | `quorum_bft_demo.json`, `quorum_bft_karyogamy_demo.json`, `quorum_bft_crosshost_demo.json` | BFT, BFT XHOST, BFT PROTO |
| v10 SQLite + RFC 3161 | a real SQLite workload inside four forks; third-party timestamp over the evidence manifest | `sqlite_demo.json`, `MANIFEST.tsr` | SQLITE |
| v11 SQLite merge | two branches of a real database; row-level conflict, compare-and-swap merge, rebase | `sqlite_merge_demo.json` | SQLITE MERGE |
| v12 HOT FORK | Point captured mid-write (journal 5 → 16 during a 285.6 ms capture); three clones keep writing, `integrity_check = ok` | `hot_sqlite_demo.json` | HOT FORK |
| v13 WHAT-IF | four counterfactual worlds, scored; the winner is promoted to V1 | `whatif_sqlite_demo.json` | WHAT-IF |
| v14 CLUSTER SQL | two-node SQLite 2PC; a node is SIGKILLed while prepared and the survivor aborts cleanly | `sqlite_cluster_demo.json` | CLUSTER SQL |
| v15 EVOLVE | two generations of counterfactual search (eight worlds) | `whatif_evolution_demo.json` | EVOLVE |
| v16 replay + tamper controls | the dashboard runs from evidence alone; tampered evidence makes the verifier fail | `demo/replay_server.py`, `tests/test_verifier_negative.py` | — |
| v17 CLUSTER FORK | a 2-node cluster forked into two isolated 2-node clusters | `sqlite_cluster_fork_demo.json` | CLUSTER FORK |
| v18 REAL MEIOSIS | see Proof 2 | `sqlite_meiosis_demo.json` | REAL MEIOSIS |
| v19 PRECOG | see Proof 1 | `precog_demo.json` | PRECOG |
| v20 SENTINEL | see Proof 4 | `sentinel_demo.json` | SENTINEL |
| v21 EVOLVE | see Proof 5 | `evolve_genetic_demo.json` | GENETIC |

Repeatability (`evidence/repeatability.json`, three independent runs each): forkmap 4 × 24 — wall
7.81 / 8.49 / 10.08 s, all verified; FORKBANK ledger — 49.9 / 58.7 / 60.3 s, invariant conserved
every time; real SIGKILL — 57.5 / 61.1 / 63.0 s, every run recovered `rolled-back → rolled-forward →
already-committed`.

## Is this actually new?

Honest answer, because the rules judge engineering and we would rather be precise than loud.

- **VM forking is not ours.** It is Virtax's primitive, and it has precedents: SnowFlock's VM fork,
  Antithesis's deterministic hypervisor (which forks execution to test many paths), Firecracker /
  Lambda SnapStart snapshots, Android's Zygote warm process.
- **Database branching is not ours either** (Neon, PlanetScale, Turso) — but those branches do not
  merge data back; Dolt merges data, not processes.
- **What we have not seen in an existing system, and built here:** (1) a three-way merge of
  *whole-machine* state with a typed conflict algebra, where the database's own constraints are the
  final judge; (2) crash-safe publication of a merged cluster version through 2PC and a signed
  Byzantine-tolerant registry; (3) speculative pre-execution of state-changing requests in forked
  universes; (4) retrofitting rollback onto a service that has none by running each request in a
  fork first, and tracing a rule that fails later to one request by bisecting a history of Points;
  (5) a genetic algorithm whose individuals are live machine snapshots, with the three-way merge as
  its crossover operator and the database's constraints deciding lethality. "To our knowledge" is the
  strongest claim we make.

## Run it

```sh
make verify     # compile + 64 unit tests + offline verifier (4,671 assertions) — no cluster, no network
make replay     # the full dashboard from archived evidence → http://127.0.0.1:4748
make bft        # signed 4-replica Byzantine protocol proof (rewrites evidence → run `make stamp` after)
```

Needs Python 3.10+ and the `openssl` CLI (signature and timestamp checks). The agent, dashboard,
verifier and merge/predictor libraries are standard library only.

```sh
python3 scripts/verify_evidence.py
# RFC3161 evidence stamp: verified
# MITOSIS evidence check: 10 runs, 4 lineage nodes, 2 cluster nodes, 4 cluster versions,
# 3 SIGKILL scenarios, 1 meiosis child, 1 ledger run, 1 quorum run, 3 repeat sets,
# 1 cross-host quorum run, 1 SQL run, 3 Byzantine BFT runs, 1 SQLite real-workload run,
# 1 SQLite merge run, 1 hot-fork SQLite run, 1 what-if SQLite run, 1 cluster SQLite 2PC run,
# 1 what-if evolution run, 1 cluster fork run, 1 real SQLite three-way merge run,
# 1 PRECOG speculative-futures run, 1 SENTINEL guard-and-bisect run,
# 1 EVOLVE genetic-search run, 4671 assertions
# OK: oracle, proof, lineage, descendant check and cold baseline all verified
```

**On your own Virtax cluster** (Linux + KVM, kernel ≥ 6.17; `pip install virtax==0.1.18`):

```sh
export VIRTAX_API=10.0.2.15 VIRTAX_API_KEY="$(cat path/to/.virtax-state/api-key)"
python3 scripts/precog_demo.py            # ~5 min: writes evidence/precog_demo.json
python3 scripts/sqlite_meiosis_demo.py    # ~1 min: writes evidence/sqlite_meiosis_demo.json
python3 scripts/sentinel_demo.py           # ~2 min: writes evidence/sentinel_demo.json
python3 scripts/evolve_genetic_demo.py      # ~3 min: writes evidence/evolve_genetic_demo.json
```

**Rebuild the recorded lab from zero** (`lab/README.md`): a Boxd machine runs a nested Ubuntu guest
with a single-node Virtax 0.1.16 cluster. The three documented steps took 41 s + 29 s + 52 s on
26 Dec 2026. `lab/run-demos.sh` then re-records every demo in order. The lab is disposable.

## The 2:47 video

A three-minute English film shows the five proofs on the dashboard's own tabs, then the live
dashboard driving the lab (a clone killed after boot, re-forked from the same Point, healed on
attempt 2, a descendant forked twice), then the real `make verify` output and the honest limits.
It is voice-only (local TTS narration, no music). Source, narration text, the director's brief
and the review are in [`video/`](video/): `build.py` generates the 16 HyperFrames scenes from the
measured narration lengths, and `video/renders/mitosis.mp4` is the delivery file produced by
`cd video && python3 build.py && hyperframes render -q delivery -o renders/mitosis.mp4`
(166.93 s, 1920×1080, 30 fps; git-ignored — 97 MB).

## How it works

```
controller ── machine.capture(warm) ──► Point  ── image.point + machine.create ──► clone 0..N
            │                                                                        │
            │  HTTP over the Virtax private network: POST /run {work: [...]}           │ same PID, marker,
            └────────────────────────────────────────────────────────────────────────►│ boot nonce, RAM
                                                                                   ▼
                                                                        machine.capture(clone) ──► descendant Point
```

1. **Warm once.** `worker_agent.py` runs inside a `python:3.12-slim` machine, loads a job module and
   builds its state in RAM (`demo/job.py`: a deterministic 128 MiB dataset; the SQLite jobs: an open
   in-memory database). A random secret is created in RAM, written to `/app/warm.key` and unlinked.
2. **Capture a Point.** `machine.capture(warm, wait=True)` freezes memory + CPU + disk.
3. **Fork.** Each clone starts from that Point on a private Virtax network and resumes the same
   process, with a new hostname and address.
4. **Map, verify, keep a Point.** Clones answer over HTTP; every value is checked against an oracle
   recomputed in the controller; each clone is captured as a descendant Point before removal.
5. **Merge.** `mitosis.meiosis.merge3(base, left, right, columns=…)` decides every (row, column)
   from the three observed values: unchanged / left / right / both-same / delta-compose / conflict
   (policy `ours`, `theirs` or `fail`); modify/delete conflicts included. The child is materialised
   as a compare-and-swap patch on a fork of the ancestor and published through `SqliteClusterCommit`.
6. **Publish atomically.** KARYOGAMY stages one Point per node, fsyncs an intent after each, and
   publishes with a single registry write. Recovery reads only durable state and lands in exactly
   one outcome. The registry is a signed quorum: controller RSA-SHA256 on every write, per-replica
   HMAC on every read, strict 3-of-4 agreement.
7. **Speculate.** `mitosis.precog.LFUPredictor` proposes up to K next requests; each gets a forked
   universe that executes it; a hit promotes that universe, a miss runs on the primary.
8. **Guard, bisect, heal.** `mitosis.sentinel.guard_verdict` decides whether a forked future may
   become reality; `mitosis.sentinel.bisect` finds the first bad commit of the Point history in
   log₂ probes; healing is a fork of the last good commit plus a replay.
9. **Evolve.** `mitosis.evolve.Search` draws every genome, crossover mask and mutation from one
   seeded RNG in a fixed order; a gamete is a parent's live image minus the genes not inherited, the
   child is born from `merge3` plus a compare-and-swap patch, and one mutation runs as guarded SQL.

```python
from mitosis import Mitosis
from mitosis.meiosis import merge3, child_patch
from mitosis.precog import LFUPredictor

m = Mitosis(name="demo")
warm = m.provision_warm("demo/sqlite_meiosis_job.py")
run = m.forkmap(list(range(24)), workers=4, verify=lambda item: oracle(item), inject_loss=0)
assert run["verification"]["ok"] and run["proof"]["fault_injection"]["recovered"]

merge = merge3(base_rows, left_rows, right_rows, columns={"balance": "additive", "tier": "opaque"}, policy="theirs")
updates, expect = child_patch(merge, base_rows)        # apply to a fresh fork of the ancestor

predictor = LFUPredictor(window=8, k=4)
predictions = predictor.predict()                      # only requests that already happened

from mitosis.evolve import Search, gamete, verdict_of
from mitosis.sentinel import bisect, guard_verdict
healthy = guard_verdict(job, future_report, expected_total=total0, expected_processed=n)["healthy"]   # promote only then
found = bisect(lambda k: commit_breaks_the_rule(k), last=len(commits) - 1)   # ⌈log₂(n+1)⌉ probes

search = Search("MITOSIS/EVOLVE/v1/2026-12-26")                  # same seed → same experiment
batch = search.next_batch()                                      # founders; evaluate each in a fork
batch = search.next_batch([{"fitness": x["house"], "valid": True, "lethal": None} for x in batch])   # → baseline
batch = search.next_batch([verdict_of(ledger0, ind) for ind in batch])                         # → generation 2 …
```

## Honest limits

This is a working lab experiment, not a product claim.

- **Nested lab.** All timings come from Virtax 0.1.16 running inside a QEMU/KVM guest on a Boxd VM
  (8 vCPU / 32 GiB, Frankfurt), driven by the official SDK 0.1.18. They are slower than bare metal
  and are not Virtax benchmarks. What matters is the internal comparison (cold vs warm, hit vs miss).
- **Single-node cluster.** One Virtax worker; no live migration, no cross-host redundancy, nothing
  survives the host dying. The cluster version is atomic in the registry and in the Points, not as a
  hardware-simultaneous snapshot of several VMs (nodes are quiescent while staged).
- **PRECOG.** Speculation pays only when idle time covers fork + execution (a median 4.34 s per
  request here; 18 of 30 universes were ready within 5 s). In the recording the request arrives as
  soon as speculation finishes — the best case. A promoted universe has a new network identity, so a
  front proxy must re-route and open connections do not migrate. The predictor is a simple
  frequency model; on an unpredictable stream nothing is gained and the resident universes cost host
  capacity (callers waited 37 % longer on the control stream). The batch is CPU-bound SQLite work
  chosen so an oracle can replay it.
- **SENTINEL.** The guard can only check rules written before the request arrives, and it costs a
  fork per request (2.05 s here, 17× the request itself; it buys atomicity, not speed). The audit
  rule in the recording was written by us after the fact, as happens in real incidents — the
  demonstration is the bisect and heal, not the discovery. When the process died, the cluster still
  listed the VM as `running`; the evidence of death is the closed connection and an agent that never
  answers again.
- **EVOLVE.** It is a small problem chosen so an oracle can replay it, not an optimiser anyone should
  deploy; the parameters were tuned offline for a landscape where lethality happens and evolution
  still wins most of the time (94 % of 400 seeds — the other 25 are in the evidence). Fitness is a
  toy fee sum, mutation is crude, and the random arm is the only baseline.
- **MEIOSIS.** The merge is schema-aware: each column must be declared additive or opaque, and the
  conflict policy is explicit. The patch format carries no row deletions. A "semantic conflict" is
  whatever the database's constraints can express. Earlier merge engines (v3–v6) run on a
  purpose-built cell arena; only v18 merges a real database schema.
- **The registry is not Raft or PBFT.** It is a single-writer register with signed writes, signed
  reads and fencing terms. It tolerates one Byzantine replica among four; with two faults it fails
  closed rather than make progress. There is no leader election and no replicated log.
- **Trusted lab.** The controller holds the Virtax API key; no multi-tenant isolation or untrusted
  writer hardening is claimed.
- **Not benchmarked** against Ray, containers or any other system; no bare-metal numbers.
- Descendant Points and speculative universes hold copy-on-write memory and disk until torn down.

## Repository layout

```
mitosis/
├─ README.md
├─ docs/                  architecture, evidence index, pitch + demo script, use case, v3–v6 blueprints, screenshots
├─ src/mitosis/
│  ├─ client.py           controller: provision_warm, forkmap, fork_point, proof, teardown
│  ├─ worker_agent.py     zero-dependency HTTP agent running inside every VM
│  ├─ meiosis.py          value-based three-way merge (pure, unit-tested)
│  ├─ sqlite_cluster.py   replicated SQLite VMs, Point pairs, KARYOGAMY commit for them
│  ├─ precog.py           LFU predictor + deterministic request traces
│  ├─ sentinel.py         guard verdict, bisect over a Point history, blame
│  ├─ evolve.py           genes, gametes, seeded search, the evolution oracle
│  ├─ syngamy.py / plasmogamy.py / karyogamy.py   fork-merge engines, 2PC + recovery
│  ├─ forkbank.py         FORKBANK SQL subset
│  └─ quorum_ledger.py / ledger_crypto.py          signed quorum client, RSA + HMAC
├─ demo/                  jobs (128 MiB dataset, arenas, SQLite, PRECOG, SENTINEL, EVOLVE), live server, replay server
├─ web/                   dashboard (vanilla HTML/CSS/JS, no dependencies)
├─ lab/                   Boxd → nested Ubuntu → Virtax, dashboard start, run-demos.sh
├─ tests/                 64 unit tests, no cluster needed
├─ scripts/               one live proof per experiment + offline verifier + RFC 3161 stamping
├─ video/                 the 2:47 hackathon film: HyperFrames project, build.py, narration, SPEC/REVIEW
└─ evidence/              every recorded run, ledgers, registries, MANIFEST + RFC 3161 timestamp
```

The only external dependencies are Virtax itself (cluster + official Python SDK) and Python's
standard library; the `openssl` CLI is used to verify signatures and timestamps.
