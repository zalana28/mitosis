# MITOSIS lab — from a Boxd machine to a live Virtax forkmap

Everything here was used for the recorded runs. The lab is disposable: a Boxd machine with a
TTL runs a nested Ubuntu 26.04 KVM guest with a single-node Virtax cluster.

## Requirements

- Boxd CLI logged in (`boxd list` shows your machines), admin/owner of the org.
- Credits and room for one 8 vCPU / 32 GiB machine (the recorded rig used a small part of a
  $145 credit balance; keep `--delete-after` as a cost backstop).
- The project is run from the repo root. `lab/rig-launch.sh` uses
  `https://cloud-images.ubuntu.com/releases/resolute/release/` and verifies the image against the
  official `SHA256SUMS`; `virtax-install` / `vx` are pinned to release `0.1.16`.
- Python 3.10+ on the controller host comes from the nested guest's system Python; the Python SDK
  (`virtax==0.1.18`) is installed from PyPI inside a venv.

## 1. Create the Boxd rig

```sh
boxd new mitosis-rig --region fra --vcpu 8 \
  --auto-suspend-timeout 0 --auto-hibernate-timeout 0 \
  --delete-after 18h --label project=mitosis --json
```

The rig needs `/dev/kvm`; the Boxd Linux image provides it (nested KVM is used by QEMU). 18h TTL
is a cost guard — the machine is destroyed automatically; adjust or remove as you like.

## 2. Boot the nested guest + install Virtax (inside the rig)

```sh
boxd machine cp lab/rig-launch.sh mitosis-rig:/tmp/rig-launch.sh
boxd machine exec mitosis-rig --timeout 900 -- "bash /tmp/rig-launch.sh"

boxd machine cp lab/rig-prepare.sh mitosis-rig:/tmp/rig-prepare.sh
boxd machine exec mitosis-rig --timeout 900 -- "bash /tmp/rig-prepare.sh"

boxd machine cp lab/rig-install.sh mitosis-rig:/tmp/rig-install.sh
boxd machine exec mitosis-rig --timeout 1200 -- "bash /tmp/rig-install.sh"
```

What each script does:

- **`rig-launch.sh`** — installs QEMU, downloads and checksum-verifies the Ubuntu 26.04 cloud
  image, builds a cloud-init seed with an SSH key, boots a 8 vCPU / 20 GiB / 60 GiB disk guest
  with host forwards `2231→22`, `31415→31415`, `4747→4747`, and waits for SSH + `/dev/kvm`.
- **`rig-prepare.sh`** — inside the guest: installs kernel headers, DKMS, build tools, Python,
  downloads `virtax-install` 0.1.16, generates `cluster.toml` (`init --example single-node`),
  adds the guest's own SSH key to `authorized_keys`, and tests `ssh ubuntu@10.0.2.15`.
- **`rig-install.sh`** — rewrites `cluster.toml` for the nested guest (`10.0.2.15`, interface
  `ens3`, DNS `10.0.2.3`, pool `34GiB`, release `0.1.16`), adds the host key to
  `known_hosts`, runs `virtax-install up`, downloads `vx`, writes `~/mitosis/env`, and prints
  `vx node list` + `vx range list`.

Expected after install: `Virtax 0.1.16 is up!` and three healthy nodes (`ctl-0`, `worker-0`,
`ingress-0`), with a control API at `10.0.2.15:7400`. All of this happens inside the nested
guest; the outer Boxd machine only runs QEMU.

Dependencies inside the nested guest for the controller:

```sh
# done on the guest shell (through ~/mitosis/../inner):
python3 -m venv ~/mitosis/venv
~/mitosis/venv/bin/pip install virtax==0.1.18   # PyPI has 0.1.18/0.1.19; cluster is 0.1.16
```

(`~/mitosis/env` exports `VIRTAX_API=10.0.2.15` and `VIRTAX_API_KEY` from
`.virtax-state/api-key`.)

## 3. Upload the project and start the controller

From the repo root on the host:

```sh
tar czf /tmp/mitosis.tgz --exclude='__pycache__' --exclude='.git' lab src demo scripts web tests evidence
boxd machine cp /tmp/mitosis.tgz mitosis-rig:/tmp/mitosis-rig/mitosis.tgz

# outer helper: /tmp/mitosis-rig/inner is an ssh wrapper into the nested guest
boxd machine exec mitosis-rig --timeout 200 -- \
  "/tmp/mitosis-rig/inner 'rm -rf ~/mitosis-src; mkdir -p ~/mitosis-src; tar xzf - -C ~/mitosis-src' \
     < /tmp/mitosis-rig/mitosis.tgz"
```

Start the dashboard inside the nested guest (detached, port 4747):

```sh
boxd machine cp lab/start-dashboard.sh mitosis-rig:/tmp/mitosis-rig/start-dashboard.sh
boxd machine exec mitosis-rig --timeout 120 -- \
  "/tmp/mitosis-rig/inner 'cat > ~/mitosis/start-dashboard.sh' < /tmp/mitosis-rig/start-dashboard.sh && \
   /tmp/mitosis-rig/inner 'chmod +x ~/mitosis/start-dashboard.sh; bash ~/mitosis/start-dashboard.sh'"
```

The server logs to `~/mitosis/dashboard.log` in the guest. It cleans old `app=mitosis` resources,
provisions a warm machine, builds the oracle, and prints `[mitosis] dashboard on http://0.0.0.0:4747`.
Boot takes ~20–25 s on this rig. Check:

```sh
boxd machine exec mitosis-rig --timeout 60 -- \
  "/tmp/mitosis-rig/inner 'curl -s http://127.0.0.1:4747/api/state | head -c 400'"
```

Trigger a run programmatically:

```sh
boxd machine exec mitosis-rig --timeout 180 -- \
  "/tmp/mitosis-rig/inner 'cd ~/mitosis-src; python3 scripts/demo_trigger.py 4 24'"

# with fault injection: replica 0 is killed after boot and re-forked
boxd machine exec mitosis-rig --timeout 180 -- \
  "/tmp/mitosis-rig/inner 'cd ~/mitosis-src; python3 scripts/demo_trigger.py 4 24 chaos'"

# hatch two generations of descendant universes (uses the latest run's first descendant)
boxd machine exec mitosis-rig --timeout 240 -- \
  "/tmp/mitosis-rig/inner 'cd ~/mitosis-src; python3 scripts/lineage_trigger.py 0'"
```

Further recorded experiments (run on the same lab, each self-provisions its own Virtax
resources and tears down): `scripts/syngamy_demo.py`, `scripts/plasmogamy_demo.py`,
`scripts/karyogamy_demo.py`, `scripts/karyogamy_sigkill_demo.py`, `scripts/meiosis_demo.py`,
`scripts/ledger_demo.py`, `scripts/sql_demo.py`, `scripts/quorum_demo.py`,
`scripts/quorum_crosshost_demo.py` (needs `QUORUM_URLS`, optionally `QUORUM_TOKEN`/`QUORUM_ADMIN_TOKEN`),
`scripts/quorum_bft_demo.py` (local 4-replica signed BFT protocol), and
`scripts/quorum_bft_karyogamy_demo.py` (KARYOGAMY 2PC over 3 honest + 1 Byzantine signed replicas),
`scripts/sqlite_demo.py` (real in-memory SQLite workload forked across 4 clones),
`scripts/sqlite_merge_demo.py` (SQLite branch fork + conflict merge/rebase),
`scripts/hot_sqlite_demo.py` (fork a live SQLite DB while a writer thread is actively committing),
`scripts/whatif_sqlite_demo.py` (4-world SQLite counterfactual plan search + winner promotion),
`scripts/sqlite_cluster_demo.py` (2-node replicated SQLite 2PC + SIGKILL + paired Points),
`scripts/whatif_evolution_demo.py` (two-generation counterfactual SQLite search),
`scripts/sqlite_cluster_fork_demo.py` (fork a paired SQLite cluster into two isolated 2PC clusters),
`scripts/sqlite_meiosis_demo.py` (true three-way merge of a SQLite cluster + SIGKILL recovery + signed registry),
`scripts/precog_demo.py` (speculative futures: requests answered before they arrive),
`scripts/sentinel_demo.py` (every request runs in a forked future first; then bisect + heal over the Point history),
`scripts/evolve_genetic_demo.py` (a genetic search whose 128 individuals are forked machines; crossover = MEIOSIS; ≈3.5 min), and
`demo/replay_server.py` (offline replay dashboard from evidence; no cluster needed), and
`scripts/stamp_evidence.py` (RFC 3161 timestamp over the evidence manifest; needs network),
and `scripts/quorum_bft_crosshost_demo.py` + `scripts/ledger_byzantine.py` (the same protocol over
four separate Boxd hosts via HTTPS proxies; needs `BFT_URLS`, `BFT_SECRETS`, `BFT_TOKEN`,
`BFT_ADMIN_TOKEN`, `BFT_SIGNING_KEY`, `BFT_PUBKEY`; deploy `ledger_replica.py` on 3 hosts and
`ledger_byzantine.py` on the 4th, then run the controller inside the nested guest).

The dashboard also exposes `POST /api/lineage {"point_id":"pnt_…","origin":"…"}` and writes each
node to `evidence/lineage.json`. The independent offline verifier runs anywhere Python is:

```sh
python3 scripts/verify_evidence.py        # rebuilds the oracle and checks all evidence
python3 -m unittest discover -s tests -v  # 64 local tests
```

Cold baseline (fresh VMs, no Point — run before or while the dashboard is idle):

```sh
boxd machine exec mitosis-rig --timeout 600 -- \
  "/tmp/mitosis-rig/inner 'cd ~/mitosis; source ./env; ./venv/bin/python ~/mitosis-src/demo/cold_baseline.py --workers 4'"
```

It writes `~/mitosis-src/evidence/cold_baseline.json`, which the dashboard picks up on its next
state poll.

## 4. Public access through Boxd's HTTPS proxy

QEMU forwards `127.0.0.1:4747` (outer rig) to guest `4747`. A tiny Node TCP forwarder binds the
rig's `0.0.0.0:8080` and passes bytes to `127.0.0.1:4747`. Then point the Boxd machine's default
HTTPS proxy at port 8080 and disable the browser bot challenge:

```sh
boxd machine cp lab/edge-proxy.mjs mitosis-rig:/tmp/mitosis-rig/edge-proxy.mjs
boxd machine exec mitosis-rig --timeout 60 -- \
  "systemd-run --user --unit=mitosis-edge --collect \
     --property=StandardOutput=append:/tmp/mitosis-rig/edge.log \
     /usr/local/bin/node /tmp/mitosis-rig/edge-proxy.mjs"

boxd machine proxy set-port --vm mitosis-rig --port 8080
boxd machine config set mitosis-rig bot-protection off
```

Now `https://mitosis-rig.boxd.sh` serves the dashboard. To stop/cleanup:

```sh
boxd machine rm mitosis-rig -y          # destroys the rig, nested guest and all Virtax resources
```

(Tear down only the disposable `mitosis-rig` machine. Never touch other machines in the org.)

## 5. Notes and gotchas

- `rig-launch.sh` checks the image digest from the live `SHA256SUMS`; if Ubuntu rotates the
  26.04 cloud image, the download matches the fresh sums. `rig-install.sh` pins Virtax `0.1.16`.
- The nested guest's controller talks to VM **private addresses** (`10.64.0.x:8000` from
  `Placed.shape.devices`). That is why forks do not need public ingress ports. Accessing the
  ingress port from inside the same host loops via localhost and does not cross the eBPF ingress,
  so the project intentionally avoids ingress for VM↔controller traffic.
- The agent is uploaded with `client.fs.write`; the VM command is a `/bin/sh` wait loop that
  starts `python3 -u /app/worker_agent.py` after `/app/go` appears.
- Virtax 0.1.16 single-node has one worker and no live migration; pool file is 34 GiB on the
  guest's 60 GiB disk. Points + descendant Points are small COW objects but accumulate; the
  dashboard restarts clean them.
- Everything inside the nested guest is disposable and holds cluster credentials
  (`.virtax-state/api-key`, `~/mitosis/env`); do not copy those out of the rig.

## 6. Re-record every demo

`lab/run-demos.sh` runs the proofs in order (the two headline proofs first), one at a time — never
two concurrently, because every teardown removes all `app=mitosis` resources:

```sh
boxd machine cp lab/run-demos.sh mitosis-rig:/tmp/mitosis-rig/run-demos.sh
boxd machine exec mitosis-rig --timeout 60 -- "/tmp/mitosis-rig/inner 'cat > ~/mitosis-src/lab/run-demos.sh' < /tmp/mitosis-rig/run-demos.sh"
boxd machine exec mitosis-rig --timeout 3600 -- "/tmp/mitosis-rig/inner 'bash ~/mitosis-src/lab/run-demos.sh </dev/null'"
ONLY="precog_demo.py sqlite_meiosis_demo.py" bash lab/run-demos.sh   # subset
```

Copy `evidence/` back before the lab is destroyed, then re-stamp (`make stamp`, needs network).

Measured on 26 Dec 2026: launch 41 s, prepare 29 s, install 52 s, then ~1 min for the venv —
about three minutes from an empty Boxd machine to "Virtax 0.1.16 is up!".

Two gotchas found the hard way:

- `boxd machine exec` does **not** propagate a non-zero exit code. Check the output, or end the
  remote command with `echo RC=$?`.
- A script that is piped into `bash -s` over ssh must not run nested `ssh` (or `virtax-install`,
  which does) with the same stdin: they swallow the rest of the script and it "succeeds" early.
  `rig-prepare.sh` and `rig-install.sh` therefore copy their inner script into the guest first and
  run it with stdin from `/dev/null`.
