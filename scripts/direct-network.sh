#!/bin/bash
# Makes the profile of the stick's own network (Direct) and lets the dualscan user switch networks.
# Usage: direct-network.sh PASSWORD
set -euo pipefail
nmcli connection add type wifi con-name dualscan-direct ifname '*' ssid "Dual Scan" autoconnect no \
  wifi.mode ap wifi.band bg wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp \
  wifi-sec.pmf disable wifi-sec.psk "$1" \
  ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled >/dev/null
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/50-dualscan.rules <<'EOF'
polkit.addRule(function(action, subject) {
  if (subject.user == "dualscan" && action.id.indexOf("org.freedesktop.NetworkManager.") == 0) return polkit.Result.YES;
});
EOF
