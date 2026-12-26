#!/usr/bin/env bash
# MITOSIS lab · step 2 — prepare the nested guest for a single-node Virtax cluster.
set -euo pipefail
cd /tmp/mitosis-rig

# Copy the inner script into the guest, then run it with stdin disconnected.
# Running it as `bash -s` from this heredoc breaks: the nested ssh below reads
# the same stdin and swallows the rest of the script.
./inner 'cat > /tmp/rig-prepare-inner.sh && bash -euo pipefail /tmp/rig-prepare-inner.sh </dev/null' <<'INNER'
cd "$HOME"
mkdir -p mitosis
if [ ! -x mitosis/virtax-install ]; then
  curl -fsSL --retry 3 \
    https://storage.googleapis.com/virtax-releases/releases/0.1.16/virtax-install-linux-x86_64 \
    -o mitosis/virtax-install
  chmod +x mitosis/virtax-install
fi
mkdir -p ~/mitosis/pip
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  "linux-headers-$(uname -r)" dkms build-essential python3 python3-pip python3-venv \
  curl ca-certificates > ~/mitosis/apt.log 2>&1
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
grep -q "$(cat ~/.ssh/id_ed25519.pub)" ~/.ssh/authorized_keys 2>/dev/null || \
  cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
if [ ! -f ~/mitosis/cluster.toml ]; then
  cd ~/mitosis && ./virtax-install init --example single-node
fi
ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new ubuntu@10.0.2.15 'echo SSH-SELF-OK' </dev/null
echo "--- cluster.toml ---"
cat ~/mitosis/cluster.toml
INNER
