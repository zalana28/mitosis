#!/usr/bin/env bash
# MITOSIS lab · step 1 — boot a nested Ubuntu 26.04 guest with KVM inside the Boxd rig.
set -euo pipefail
umask 077
ROOT=/tmp/mitosis-rig
mkdir -p "$ROOT"
cd "$ROOT"
exec >launch.log 2>&1

base=https://cloud-images.ubuntu.com/releases/resolute/release
img=ubuntu-26.04-server-cloudimg-amd64.img

sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  qemu-system-x86 qemu-utils cloud-image-utils >apt.log 2>&1

if [ ! -f "$img" ]; then
  curl -fsSL --retry 3 -o "$img" "$base/$img" &
  got=$!
  curl -fsSL --retry 3 -o SHA256SUMS "$base/SHA256SUMS"
  wait "$got"
fi
grep "$img\$" SHA256SUMS | sha256sum -c -

if [ ! -f innerkey ]; then
  ssh-keygen -q -t ed25519 -N '' -f innerkey
  printf '#cloud-config\nssh_authorized_keys:\n  - %s\n' "$(cat innerkey.pub)" > cloud-config
  cloud-localds seed.img cloud-config
fi
qemu-img resize "$img" 60G

cat > inner <<'END'
#!/usr/bin/env bash
cd /tmp/mitosis-rig
exec ssh -o BatchMode=yes -o UserKnownHostsFile=known -o StrictHostKeyChecking=accept-new \
  -o ConnectTimeout=5 -i innerkey -p 2231 ubuntu@127.0.0.1 "$@"
END
chmod 700 inner

if [ ! -f boot.pid ] || ! sudo kill -0 "$(cat boot.pid)" 2>/dev/null; then
  sudo qemu-system-x86_64 -enable-kvm -cpu host -smp 8 -m 20G \
    -drive file="$img",format=qcow2,if=virtio \
    -drive file=seed.img,format=raw,if=virtio \
    -netdev user,id=n,hostfwd=tcp:127.0.0.1:2231-:22,hostfwd=tcp:127.0.0.1:31415-:31415,hostfwd=tcp:127.0.0.1:4747-:4747 \
    -device virtio-net-pci,netdev=n -display none -serial file:boot.log \
    -daemonize -pidfile boot.pid
fi

for i in $(seq 1 60); do
  if ./inner 'uname -r; ls -l /dev/kvm; mkdir -p lab; ip route' 2>/dev/null; then
    break
  fi
  sleep 3
done
./inner 'set -e; test -c /dev/kvm; lscpu | grep -m1 "Model name"; free -m | sed -n 2p; df -h / | tail -1'
