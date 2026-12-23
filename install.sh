#!/bin/bash
# Installs (or updates) Dual Scan on a Debian computer next to the scanner, such as an
# Intel Compute Stick. Run as root on a fresh Debian 13 install with network:
#
#   wget -qO- https://raw.githubusercontent.com/anantap/dualscan-server/main/install.sh | sudo bash
#
# Running it again updates everything. Afterwards, open http://dualscan.local on the iPad.
set -euo pipefail

REPO=${DUALSCAN_REPO:-https://github.com/anantap/dualscan-server.git}     # the tests install from elsewhere
SRC=/opt/dualscan/src
SANE=/opt/dualscan/sane
DATA=/var/lib/dualscan
HOST=dualscan

[ "$(id -u)" = 0 ] || { echo "Run this as root (sudo)."; exit 1; }
say() { printf '\n\033[1;33m▸ %s\033[0m\n' "$*"; }

# The password of the stick's own network, asked first so the rest can run by itself.
DIRECT_PASSWORD=
if ! nmcli -g connection.id connection show dualscan-direct >/dev/null 2>&1; then
  if { : </dev/tty; } 2>/dev/null; then
    while true; do
      printf '\nThe stick can make its own Wi-Fi, "Dual Scan", to connect your iPad directly.\nChoose a password for it (8 characters or more), or press Enter and one is made up: ' >/dev/tty
      IFS= read -r DIRECT_PASSWORD </dev/tty
      [ -z "$DIRECT_PASSWORD" ] || { [ ${#DIRECT_PASSWORD} -ge 8 ] && [ ${#DIRECT_PASSWORD} -le 63 ]; } && break
    done
  fi
  # The page shows it too, under Connection.
  [ -n "$DIRECT_PASSWORD" ] || DIRECT_PASSWORD="film-$(od -An -N4 -tu4 /dev/urandom | tr -d ' ')-scan"
fi

say "Installing what it needs"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
  git ca-certificates curl build-essential autoconf autoconf-archive automake libtool pkg-config \
  gettext autopoint libusb-1.0-0-dev python3 python3-numpy python3-pil avahi-daemon sudo \
  network-manager wpasupplicant dnsmasq-base nftables polkitd bluez zram-tools cifs-utils

say "Getting Dual Scan"
if [ -d "$SRC/.git" ]; then
  git -C "$SRC" fetch -q origin main
  git -C "$SRC" reset -q --hard origin/main
else
  mkdir -p "$(dirname "$SRC")"
  git clone -q "$REPO" "$SRC"
fi

say "Building the scanner driver (the first time takes 10 to 20 minutes on a Compute Stick)"
"$SRC/scripts/build-sane.sh" "$SANE"

say "Setting up the service"
id dualscan >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin dualscan
mkdir -p "$DATA"
chown dualscan:dualscan "$DATA"

# The scanner on USB, and a Ulanzi Dial on Bluetooth, belong to the dualscan user.
cat > /etc/udev/rules.d/60-dualscan.rules <<'EOF'
# Konica Minolta Dimage Scan Dual IV
SUBSYSTEM=="usb", ATTRS{idVendor}=="132b", ATTRS{idProduct}=="000a", MODE="0660", GROUP="dualscan"
# Ulanzi Dial D100H
KERNEL=="event*", SUBSYSTEM=="input", ATTRS{id/vendor}=="fff1", ATTRS{id/product}=="0082", MODE="0660", GROUP="dualscan"
EOF
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --subsystem-match=input || true

# Wi-Fi or Direct: the stick's own network, and the page may switch between them.
[ -z "$DIRECT_PASSWORD" ] || "$SRC/scripts/direct-network.sh" "$DIRECT_PASSWORD"

# The iPad's "Shut down" button.
cat > /etc/sudoers.d/dualscan <<'EOF'
dualscan ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff
dualscan ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block dualscan-update.service
EOF
chmod 440 /etc/sudoers.d/dualscan

# The iPad's "Update" button: fetch main and run this script again (it restarts Dual Scan at the end).
git -C "$SRC" rev-parse HEAD > /opt/dualscan/version
cat > /etc/systemd/system/dualscan-update.service <<EOF
[Unit]
Description=Update Dual Scan
After=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'git -C $SRC fetch -q origin main && git -C $SRC reset -q --hard origin/main && exec $SRC/install.sh'
EOF

# Scans to a NAS: when /etc/fstab mounts a share at /mnt/nas (see the README), every roll gets a
# folder there and nothing is kept on the stick. Without that line, rolls stay on the stick as before.
NAS_ARGS=
if awk '$1 !~ /^#/ && $2 == "/mnt/nas" && $3 ~ /^(cifs|smb3)$/ {found=1} END {exit !found}' /etc/fstab; then
  NAS_ARGS="--nas /mnt/nas"
fi

cat > /etc/systemd/system/dualscan.service <<EOF
[Unit]
Description=Dual Scan
After=NetworkManager.service bluetooth.service remote-fs.target

[Service]
User=dualscan
Group=dualscan
WorkingDirectory=$SRC/server
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m dualscan --port 80 --data $DATA --sane $SANE --web $SRC/web --allow-shutdown --network --dial --version-file /opt/dualscan/version $NAS_ARGS
AmbientCapabilities=CAP_NET_BIND_SERVICE
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# http://dualscan.local on the home network.
if [ "$(hostname)" != "$HOST" ]; then
  hostnamectl set-hostname "$HOST"
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$HOST/" /etc/hosts
  grep -q "^127\.0\.1\.1" /etc/hosts || printf '127.0.1.1\t%s\n' "$HOST" >> /etc/hosts
  systemctl restart avahi-daemon
fi

# Wi-Fi power saving makes the iPad wait; turn it off where NetworkManager runs it.
if [ -d /etc/NetworkManager/conf.d ]; then
  printf '[connection]\nwifi.powersave = 2\n' > /etc/NetworkManager/conf.d/dualscan-wifi.conf
  systemctl reload NetworkManager 2>/dev/null || true
fi

# The 2 GB of memory is soldered on. Compressed memory (zram) stretches it to about 3 GB when an
# export needs more, without swapping to the eMMC, which is slow and wears out.
cat > /etc/default/zramswap <<'EOF'
# Written by Dual Scan's install.sh
ALGO=zstd
PERCENT=50
PRIORITY=100
EOF
printf 'vm.swappiness = 100\nvm.page-cluster = 0\n' > /etc/sysctl.d/90-dualscan-zram.conf
sysctl -q -p /etc/sysctl.d/90-dualscan-zram.conf || true
systemctl enable -q zramswap
systemctl restart zramswap || echo "No zram in this kernel; carrying on without it."

systemctl daemon-reload
systemctl enable -q dualscan
systemctl restart dualscan

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say "Done"
[ -z "$DIRECT_PASSWORD" ] || echo "The stick's own Wi-Fi is \"Dual Scan\", password: $DIRECT_PASSWORD"
echo "Open http://$HOST.local on the iPad (or http://$IP)."
echo "Then in Safari: Share › Add to Home Screen."

# Last, and on its own: this cuts the Wi-Fi for a moment, and with it an SSH session.
if grep -qE '^[[:space:]]*(wpa-ssid|wireless-essid)' /etc/network/interfaces 2>/dev/null; then
  echo "The Wi-Fi restarts in a few seconds, which can end this connection. That's fine."
  systemd-run -q --collect --on-active=5 --timer-property=AccuracySec=1s "$SRC/scripts/use-networkmanager.sh"
fi
