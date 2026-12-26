#!/usr/bin/env bash
# MITOSIS lab · step 3 — write the single-node config for the nested guest and bring Virtax up.
set -euo pipefail
cd /tmp/mitosis-rig

# Copy the inner script into the guest, then run it with stdin disconnected.
# Running it as `bash -s` from this heredoc breaks: nested ssh calls (ours and
# virtax-install's own) read the same stdin and swallow the rest of the script,
# so the install "succeeds" having done only its first steps.
./inner 'cat > /tmp/rig-install-inner.sh && bash -euo pipefail /tmp/rig-install-inner.sh </dev/null' <<'INNER'
cd "$HOME/mitosis"
ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new ubuntu@10.0.2.15 true </dev/null
cp -n cluster.toml cluster.orig.toml
sed -i \
  -e 's/192\.0\.2\.10/10.0.2.15/g' \
  -e 's/"eth0"/"ens3"/' \
  -e 's/64GiB/34GiB/' \
  -e 's/version = "latest"/version = "0.1.16"/' \
  -e 's/"1\.1\.1\.1", "8\.8\.8\.8"/"10.0.2.3"/' \
  cluster.toml
./virtax-install up cluster.toml --dry-run >dry.log 2>&1
tail -3 dry.log
echo "--- up ---"
./virtax-install up cluster.toml >up.log 2>&1
tail -8 up.log
if [ ! -x ./vx ]; then
  curl -fsSL --retry 3 \
    https://storage.googleapis.com/virtax-releases/releases/0.1.16/vx-linux-x86_64.tar.gz -o vx.tgz
  tar xzf vx.tgz
  rm -f vx.tgz
fi
cat > "$HOME/mitosis/env" <<'ENV'
export PATH="$HOME/mitosis:$PATH"
export VIRTAX_API=10.0.2.15
export VIRTAX_API_KEY="$(cat "$HOME/mitosis/.virtax-state/api-key")"
export MITOSIS_LAB=1
ENV
# shellcheck disable=SC1091
source "$HOME/mitosis/env"
echo "--- nodes ---"
vx node list
echo "--- ranges ---"
vx range list 2>/dev/null || true
INNER
