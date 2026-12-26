# MITOSIS — pitch, video script, judge Q&A

## One sentence

**MITOSIS gives a running machine what git gives source code — and then lives in its future: it forks
live VMs from Virtax Points, merges two futures of a real database cluster with a true three-way
merge, publishes the result through crash-safe 2PC and a Byzantine-tolerant registry, answers
requests before they arrive by promoting the universe that has already executed them, gives any
stateful service transactions by running each request in a forked future first, and bisects a
history of Points to find — and undo — the request that broke a rule nobody had written down —
and runs evolution in which every individual is a running machine.**

## The 15-second version, for a judge in a hurry

| Claim | Where it is proven |
| --- | --- |
| A request that takes 904 ms was answered in **8.7 ms**, 20 times out of 30, because a forked universe had already executed it | `evidence/precog_demo.json`, tab **PRECOG** |
| Two branches of a live database cluster were merged value by value: account 5's two changes composed (100,185 / 99,485 / 99,785 → **99,085**), its two status decisions could not and became an explicit conflict | `evidence/sqlite_meiosis_demo.json`, tab **REAL MEIOSIS** |
| A merge that is arithmetically fine but impossible (−10,074) is vetoed by **SQLite's own CHECK constraint** | same file, `semantic_conflict` |
| The controller was **SIGKILLed** mid-commit; a separate process recovered rolled-back, then rolled-forward | same file, `crash` |
| A service that cannot roll back survived **3 requests that kill it mid-write and 2 that corrupt it** — each ran in a universe that was then destroyed; when a later rule failed, **5 forks** found the one request out of 35 and the history was rewritten | `evidence/sentinel_demo.json`, tab **SENTINEL** |
| A genetic algorithm whose individuals are **128 running machines**: the merge is the crossover, SQLite's own CHECK kills lethal mutants; the champion earned **54,357** fees against 48,902 for random search at the same budget | `evidence/evolve_genetic_demo.json`, tab **GENETIC** |
| 64 unit tests + an offline verifier with **4,671 assertions** over evidence stamped with an RFC 3161 timestamp | `make verify` |

## Why it is hard, and what it does with Virtax

The rules judge three things: what an entry does with virtax, how hard the problem is, and how well
it is built.

| Judging axis | MITOSIS |
| --- | --- |
| What it does with Virtax | Points of running machines (`machine.capture`); machines started from Points on private networks (`image.point`, `machine.create`, `machine.until`); files through the Virtax FS API; inventory and cleanup. Twenty-one recorded proofs: fork-map, lineage, chaos, fork-merge engines, 2PC with real SIGKILL recovery, a signed quorum (including four separate hosts over HTTPS), forks of a real SQLite database — including one taken while a writer thread was committing — what-if search, cluster forks, a three-way merge of a database cluster, speculative futures, and a service that runs every request in a forked future first and bisects its own history, and a genetic search with 128 machine individuals. |
| How hard the problem is | Resuming a live process in a fresh VM and proving it; making every clone leave a live Point; merging two diverged machine states with a typed conflict algebra; publishing a multi-VM version atomically under controller crashes and a lying replica; pre-executing state-changing requests in throwaway universes and proving the result equals sequential execution; giving a three-store service atomicity it does not have, and tracing a rule that fails later to a single request with a logarithmic number of forks. |
| How well it is built | A small library (`client`, `meiosis`, `sqlite_cluster`, `precog`, `sentinel`, `evolve`, `syngamy`, `plasmogamy`, `karyogamy`, `quorum_ledger`) with a zero-dependency agent and dashboard; 64 unit tests that need no cluster; an independent offline verifier that recomputes every oracle from scratch, replays RSA/HMAC signatures and checks the RFC 3161 stamp — with negative tests proving tampered evidence fails; the dashboard runs from evidence alone; the lab rebuilds from documented scripts. |

## 3-minute video script (target 2:50)

| Time | Shot | Voice-over |
| --- | --- | --- |
| 0:00–0:18 | Terminal on the lab: `python3 scripts/precog_demo.py` finishes with `ok: true`. Cut to the dashboard, tab **PRECOG**: the strip of boxes fills with ✓. | "This server answered a request in 8.7 milliseconds. The request takes 900. It could do that because while it was idle, it had already lived that future." |
| 0:18–0:40 | Diagram: live service → Point → four universes, each executing one predicted request; one is promoted, three fade out. Overlay the results table. | "MITOSIS captures the running service as a Virtax Point and forks one universe per prediction. Each universe executes its request — real SQLite writes. When the request arrives, the universe that guessed right is promoted; the others are discarded. Twenty of thirty requests were already done. On an unpredictable stream none were — we show that control too." |
| 0:40–1:08 | Tab **REAL MEIOSIS**: the table of touched accounts (base / left / right / decision). Highlight account 5. | "The same primitive gives a running database what git gives code. Two branches of a two-node SQLite cluster. We read all three worlds and merge them value by value: both branches moved account 5's balance, so the deltas compose. Both changed its status, differently — that is a conflict, and a policy decides. The merged image equals the serial oracle." |
| 1:08–1:26 | Same tab, lower table: the two SIGKILL rows (rolled-back, rolled-forward). Then the semantic-conflict line. | "The controller is really killed mid-commit — a separate process recovers. And here is a conflict a text merge can never have: each branch is valid alone; together they overdraw the account — and SQLite itself vetoes the child." |
| 1:26–1:34 | Registry line: 3 honest + 1 Byzantine; 77 forged reads, 0 effect; forged writes 403. | "The version registry tolerates a lying replica: every write is signed by the controller, every read by the replica, and a strict three of four must agree." |
| 1:34–2:04 | Terminal: `python3 scripts/sentinel_demo.py` → `ok: true`. Tab **SENTINEL**: the strip of 40 boxes (✓ promoted, ✕ died, ! rejected), the bisect table, the blamed row. | "This service writes a file, a counter and a database, in that order, and cannot roll back. So before reality runs a request, MITOSIS runs it in a forked future. Three requests kill the process — they died in universes we then destroyed. Two printed money, consistently — rejected. Nothing was rolled back, because nothing bad ever happened here. Then a rule nobody had written down fails at the end of the day. Five forks — bisect — find the one request out of thirty-five, and the history is replayed without it. The same service without MITOSIS died at request six." |
| 2:04–2:22 | Tab **GENETIC**: the generation table filling downwards, then the champion's ancestry (A/B strings). | "Because a fork is cheap, you can run evolution where every individual is a machine. Eight founders, seven generations, a hundred and twenty-eight organisms. The crossover is our merge; lethal mutants are rejected by SQLite itself. The champion earns eleven percent more than random search — same budget, same machines." |
| 2:22–2:40 | Live dashboard: **4 workers / 24 items**, toggle **Inject one clone loss**, **Fork & map**. Replica 0 LOST → HEALED. Click **⇥ Fork descendant** → GEN 1, then GEN 2. | "Underneath all of it: one warm machine, forked into clones that resume the same process — same memory marker, same boot nonce. I killed replica 0; it was re-forked from the same Point and finished its work. A cold worker takes 29 seconds to be ready here; a warm clone, 1.9." |
| 2:40–2:50 | Terminal: `make verify` → 64 tests OK, verifier line with 4,671 assertions, `RFC3161 evidence stamp: verified`. Then `make replay` serving the dashboard with no cluster. | "Build quality: every number you just saw is re-derived offline by a verifier — oracles, signatures, the timestamp — and tampered evidence makes it fail. The dashboard runs from the evidence files alone." |
| 2:50–3:00 | Honest-limits card (four bullets) → end card with the repo. | "Honest limits: this is a nested lab; the merge is schema-aware; guarding costs a fork per request; the registry is not Raft. MITOSIS: fork a running machine, merge its futures, answer before the question. Built on Virtax Points." |

Keep the recording ≤ 3:00. The strongest seconds are the PRECOG strip and the 8.7 ms number, the
account-5 row, the SQLite veto, and SENTINEL's strip — three crosses and two exclamation marks among
thirty-five ticks. If the lab is down, record from `make replay` (identical UI).

## If a judge asks to see it run

1. Any machine: `make replay` → walk the tabs **PRECOG**, **SENTINEL**, **REAL MEIOSIS**, **HOT FORK**,
   **BFT XHOST**. Then `make verify` (≈1 min).
2. Live, on a fresh Virtax cluster: `python3 scripts/sentinel_demo.py` (≈2 min),
   `python3 scripts/sqlite_meiosis_demo.py` (≈1 min) and `python3 scripts/precog_demo.py` (≈5 min).
   Each prints a JSON summary ending in `"ok": true` and writes its evidence file.
3. Live, from zero: `lab/README.md` builds the nested lab on a Boxd machine in about three minutes
   (measured 26 Dec 2026); `lab/run-demos.sh` then re-records every demo in order.
4. Live dashboard: press **Fork & map** with **Inject one clone loss**; then **⇥ Fork descendant**.

## Judge Q&A

**"Isn't PRECOG just a cache?"**
A cache memoises answers to reads. PRECOG's universes execute *writes* — state transitions — which
you cannot pre-execute safely without isolation. The proof is in the evidence: after a hit, the
promoted universe's sequence number and whole-database digest equal the sequential oracle, and the
*next* request, hit or miss, runs on top of that state. A cache cannot give you that.

**"What if the request arrives before the universe is ready?"**
It is a miss; the request runs on the primary as usual. In this lab speculation took a median 4.34 s
per request (fork ≈ 1.5–2.2 s plus a 0.9 s batch), and 18 of 30 were ready within 5 s. On bare metal
the fork would be far cheaper; the batch cost is the workload.

**"Where do a speculative universe's writes go?"**
Into its own copy-on-write machine on a private Virtax network. A discarded universe is destroyed;
nothing it did is visible anywhere else.

**"Why is your merge not last-write-wins?"**
It decides every (row, column) from three observed values: base, left, right. Additive columns
compose their deltas; opaque columns that both sides changed become an explicit conflict with a
stated policy; modify/delete is a conflict too. The child is applied as a compare-and-swap patch
against the ancestor, and the database's constraints can still veto it.

**"Is the Byzantine part real BFT?"**
No, and we say so. It is a single-writer register with controller-signed writes, replica-signed
reads, fencing terms and strict 3-of-4 agreement. It tolerates one Byzantine replica among four and
fails closed beyond that. There is no leader election or replicated log.

**"Why not just use a database transaction?"**
Because the service does not have one that spans a file, a counter in memory and the database — and
nobody rewrites a legacy service to get one. Here the fork *is* the transaction: its commit is a
promotion, its abort is destroying a VM. The evidence shows the three stores left disagreeing by a
request that died half-way through.

**"Why bisect instead of checking the new rule on every request too?"**
You can only guard against failures you can name before they happen. In the recording the rule
arrived after the fact, as real rules do. Because every promotion leaves a Point, a new rule can be
enforced retroactively with a logarithmic number of forks — and the history can be rewritten without
the culprit.

**"Is EVOLVE a serious optimiser?"**
No, and it is not presented as one. It is a small problem chosen so an oracle can replay it. The
point is the mechanics: every individual is a machine, the crossover is the same `merge3` used for
the database merge, and lethality is decided by the database's own constraint. The evidence carries
a 400-seed offline sweep (evolution ahead 375 times) so nobody has to take one recorded run on faith.

**"How do you know a clone resumed the same process?"**
Every clone reports the same random in-memory marker (a secret created before the Point and never
written to disk), the same boot nonce and PID 1; `/app/warm.key`, which briefly held the secret, is
`Missing` through the Virtax FS API. A cold process cannot regenerate the secret.

**"How do you know the answers are right?"**
The controller recomputes every expected value independently, and `scripts/verify_evidence.py` does
it again offline — 4,671 assertions over the recorded evidence, including regenerating PRECOG's
traces from their seeds, re-deriving every prediction, re-running SENTINEL's bisect against its own
predicate and replaying EVOLVE's every genome, crossover mask and mutation from its seed.

**"What is the weakest part?"**
All timings come from a nested lab; in PRECOG the request arrival is simulated at the best moment
(fixed think-times are reported as ready-within counts); SENTINEL's guard costs a fork per request
and only sees rules written in advance — the audit rule in the demo is ours; EVOLVE's landscape and
parameters were tuned offline and random search is its only baseline; the predictor is a simple frequency model;
the merge needs each column declared additive or opaque; and the cluster registry is not a full
consensus protocol. None of that is hidden in the README.

## Submission checklist

- [x] Public repo with README (what it does, how to run, what is new) — content ready; commit/push
      and the form are still to do.
- [ ] Video ≤ 3:00 (script above) — record only when you decide.
- [ ] Submit via the official form before **2 Jan 2027, 23:59 CET**; resubmission allowed — the last
      hand-in counts.
- [ ] Every team member in `#virtax-hackathon` on Discord; the `boxd-sh/virtax` repo starred.
- [ ] Optional: keep a live lab for judging — it auto-expires with the Boxd TTL; `make replay` covers
      the demo otherwise.
