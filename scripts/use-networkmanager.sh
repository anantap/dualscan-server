#!/bin/bash
# Debian's installer (without a desktop) leaves Wi-Fi to ifupdown. This hands it to NetworkManager,
# keeping the network: install.sh starts it at the very end, on its own, as it cuts the Wi-Fi briefly.
set -euo pipefail
FILE="${1:-/etc/network/interfaces}"

# Prints interface, SSID and password (a line each) of the first Wi-Fi in the file.
found=$(python3 - "$FILE" <<'PY'
import re, sys
iface = None
wifi = {}
for line in open(sys.argv[1]):
    words = line.strip().split(None, 1)
    if line.startswith("iface "):
        iface = line.split()[1]
    elif len(words) == 2 and iface and words[0] in ("wpa-ssid", "wireless-essid", "wpa-psk"):
        wifi.setdefault(iface, {})[words[0]] = words[1].strip()
for iface, w in wifi.items():
    ssid = w.get("wpa-ssid") or w.get("wireless-essid")
    if ssid:
        print(iface, ssid, w.get("wpa-psk", ""), sep="\n")
        break
PY
)
[ -n "$found" ] || exit 0
{ read -r IFACE; IFS= read -r SSID; IFS= read -r PSK || true; } <<<"$found"

args=(connection add type wifi con-name "Wi-Fi $SSID" ifname '*' ssid "$SSID")
[ -z "$PSK" ] || args+=(wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK")
nmcli "${args[@]}" >/dev/null

ifdown --force "$IFACE" || true
cp -p "$FILE" "$FILE.before-dualscan"
python3 - "$FILE" "$IFACE" <<'PY'
import sys
path, iface = sys.argv[1:]
out, skip = [], False
for line in open(path):
    words = line.split()
    if words and not line[0].isspace() and not line.startswith("#"):
        skip = words[0] == "iface" and words[1] == iface
        if words[0] in ("auto", "allow-hotplug") and iface in words[1:]:
            rest = [w for w in words[1:] if w != iface]
            line = " ".join([words[0], *rest]) + "\n" if rest else ""
    out.append("" if skip else line)
open(path, "w").write("".join(out))
PY
systemctl restart NetworkManager
systemctl try-restart dualscan || true
