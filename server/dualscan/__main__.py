"""Dual Scan server: python3 -m dualscan [--simulate] [--port 80] [--data DIR] [--sane PREFIX] [--nas /mnt/nas]"""
import argparse
import os
import threading

from .controller import Controller
from .web import serve


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(prog="dualscan")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--data", default=os.path.expanduser("~/Dual Scan"), help="where rolls are kept")
    ap.add_argument("--sane", default="/opt/dualscan/sane", help="the SANE build (scripts/build-sane.sh)")
    ap.add_argument("--web", default=os.path.join(here, "..", "..", "web"))
    ap.add_argument("--simulate", action="store_true", help="a simulated Dual IV instead of the real one")
    ap.add_argument("--allow-shutdown", action="store_true", help="offer to turn the computer off (needs sudo for systemctl poweroff)")
    ap.add_argument("--network", action="store_true", help="switch between Wi-Fi and the stick's own network (needs NetworkManager)")
    ap.add_argument("--dial", action="store_true", help="pair and read a Ulanzi Dial (Linux, needs BlueZ)")
    ap.add_argument("--version-file", help="the installed commit, written by install.sh; turns on updates from the iPad")
    ap.add_argument("--nas", help="the NAS share's mount point: every roll gets a folder there and scans go nowhere else")
    ap.add_argument("--nas-unchecked", action="store_true", help="don't insist on a cifs mount at --nas (for trying it with a plain folder)")
    ap.add_argument("--cache-size", type=float, default=2, help="GB of library pictures to keep on this computer")
    ap.add_argument("--speed", type=float, default=1.0, help="simulator time factor (0.1 is ten times faster)")
    a = ap.parse_args()

    if a.simulate:
        from .scanner import SimulatedScanner
        make = lambda: SimulatedScanner(a.speed)
    else:
        from .sane import Sane, SaneScanner
        sane = Sane(a.sane)

        def make():
            found = sane.find()
            return SaneScanner(sane, *found) if found else None

    os.makedirs(a.data, exist_ok=True)
    nas = None
    if a.nas:
        from .nas import Nas
        nas = Nas(a.nas, check_mount=not a.nas_unchecked)
    c = Controller(make, a.data, nas=nas)
    if nas:
        from .library import Library
        c.library = Library(nas, os.path.join(a.data, "cache", "library"), int(a.cache_size * 1024 ** 3))
    c.can_shut_down = a.allow_shutdown
    if a.version_file:
        from .updater import Updater
        c.updater = Updater(c, a.version_file)
        c.updater.start()

    def changed():
        with c.lock:
            c.touch()
    if a.simulate or a.network:
        from .network import Network, NetworkManager, SimulatedNetworkManager
        c.network = Network(SimulatedNetworkManager() if a.simulate else NetworkManager(),
                            os.path.join(a.data, "network.json"), in_use=lambda: c.requests > 0, changed=changed)
        c.network.start()
    if a.simulate or a.dial:
        from .dial import Bluetooth, Dial, SimulatedBluetooth
        c.dial = Dial(Bluetooth() if a.dial else SimulatedBluetooth(), c.dial_action, changed)
        if a.dial:
            c.dial.start()
        else:
            threading.Thread(target=c.dial.run, daemon=True, name="dial").start()
    threading.Thread(target=c.run, daemon=True, name="scanner").start()
    print(f"Dual Scan on http://{a.host}:{a.port} · rolls in {a.nas or a.data}", flush=True)
    serve(c, os.path.realpath(a.web), a.host, a.port)


if __name__ == "__main__":
    main()
