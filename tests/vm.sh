#!/bin/bash
# Starts a virtual Debian 13 (2 GB of memory, like the stick) and runs a script from tests/ in it.
# Usage: vm.sh [network-linux.sh | bluetooth-linux.sh]
set -euo pipefail
SCRIPT=${1:-network-linux.sh}
cd "$(dirname "$0")/.."
W=$(mktemp -d)
curl -fsSL -o "$W/disk.qcow2" https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2
qemu-img resize -q "$W/disk.qcow2" 12G
ssh-keygen -q -t ed25519 -N '' -f "$W/key"
printf '#cloud-config\ndisable_root: false\nusers:\n  - name: root\n    ssh_authorized_keys: ["%s"]\n' "$(cat "$W/key.pub")" > "$W/user-data"
cloud-localds "$W/seed.img" "$W/user-data"
[ -w /dev/kvm ] || sudo chmod 666 /dev/kvm || true
qemu-system-x86_64 -machine accel=kvm:tcg -cpu max -smp 4 -m 2048 -display none -serial "file:$W/console" \
  -drive "file=$W/disk.qcow2,if=virtio" -drive "file=$W/seed.img,if=virtio,format=raw" \
  -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22 &
trap 'kill %1' EXIT
vm() { ssh -q -i "$W/key" -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o ServerAliveInterval=15 root@127.0.0.1 "$@"; }
for _ in $(seq 60); do vm true && break; sleep 5; done
vm cloud-init status --wait || { tail -50 "$W/console"; exit 1; }

# The virtual cable stays out of it: only Wi-Fi counts.
vm 'mkdir -p /etc/NetworkManager/conf.d && printf "[keyfile]\nunmanaged-devices=type:ethernet\n" > /etc/NetworkManager/conf.d/99-test.conf
  uname -r; apt-get update -q >/dev/null
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends git curl sudo iw hostapd wpasupplicant ifupdown dhcpcd-base dnsmasq-base busybox linux-image-amd64 >/dev/null'
git bundle create -q "$W/repo.bundle" HEAD
vm 'cat > /root/repo.bundle' < "$W/repo.bundle"
vm 'git clone -q /root/repo.bundle /root/dualscan && cd /root/dualscan && tests/'"$SCRIPT" || {
  vm 'journalctl -u NetworkManager -u dualscan --no-pager | tail -150'
  exit 1
}
