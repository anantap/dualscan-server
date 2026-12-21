#!/bin/bash
# The Dial on Linux: real BlueZ and kernel, a virtual Bluetooth controller and a Dial made of software.
# Run as root on a throwaway machine.
set -euxo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d); chmod 755 "$T"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends bluez udev sudo python3-venv python3-numpy python3-pil >/dev/null
python3 -m venv "$T/venv"
"$T/venv/bin/pip" install -q bumble==0.0.236
modprobe hci_vhci
useradd --system dualscan
# The rules as install.sh writes them.
sed -n "/60-dualscan.rules <<'EOF'/,/^EOF/p" install.sh | sed '1d;$d' > /etc/udev/rules.d/60-dualscan.rules
grep -q fff1 /etc/udev/rules.d/60-dualscan.rules
udevadm control --reload-rules
systemctl enable --now bluetooth

mkdir "$T/ask" "$T/done"; chmod 777 "$T/ask" "$T/done"
"$T/venv/bin/python" tests/fake_dial.py vhci "$T" > "$T/dial.log" 2>&1 &
trap 'kill %1; cat "$T/dial.log"; journalctl -u bluetooth --no-pager | tail -40; cat /proc/bus/input/devices' EXIT
sleep 3
bluetoothctl show

cp -r server "$T/server"; chmod -R a+rX "$T/server"
cat > "$T/check.py" <<'EOF'
import os, sys, time
T = sys.argv[1]
sys.path.insert(0, T + "/server")
from dualscan.dial import Bluetooth, Dial

done = []
d = Dial(Bluetooth(), lambda *a: done.append(a), lambda: print("==", d.to_json(), flush=True))
d.start()


def until(check, seconds, what):
    end = time.time() + seconds
    while not check():
        assert time.time() < end, (what, d.to_json(), done)
        time.sleep(0.1)


def dial(name):
    open(f"{T}/ask/{name}", "w").close()
    until(lambda: os.path.exists(f"{T}/done/{name}"), 30, name)
    os.remove(f"{T}/done/{name}")


EXPECTED = [("turn", 1), ("turn", 1), ("turn", -1), ("press",), ("previous",), ("eject",), ("setting", -1),
            ("zoom", 1), ("zoom", 1), ("zoom", -1), ("undo",), ("redo",), ("main",), ("main",)]   # two quick presses are two presses now


def use():
    time.sleep(2)           # the reader finds its files
    done.clear()
    dial("use")
    time.sleep(1)
    print(done, flush=True)
    assert done == EXPECTED, done


until(lambda: d.is_ready, 10, "no controller")
d.bluetooth.search = 5
d.ask_pair()
until(lambda: d.error, 20, "nothing to find")
assert "No Dial found" in d.error
dial("on")
d.bluetooth.search = 30
d.ask_pair()
until(lambda: d.connected or d.error, 60, "pairing")
assert d.connected and d.paired, d.to_json()
use()
print("\n== off and on again", flush=True)
dial("off")
until(lambda: not d.connected, 40, "still connected")
dial("on")
until(lambda: d.connected, 60, "didn't come back")
use()
print("\n== pairing again", flush=True)
d.ask_pair()
until(lambda: not d.pairing, 60, "pairing again")
assert d.connected and not d.error, d.to_json()
use()
print("All good.", flush=True)
EOF
sudo -u dualscan env PYTHONDONTWRITEBYTECODE=1 timeout 400 python3 "$T/check.py" "$T"
