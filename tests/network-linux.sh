#!/bin/bash
# The real thing on Linux, with three simulated Wi-Fi radios (mac80211_hwsim): the stick (wlan0),
# a router and an iPad. Run as root on a throwaway machine: it changes the network settings.
set -euxo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d); chmod 755 "$T"
modprobe mac80211_hwsim radios=3
sleep 2
iw dev
mapfile -t DEVS < <(iw dev | awk '$1=="Interface"{print $2}' | sort)
STICK=${DEVS[0]} ROUTER=${DEVS[1]} IPAD=${DEVS[2]}
phy() { basename "$(readlink -f "/sys/class/net/$1/phy80211")"; }
for pair in "router $ROUTER" "ipad $IPAD"; do
  set -- $pair
  ip netns add "$1"
  iw phy "$(phy "$2")" set netns name "$1"
  ip netns exec "$1" ip link set lo up
done

# The router: a Wi-Fi called "Home".
cat > "$T/hostapd.conf" <<EOF
interface=$ROUTER
ssid=Home
hw_mode=g
channel=6
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=film film 35
EOF
router_up() {
  ip netns exec router hostapd -B -P "$T/hostapd.pid" "$T/hostapd.conf"
  ip netns exec router ip addr replace 192.168.77.1/24 dev "$ROUTER"
}
router_up
ip netns exec router dnsmasq --conf-file=/dev/null --interface="$ROUTER" --bind-dynamic --port=0 \
  --dhcp-range=192.168.77.10,192.168.77.50 --pid-file="$T/dnsmasq.pid" --dhcp-leasefile="$T/leases"

# The stick as Debian's installer leaves it.
cat > "$T/interfaces" <<EOF
auto lo
iface lo inet loopback

# The primary network interface
allow-hotplug $STICK
iface $STICK inet dhcp
	wpa-ssid Home
	wpa-psk  film film 35
# This is an autoconfigured IPv6 interface
iface $STICK inet6 auto
EOF
cp "$T/interfaces" /etc/network/interfaces
ifup "$STICK"
for _ in $(seq 20); do ip -4 addr show dev "$STICK" | grep -q 192.168.77. && break; sleep 1; done
ip -4 addr show dev "$STICK" | grep 192.168.77.

# The whole installer, from this commit. Nobody is there to type a password, so it makes one up.
git clone -q --bare . "$T/repo.git"
git -C "$T/repo.git" branch -f main HEAD
git config --global --add safe.directory '*'
DUALSCAN_REPO="$T/repo.git" setsid ./install.sh </dev/null
for _ in $(seq 60); do grep -q "$STICK" /etc/network/interfaces || break; sleep 1; done
cat /etc/network/interfaces
! grep -q "$STICK" /etc/network/interfaces
for _ in $(seq 40); do nmcli -g GENERAL.STATE device show "$STICK" | grep -q '^100' && break; sleep 1; done
nmcli device
ip -4 addr show dev "$STICK" | grep 192.168.77.
sleep 12
systemctl is-active dualscan avahi-daemon
systemctl is-enabled zramswap
grep -q '^ALGO=zstd' /etc/default/zramswap
curl -fsS http://localhost/ | grep -q '<title>Dual Scan'
curl -fsS http://localhost/api/state | python3 -c 'import json, sys; n = json.load(sys.stdin)["network"]; print(n); assert n["name"] == "Home"'

# A USB stick named Backup (here a file on a loop device) is mounted for Dual Scan, which sees
# it, and Eject from the page unmounts it.
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends exfatprogs >/dev/null
truncate -s 64M "$T/usb.img"
mkfs.exfat -L Backup "$T/usb.img" >/dev/null
LOOP=$(losetup -f --show "$T/usb.img")
for _ in $(seq 20); do findmnt /media/backup >/dev/null && break; sleep 1; done
findmnt /media/backup
sudo -u dualscan touch /media/backup/written-by-dualscan
backup() { curl -fsS http://localhost/api/state | python3 -c 'import json, sys; b = json.load(sys.stdin)["backup"]; print(b); assert b["present"] == ('"$1"')'; }
for _ in $(seq 10); do backup True && break; sleep 1; done
backup True
curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' http://localhost/api/backup/eject
for _ in $(seq 20); do findmnt /media/backup >/dev/null || break; sleep 1; done
! findmnt /media/backup
for _ in $(seq 10); do backup False && break; sleep 1; done
backup False
! sudo -u dualscan touch /media/backup/on-the-emmc
losetup -d "$LOOP"
systemctl stop dualscan
nmcli connection modify dualscan-direct wifi-sec.psk "portra 400"

# The stick's own network code, as the user it runs as.
cat > "$T/ipad.sh" <<EOF
#!/bin/bash
set -ex
printf 'network={\n ssid="Dual Scan"\n psk="portra 400"\n}\n' > $T/wpa.conf
ip netns exec ipad wpa_supplicant -B -i $IPAD -c $T/wpa.conf -P $T/wpa.pid
for _ in \$(seq 30); do ip netns exec ipad iw dev $IPAD link | grep -q 'SSID: Dual Scan' && break; sleep 1; done
ip netns exec ipad busybox udhcpc -i $IPAD -n -q -t 10 -s /bin/true 2>&1 | tee $T/lease
grep -q 'lease of 10.42.0' $T/lease
kill \$(cat $T/wpa.pid)
EOF
chmod +x "$T/ipad.sh"
cp -r server "$T/server"; chmod -R a+rX "$T/server"
cat > "$T/check.py" <<'EOF'
import os, sys, time
sys.path.insert(0, sys.argv[1] + "/server")
from dualscan.network import DIRECT, Network, NetworkManager
n = Network(NetworkManager(), "/tmp/dualscan-network.json")
n.patience, n.look_again = 5, 10


def do(*command):
    print("\n==", *command, flush=True)
    n.ask(*command)
    n.handle(*n.commands.get_nowait())
    print(n.status, n.mode, n.error, [w["ssid"] for w in n.networks], flush=True)


def until(wifi, seconds=90):
    end = time.time() + seconds
    while n.status["wifi"] != wifi:
        assert time.time() < end, (n.status, wifi)
        n.step()
        time.sleep(1)


def outside(name):
    """Asks the root shell for something and waits for it."""
    open(f"{sys.argv[1]}/ask/{name}", "w").close()
    while not os.path.exists(f"{sys.argv[1]}/done/{name}"):
        time.sleep(0.5)


n.step()
print(n.to_json(), flush=True)
assert n.status == {"ready": True, "wifi": "Home", "wired": n.status["wired"]}
assert n.direct == {"ssid": "Dual Scan", "password": "portra 400"}
do("scan"); assert "Home" in [w["ssid"] for w in n.networks]
do("direct"); assert n.status["wifi"] == DIRECT and n.mode == "direct"
outside("ipad")
do("wifi"); assert n.status["wifi"] == "Home" and n.mode == "wifi"
do("join", "Home", "wrong password"); assert n.status["wifi"] == "Home" and n.error
do("direct")
do("join", "Home", "wrong password"); assert n.status["wifi"] == DIRECT and n.error and n.mode == "direct"
do("join", "Home", "film film 35"); assert n.status["wifi"] == "Home" and not n.error
assert len(n.nm.known()) == 1
do("save", "Café: 35 mm", "ektar 100"); assert "Café: 35 mm" in n.known
print("\n== the router goes away", flush=True)
real, n.nm.status = n.nm.status, lambda: {**real(), "wired": False}     # this machine has a cable
outside("router-down")
until(DIRECT)
print("\n== and comes back", flush=True)
outside("router-up")
until("Home", 150)
print("All good.", flush=True)
EOF
mkdir "$T/ask" "$T/done"; chmod 777 "$T/ask"
rm -f /tmp/dualscan-network.json
cd "$T"
sudo -u dualscan env PYTHONDONTWRITEBYTECODE=1 timeout 900 python3 "$T/check.py" "$T" &
CHECK=$!
set +x
while kill -0 $CHECK 2>/dev/null; do
  for name in ipad router-down router-up; do
    if [ -e "ask/$name" ] && [ ! -e "done/$name" ]; then
      case $name in
        ipad) ./ipad.sh ;;
        router-down) kill "$(cat hostapd.pid)" ;;
        router-up) router_up ;;
      esac
      touch "done/$name"
    fi
  done
  sleep 0.5
done
wait $CHECK
