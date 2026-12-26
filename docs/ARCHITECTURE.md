# MITOSIS architecture

## Components

| Piece | Where it runs | Role |
| --- | --- | --- |
| `Mitosis` (`src/mitosis/client.py`) | controller host (inside the lab) | Owns the warm machine, captures Points, forks clones (`forkmap`), hatches descendants (`fork_point`), runs the oracle, records proof, retries lost clones |
| `worker_agent.py` | inside every Virtax machine | Loads a job, builds warm state, serves `/health` and `/run` over HTTP |
| `demo/job.py` | inside every Virtax machine + oracle copy in controller | 128 MiB deterministic dataset, `solve(state, item)` |
| `demo/server.py` | controller host | Live dashboard, `/api/state`, `/api/run`, `/api/lineage`, `/api/fusion`; spawns `forkmap` in a thread |
| `demo/replay_server.py` | anywhere | The same dashboard from `evidence/` alone: `/api/replay`, `/api/state`, `/api/fusion`; POSTs return 503 |
| `web/` | browser | Vanilla HTML/CSS/JS control room |
| `demo/cold_baseline.py` | controller host | Measures fresh-VM cold workers for comparison |
| `lab/` | Boxd machine → nested guest → Virtax | Bootstrap the disposable cluster |

The controller is a single Python process using the official **`virtax` Python SDK** (PyPI
0.1.18) against a **Virtax 0.1.16** single-node cluster. No patched Virtax components, no host
services, no custom guest images.

## Lab topology

```
Boxd machine "mitosis-rig"  (8 vCPU / 32 GiB, Ubuntu 24.04, /dev/kvm, Frankfurt)
└─ QEMU nested guest (Ubuntu 26.04.1, 8 vCPU / 20 GiB RAM / 60 GiB disk, kernel ≥ 6.17)
   └─ Virtax 0.1.16 single-node cluster
      ├─ ctl-0       control plane   (10.255.255.251, API on 10.0.2.15:7400)
      ├─ worker-0    VMM + storage   (10.255.255.249, pool file 34 GiB)
      └─ ingress-0   eBPF ingress    (10.255.255.250)
```

Why nested: the Boxd machine's own kernel is a custom `6.18.0-boxd1` build without headers, and
Virtax's worker builds its host module through DKMS against the running kernel. The nested
Ubuntu 26.04 guest has a generic kernel with headers, so the single-node installer works there.
Everything in `lab/` exists to create that nested guest, install Virtax, and expose the
dashboard. The VM-to-controller traffic in the demo uses Virtax **private network addresses**
(10.64.0.0/10), not ingress ports.

## `provision_warm`

```
network.create(name, labels={"app":"mitosis","mitosis.role":"warm", ...})
image.oci("docker.io/library/python:3.12-slim", labels=...)
machine.create(image,
    cpus=1, memory=256 MiB,
    command=["/bin/sh"],
    args=["-c", "while [ ! -f /app/go ]; do sleep 0.05; done; exec python3 -u /app/worker_agent.py"],
    devices=[NetDevice(network=network.id, name="main")])
machine.until(machine, "running")             → Placed with devices, including main address
fs.write("/app/worker_agent.py", ...)
fs.write("/app/job.py", ...)
fs.write("/app/go", b"1")                     → the shell starts the agent
wait_health(address, 8000, timeout=60 s)      → /health JSON
```

The warm machine keeps running. Its `health` record (marker, nonce, dataset digest) is stored in
`self.warm` and embedded in every run record.

## `forkmap(items, workers=N, verify=fn, on_event=fn)`

1. `point = client.machine.capture(warm_machine_id, name, labels, wait=True)`
   → measured as `point.capture_ms`.
2. Items are split round-robin into `workers` buckets.
3. A `ThreadPoolExecutor` starts one task per worker. Each task creates **its own** SDK client
   (`virtax.Client()`), then:
   - `from_point = client.image.point(point.id)` — copies the Point's boot disk as a COW disk and
     waits for it (`image_point_ms`);
   - `client.machine.create(from_point, name=..., devices=[NetDevice(network=warm_network, name="main")], labels=...)`
     (`create_ms`);
   - `client.machine.until(clone, "running")` — reads the private address from the `Placed`
     shape (`running_ms`);
   - polls `GET http://<address>:8000/health` every 20 ms (`health_ms`; `ready_ms` is the total
     from task start to healthy);
   - checks `/app/warm.key` with `client.fs.stat` (the clone's filesystem view);
   - posts its bucket to `POST /run`; response includes per-item values, per-item compute ms,
     marker, boot nonce, data sha (`run_ms` = HTTP round trip);
   - captures a **descendant Point** from the clone
     (`client.machine.capture(clone, wait=True)`, `descendant_capture_ms`);
   - releases the clone: `machine.stop(force=True, wait=True)` → `machine.remove(disks="all")`
     (`cleanup_ms`, in a `finally` block).
4. The controller flattens the results in original item order and calls `verify(item)` for each.
   The demo verifier is an independent implementation: regenerate the dataset from the seed and
   run the same hash chain. Timing of verification is recorded separately (not in `wall_ms`).
5. Proof fields are computed from per-worker records and the warm health; the full run record is
   returned and persisted by the dashboard (`evidence/run-<id>.json`, `evidence/runs.json`).

### Timing definitions

| Field | Definition |
| --- | --- |
| `point.capture_ms` | one `machine.capture(... wait=True)` RPC |
| `image_point_ms` | `image.point(point)` → boot disk copy + wait |
| `create_ms` | `machine.create(from_point)` RPC |
| `running_ms` | `machine.until(clone, "running")` |
| `health_ms` | from `until` return until first `GET /health` answers |
| `ready_ms` | task start → healthy (includes image.point + create + until + health) |
| `run_ms` | HTTP request body write → full response read |
| `descendant_capture_ms` | `machine.capture(clone, wait=True)` after the run |
| `cleanup_ms` | stop + remove of the clone |
| `wall_ms` | capture start → all worker tasks finished (before flatten/verify) |

`timings` holds `n / min / median / max` per field over successful workers.

## Worker agent protocol

`worker_agent.py` (stdlib only) is uploaded to `/app/worker_agent.py` before the machine starts
the real command. It:

- loads `/app/job.py` via `importlib`, calls `warm()` once, and keeps returned state in RAM;
- serves a `ThreadingHTTPServer` on `0.0.0.0:8000`.

| Route | Request | Response |
| --- | --- | --- |
| `GET /health` | — | `{ok, service, pid, hostname, warm_seconds, uptime_seconds, now, boot_nonce, memory_marker, data_bytes, data_sha256, gen_ms, boot_epoch, warm_key_on_disk}` |
| `POST /run` | `{"work":[{"index":int,"item":any},…]}` ≤ 8 MiB | `{results:[{index,value,ms}], ms, marker, boot_nonce, data_sha256, pid, hostname}` |

Errors: malformed JSON / too-large body / non-list `work` → HTTP 400. Unknown route → 404.
The agent never accepts a job from a client; code is uploaded by the trusted controller before
the first request.

### Job contract (`demo/job.py`)

```python
warm() -> state            # expensive setup, executed once per machine
info(state) -> dict        # JSON-safe metadata merged into /health /run
solve(state, item) -> any  # JSON-serialisable result for one item
```

The demo job's `warm()`:

- builds `DATA = shake_256(b"MITOSIS/v1/warm-dataset").digest(128 MiB)`;
- generates a random 32-byte secret, writes it to `/app/warm.key`, then `os.unlink`s it;
- computes `data_sha256`, `memory_marker = sha256(secret)[:16]`, random `boot_nonce`;
- returns `{data, secret, nonce, …}` — the 128 MiB dataset exists only in RAM.

`solve(state, item)` hashes a 4 MiB window of `DATA` plus 8 chained 256 KiB windows with
`blake2b` keyed by `sha256("MITOSIS:" + item)`. The controller can recompute every answer from
the public seed without any VM.

## What the proof checks actually establish

| Check | Establishes | Does not establish |
| --- | --- | --- |
| `markers_match` | every clone's `/health` carries the same marker from the secret created before the Point | that the controller itself is honest |
| `boot_nonces_match` | all clones report the same boot nonce created at warm startup — consistent with resuming the same process | absolute proof against a malicious controller fabricating JSON |
| `warm_key_absent` | `fs.stat` through Virtax reports `Missing` for `/app/warm.key` inside every clone; the secret cannot be read from disk | that no other copy exists anywhere |
| `verification.ok` | every returned value equals the controller's independent calculation from `SEED` | anything about general workloads beyond `solve` |
| `descendant_points` | every clone produced a ready descendant Point before removal | that every descendant was re-forked (four are in `evidence/lineage.json`; one older re-fork is `evidence/descendant_check.json`) |
| `fault_injection` | an injected post-boot clone loss happened and a fresh clone from the same Point finished that worker's slice | that external host failures are covered |

These are operator-side proofs in a trusted lab, not third-party attestations. No provider
attestation is claimed. The public dashboard shows them live from the same run records.

## Descendant Points

After `POST /run` returns, the clone is still running with its warm state plus any computed
state. `machine.capture(clone, wait=True)` freezes it into a Point named
`<run>-w<idx>-descendant`, labelled with the run. The clone is then destroyed. Descendants stay
in the cluster (and are listed in `proof.descendants`) until `Mitosis.teardown()` is called or the
dashboard restarts, at which point all `app=mitosis` points/machines/networks/disks are removed.
They are the "output = live state" half of the primitive: a later `machine.create(from=image.point(descendant))`
continues from the clone's post-compute memory instead of recomputing it.

## Concurrency and resource notes

- Each worker task uses its own `virtax.Client()` gRPC connection; only immutable IDs are shared.
- One Point per run; one clone per worker; all clones share the warm machine's private network
  (unique addresses auto-assigned by Virtax).
- Machine size is 256 MiB / 1 vCPU for both warm and clones; the 128 MiB Python `bytes` dataset
  leaves room for the interpreter and per-request buffers. 512 MiB works too but boots slightly
  slower in the nested lab.
- Clones are destroyed immediately after descendant capture; the warm source and Points remain.
- A failed worker is retried once from the same Point (`max_attempts=2`); if that fails too it
  produces an `error` record and `proof.all_workers_ok=false`. Cleanup runs in `finally`.
- The dashboard allows 1–16 workers and 1–64 items; the live UI defaults to 6 workers / 36 items.

## Failure model and limits

- Single-node Virtax: one worker, no live migration, no multi-node durability.
- Timing is from a nested QEMU guest inside a Boxd VM; absolute values are not Virtax bare-metal
  performance claims.
- First touch of inherited COW pages faults from the Point's memory pool, which shows up in
  per-item compute times for fresh clones.
- The state is a synthetic deterministic dataset so the oracle can be independent; replacing
  `demo/job.py` is the extension point for real workloads.
- Trusted lab: controller holds the API key and uploads code; no untrusted-tenant or egress
  isolation claim (network egress is left at Virtax's default here).
- The Python SDK version (0.1.18) is slightly newer than the cluster (0.1.16); only the calls
  listed above are exercised.


## v2 additions: lineage, chaos, independent verifier

### `fork_point(point_id, item=…, verify=…)` — the lineage primitive

```
create fresh network (labels app=mitosis, role=lineage)
image.point(point_id)                      # copy boot disk + wait
machine.create(start, name, net="main")    # new machine carries on from the Point
until running → private address → wait /health
fs.stat("/app/warm.key")                   # must be Missing
POST /run {work:[{index:0, item}]}         # one oracle-checked item (optional)
machine.capture(machine, wait=True)        # the fork's own child Point
cleanup: stop + remove machine, remove network
```

Record fields (`kind: "lineage"`): `id`, `generation`, `origin`, `parent_point`, `child_point`,
`machine_id`, `address`, `ready_ms`, `run_ms`, `marker`, `marker_ok`, `boot_nonce`, `boot_nonce_ok`,
`warm_key_absent`, `item`, `value`, `verified`, `descendant_capture_ms`, `cleanup_ms`, `error`.
The server assigns `generation = parent.generation + 1` when `parent_point` matches an existing
node's `child_point`, else `1`. `POST /api/lineage` stores each node in `evidence/lineage.json`
and the UI's **Fork descendant** / **Fork again → GEN N** buttons call it. The child Point stays in
the cluster so the next generation can fork from it; old Points are removed by `teardown()` at
server restart, so lineage history survives as evidence but stale cards may fail to re-fork.

### Fault injection and recovery (`inject_loss=K`)

`forkmap(..., inject_loss=K)` changes only worker K's first attempt: after `/health` succeeds
(and `worker_ready` is emitted), the worker calls `machine.stop(clone, force=True, wait=True)`,
emits `worker_lost`, and raises `InjectedLoss: clone lost after boot`. The per-attempt `except`
cleans the dead machine, appends its record to `previous_attempts`, emits `worker_retry`, and the
attempt loop creates a *new* clone from the same Point (`…-wK-a1`), waits for health, runs the
same item bucket, captures its descendant, and returns. The final worker record has
`attempts: 2`, `recovered: true`, `previous_attempts: [{machine_id, address, ready_ms, error}]`.
`proof.fault_injection` reports `{requested, worker, triggered, lost_machine_id, recovered,
recover_attempts}`. The lost clone's ID differs from the healed clone's ID; both share the same
marker and boot nonce, which is the point: the Point is a reusable template.

### Independent verifier

`scripts/verify_evidence.py` (no cluster; it shells out to the `openssl` CLI for signatures and
the RFC 3161 check) rebuilds the 128 MiB dataset from the public seed and checks, with 4,671
assertions over current evidence (runs, lineage, SIGKILL, meiosis, ledger, SQL, SQLite, 3/4-replica
quorum, BFT, the real three-way merge, PRECOG, SENTINEL, EVOLVE, RFC3161):

For the v3–v6 engines see the dedicated blueprints (v7–v21 are described in `README.md` and `EVIDENCE.md` and rendered by the FUSION panel): `BLUEPRINT-v3-SYNGAMY.md`,
`BLUEPRINT-v4-PLASMOGAMY.md`, `BLUEPRINT-v5-KARYOGAMY.md`, `BLUEPRINT-v6-MEIOSIS.md`, and
`USE-CASE-FORKBANK.md`.

- every `run-*.json`: 24/24 / 36/36 / 48/48 expected values equal `job.solve(oracle, item)`;
  result order, per-worker attribution, coverage; proof marker/nonce/absent-key; descendant
  presence; `fault_injection` triggered+recovered with one recovered worker and a previous attempt.
- every `lineage.json` node: marker/nonce belong to a recorded warm generation, `marker_ok`,
  `boot_nonce_ok`, `warm_key_absent`, item verified against the oracle, child Point present, and
  generation equals parent generation + 1 (or 1 for a root).
- `descendant_check.json` and `cold_baseline.json` values against the same oracle.

`tests/test_mitosis.py::EvidenceTest` runs this verifier as part of `unittest discover`.

### Timing semantics for v2

- `ready_ms` on a recovered worker is measured from that attempt's start (so it is a warm-clone
  time, not including the lost attempt); `attempts` and `previous_attempts` carry the loss.
- `wall_ms` includes the extra retry (chaos runs are ~1–2 s slower than identical non-chaos runs).
- 8 × 48 run (`1582ef1e`): capture 150.6 ms, ready p50 3.75 s, compute p50 8.29 s, wall 14.41 s.
  Eight clones share the nested 8-vCPU host; compute p50 rises with contention. No linear-scale
  or speedup claim is made.

## Later engines (v10–v21)

The design above is the fork-map core. Everything after it composes the same three moves — capture a
Point, fork machines from it, capture the result — around real state.

| Module | What it adds |
| --- | --- |
| `demo/sqlite_job.py`, `sqlite_merge_job.py`, `hot_sqlite_job.py`, `whatif_sqlite_job.py`, `sqlite_cluster_job.py`, `sqlite_meiosis_job.py`, `precog_job.py`, `sentinel_job.py`, `evolve_job.py` | warm state becomes an open in-memory SQLite database (some with a live writer thread); commands are real SQL transactions, compare-and-swap patches and 2PC primitives (`prepare`/`commit`/`abort`) |
| `scripts/*_demo.py` | one recorded live proof per experiment; each provisions its own resources, writes `evidence/` and tears down |
| `src/mitosis/meiosis.py` | `merge3`: a value-based three-way merge. Every (row, column) is decided from base/left/right: unchanged, left, right, both-same, delta-compose (additive columns), or a conflict that needs an explicit policy (`ours`/`theirs`/`fail`); modify/delete conflicts included. `child_patch` turns a merge into a compare-and-swap patch against the ancestor. |
| `src/mitosis/sqlite_cluster.py` | `SqliteCluster` (replicated SQLite VMs; a cluster version is a pair of Points) and `SqliteClusterCommit`, KARYOGAMY for it: stage each node from the base Point with real SQL, fsync the intent per node, publish atomically, recover after a controller crash; a stage the database refuses is `db-rejected` and nothing is published |
| `src/mitosis/precog.py` | `LFUPredictor` (sees only past requests) and seeded request traces; the live controller is `scripts/precog_demo.py` |
| `src/mitosis/sentinel.py` | `replay` (the sequential oracle of a request history), `guard_verdict` (may a forked future become reality?), `audit_verdict`, `bisect` (first bad commit of a monotone Point history in ⌈log₂(n+1)⌉ probes) and `blame` (row difference between two commits); the live controller is `scripts/sentinel_demo.py` |
| `src/mitosis/evolve.py` | a genetic search whose individuals are machines: genes and genomes, the oracle (`image`, `express`, `develop`, `evaluate`), operators (`gamete` = a parent's live image minus the genes not inherited, `mutate`, `mutation_transfers`), and `Search` — one seeded RNG drawn in a fixed order, so the verifier can replay every genome, mask, mutation and verdict; `offline_sweep` runs the experiment on other seeds; the live controller is `scripts/evolve_genetic_demo.py` |
| `scripts/ledger_replica.py`, `ledger_byzantine.py`, `src/mitosis/quorum_ledger.py`, `ledger_crypto.py` | the registry: signed writes (controller RSA-SHA256, persisted with the record), signed reads (per-replica HMAC), fencing terms, strict 3-of-4 agreement; one deliberately Byzantine replica for tests |
| `scripts/stamp_evidence.py` | hashes every evidence file into `MANIFEST.sha256` and gets an RFC 3161 timestamp for it |
| `demo/replay_server.py` | serves the dashboard from `evidence/` with no cluster and no network |

**Failure model of a cluster commit.** The registry write and the Points are the durable facts. If
the controller dies after one staged node, recovery deletes that Point and clears the intent
(rolled-back); after both nodes are staged, recovery publishes (rolled-forward); after publication it
only clears the intent (already-committed). Atomicity is in the registry plus the Points: the nodes
are quiescent while they are staged, and the two Points of a version are captured one after the other,
not as a hardware-simultaneous snapshot.

**What PRECOG guarantees.** A hit is only counted when the promoted universe's receipt carries the
next sequence number and the whole database equals the sequential oracle afterwards; the following
request — hit or miss — runs on top of that state. Speculative writes never leave their universe
(private copy-on-write machine on a private network); discarding a universe is a plain destroy.
