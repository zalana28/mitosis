#!/usr/bin/env bash
# MITOSIS lab · re-run the recorded live demos on a lab, in order.
#
# Each script provisions its own Virtax resources, writes evidence/ and tears
# down. Run them one at a time: every teardown removes all app=mitosis resources,
# so two concurrent demos would destroy each other's machines.
#
#   bash lab/run-demos.sh              # everything (~20-30 min on the nested lab)
#   ONLY="precog_demo.py sqlite_meiosis_demo.py" bash lab/run-demos.sh
set -euo pipefail
cd "$HOME/mitosis-src"
# shellcheck disable=SC1091
source "$HOME/mitosis/env"
PY="$HOME/mitosis/venv/bin/python"

ALL=(
  # the two headline proofs
  sqlite_meiosis_demo.py
  precog_demo.py
  sentinel_demo.py
  evolve_genetic_demo.py
  # real-database forks
  sqlite_demo.py
  sqlite_merge_demo.py
  hot_sqlite_demo.py
  whatif_sqlite_demo.py
  whatif_evolution_demo.py
  sqlite_cluster_demo.py
  sqlite_cluster_fork_demo.py
  # fork-merge engines and crash proofs
  syngamy_demo.py
  plasmogamy_demo.py
  karyogamy_demo.py
  karyogamy_sigkill_demo.py
  meiosis_demo.py
  ledger_demo.py
  sql_demo.py
  quorum_demo.py
  quorum_bft_karyogamy_demo.py
)
if [ -n "${ONLY:-}" ]; then
  read -r -a WANT <<<"$ONLY"
else
  WANT=("${ALL[@]}")
fi

failed=()
for name in "${WANT[@]}"; do
  echo "=== $name ($(date -u +%H:%M:%SZ)) ==="
  if "$PY" "scripts/$name"; then
    echo "=== $name: ok ==="
  else
    echo "=== $name: FAILED ==="
    failed+=("$name")
  fi
done
if [ "${#failed[@]}" -gt 0 ]; then
  echo "FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "all demos ok — copy evidence/ back before the lab is destroyed"
