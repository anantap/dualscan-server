"""Wi-Fi or Direct: through the router, or the iPad straight to the stick's own network.

In Wi-Fi mode the stick joins a network it knows. When there is none for a minute it makes its
own ("Dual Scan") so the iPad can always reach it, and looks for Wi-Fi again now and then while
nobody uses the page. In Direct mode it always makes its own.

One thread does all the switching, through NetworkManager's nmcli (polkit lets this user, see
install.sh). `SimulatedNetworkManager` stands in for it with --simulate and in the tests.
"""
import json
import os
import queue
import re
import subprocess
import threading
import time

DIRECT = "dualscan-direct"          # the profile install.sh makes


class NetworkError(Exception):
    pass


def check_password(password):
    if password and not (8 <= len(password) <= 63 or re.fullmatch(r"[0-9a-fA-F]{64}", password)):
        raise NetworkError("A Wi-Fi password has 8 to 63 characters.")


class NetworkManager:
    """Profiles are known by their UUID, networks by their name (SSID)."""

    def __init__(self):
        self._known = None

    def _nmcli(self, *args, wait=10):
        try:
            r = subprocess.run(["nmcli", "-w", str(wait), "-e", "no", *args], capture_output=True, text=True,
                               timeout=wait + 15, env={**os.environ, "LC_ALL": "C.UTF-8"})
        except (OSError, subprocess.TimeoutExpired) as e:
            raise NetworkError(str(e))
        if r.returncode:
            raise NetworkError((r.stderr or r.stdout).strip() or "nmcli failed")
        return r.stdout

    def _profiles(self):
        """uuid → SSID, with DIRECT for our own network."""
        if self._known is None:
            known = {}
            for line in self._nmcli("-g", "UUID,TYPE", "connection", "show").splitlines():
                uuid, kind = line.split(":", 1)
                if kind == "802-11-wireless":
                    name, ssid = self._nmcli("-g", "connection.id,802-11-wireless.ssid", "connection", "show", uuid).split("\n")[:2]
                    known[uuid] = DIRECT if name == DIRECT else ssid
            self._known = known
        return self._known

    def status(self):
        """{"ready": can we switch, "wifi": DIRECT, the SSID or None, "wired": bool}"""
        out = {"ready": False, "wifi": None, "wired": False}
        for line in self._nmcli("-g", "TYPE,STATE,CON-UUID", "device").splitlines():
            kind, state, uuid = line.split(":", 2)
            connected = state.startswith("connected")
            if kind == "ethernet" and connected:
                out["wired"] = True
            elif kind == "wifi" and state not in ("unmanaged", "unavailable"):
                out["ready"] = True
                if connected:
                    if uuid not in self._profiles():
                        self._known = None
                    out["wifi"] = self._profiles().get(uuid, "Wi-Fi")
        out["ready"] = out["ready"] and DIRECT in self._profiles().values()
        return out

    def known(self):
        return {ssid: uuid for uuid, ssid in self._profiles().items() if ssid != DIRECT}

    def scan(self):
        """Networks in range, strongest first. Company networks that need a user name are left out."""
        out = {}
        for line in self._nmcli("-g", "SIGNAL,SECURITY,SSID", "device", "wifi", "list", "--rescan", "yes", wait=20).splitlines():
            signal, security, ssid = line.split(":", 2)
            if ssid and "802.1X" not in security and "WEP" not in security and int(signal) > out.get(ssid, {}).get("signal", -1):
                out[ssid] = {"ssid": ssid, "signal": int(signal), "security": security.replace("--", "").strip()}
        return sorted(out.values(), key=lambda n: -n["signal"])

    def add(self, ssid, password, security=""):
        args = ["connection", "add", "type", "wifi", "con-name", "Wi-Fi " + ssid, "ifname", "*", "ssid", ssid]
        if password:
            # wpa-psk covers WPA2 and mixed networks; only-WPA3 ones need sae.
            args += ["wifi-sec.key-mgmt", "sae" if security == "WPA3" else "wpa-psk", "wifi-sec.psk", password]
        m = re.search(r"\(([0-9a-f-]{36})\) successfully added", self._nmcli(*args))
        self._known = None
        if not m:
            raise NetworkError("The network could not be saved.")
        return m.group(1)

    def delete(self, uuid):
        self._known = None
        self._nmcli("connection", "delete", "uuid", uuid)

    def others(self, uuid):
        """Older profiles for the same network."""
        ssid = self._profiles().get(uuid)
        return [u for u, s in self._profiles().items() if s == ssid and u != uuid]

    def up(self, uuid):
        self._nmcli("connection", "up", "uuid", uuid, wait=45)

    def direct_up(self):
        self._nmcli("connection", "up", "id", DIRECT, wait=30)

    def direct_down(self):
        self._nmcli("connection", "down", "id", DIRECT)

    def direct_info(self):
        ssid, password = self._nmcli("-s", "-g", "802-11-wireless.ssid,802-11-wireless-security.psk",
                                     "connection", "show", DIRECT).split("\n")[:2]
        return {"ssid": ssid, "password": password}


class SimulatedNetworkManager:
    """Two networks in range; "Home" takes the password "filmfilm"."""

    def __init__(self, delay=1.0):
        self.delay = delay
        self.air = {"Home": "filmfilm", "Café": ""}
        self.saved = {"1": ("Home", "filmfilm")}
        self.wifi = "Home"
        self.wired = False
        self.count = 1

    def status(self):
        if self.wifi not in (None, DIRECT) and self.wifi not in self.air:
            self.wifi = None
        return {"ready": True, "wifi": self.wifi, "wired": self.wired}

    def known(self):
        return {ssid: u for u, (ssid, _) in self.saved.items()}

    def scan(self):
        return [{"ssid": s, "signal": 80 - 20 * i, "security": "WPA2" if p else ""} for i, (s, p) in enumerate(self.air.items())]

    def add(self, ssid, password, security=""):
        self.count += 1
        self.saved[str(self.count)] = (ssid, password)
        return str(self.count)

    def delete(self, uuid):
        del self.saved[uuid]

    def others(self, uuid):
        return [u for u, (s, _) in self.saved.items() if s == self.saved[uuid][0] and u != uuid]

    def up(self, uuid):
        time.sleep(self.delay)
        ssid, password = self.saved[uuid]
        if self.air.get(ssid) != password:
            self.wifi = None
            raise NetworkError("Secrets were required, but not provided")
        self.wifi = ssid

    def direct_up(self):
        time.sleep(self.delay)
        self.wifi = DIRECT

    def direct_down(self):
        self.wifi = None

    def direct_info(self):
        return {"ssid": "Dual Scan", "password": "simulated"}


class Network:
    every = 5               # seconds between looks
    patience = 60           # without Wi-Fi before the stick makes its own network
    look_again = 300        # on its own network for lack of Wi-Fi: try Wi-Fi again
    search = 25             # how long to look for a network that should be there

    def __init__(self, nm, path, in_use=lambda: False, changed=lambda: None):
        self.nm, self.path, self.in_use, self.changed = nm, path, in_use, changed
        self.commands = queue.Queue()
        self.mode = "wifi"
        self.status = {"ready": False, "wifi": None, "wired": False}
        self.networks, self.known, self.direct = [], {}, None
        self.switching = False
        self.error = None
        self.offline_since = self.direct_since = None
        self.retry_at = 0
        try:
            with open(path) as f:
                self.mode = "direct" if json.load(f)["mode"] == "direct" else "wifi"
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def to_json(self):
        s = self.status
        if not s["ready"]:
            return None
        return {"mode": self.mode, "active": "direct" if s["wifi"] == DIRECT else "wifi" if s["wifi"] else None,
                "name": None if s["wifi"] == DIRECT else s["wifi"], "switching": self.switching, "error": self.error,
                "networks": [{"ssid": n["ssid"], "secure": bool(n["security"]), "known": n["ssid"] in self.known} for n in self.networks],
                "saved": sorted(self.known), "direct": self.direct}

    # From the page

    def ask(self, action, ssid="", password=""):
        """Checks what it can now; the rest happens on the network thread, after the page has its answer."""
        if action not in ("direct", "wifi", "join", "save", "scan"):
            raise NetworkError("Unknown action.")
        if not self.status["ready"]:
            raise NetworkError("The stick can't change its network.")
        if self.switching:
            raise NetworkError("The stick is already switching.")
        if action in ("join", "save"):
            if not ssid or len(ssid.encode()) > 32:
                raise NetworkError("Type the name of the network.")
            check_password(password)
        if action == "wifi" and not self.known:
            raise NetworkError("The stick doesn't know a Wi-Fi yet. Pick one first.")
        self.error = None
        self.switching = action in ("direct", "wifi", "join")
        self.changed()
        self.commands.put((action, ssid, password))

    # The network thread

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="network").start()

    def run(self):
        while True:
            try:
                self.step()
            except Exception as e:          # keep looking, whatever NetworkManager says
                print("network:", e, flush=True)
            try:
                command = self.commands.get(timeout=self.every)
            except queue.Empty:
                continue
            self.handle(*command)

    def step(self):
        before = self.to_json()
        self.look()
        if self.status["ready"]:
            self.direct = self.direct or self.nm.direct_info()
            self.known = self.nm.known()
            self.keep_reachable(time.monotonic())
        if self.to_json() != before:
            self.changed()

    def look(self):
        self.status = self.nm.status()
        return self.status["wifi"]

    def keep_reachable(self, now):
        wifi = self.status["wifi"]
        if self.mode == "direct":
            if wifi != DIRECT and now >= self.retry_at:
                self.go_direct()
        elif wifi == DIRECT:
            if self.direct_since is None:
                self.direct_since = now
            if now - self.direct_since >= self.look_again and not self.in_use():
                self.go_wifi()
        elif wifi or self.status["wired"]:
            self.offline_since = None
        else:
            self.offline_since = self.offline_since or now
            if now - self.offline_since >= self.patience and now >= self.retry_at:
                self.go_direct()

    def handle(self, action, ssid, password):
        try:
            if action in ("direct", "wifi", "join"):
                time.sleep(min(2, self.every))          # the page gets its answer first
            if action == "direct":
                self.go_direct()
                self.set_mode("direct")
            elif action == "wifi":
                if self.go_wifi():
                    self.set_mode("wifi")
                else:
                    self.error = "No Wi-Fi the stick knows is in range."
            elif action == "join":
                self.join(ssid, password)
            elif action == "save":
                self.replace(self.nm.add(ssid, password))
            elif action == "scan" and self.look() != DIRECT:     # its own network takes the radio
                self.networks = self.nm.scan()
        except Exception as e:
            print("network:", e, flush=True)
            self.error = self.error or "That didn't work. Try again."
        finally:
            self.switching = False
            self.changed()

    def set_mode(self, mode):
        self.mode = mode
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"mode": mode}, f)
        os.replace(tmp, self.path)

    def replace(self, uuid):
        for old in self.nm.others(uuid):
            self.nm.delete(old)
        self.known = self.nm.known()

    def go_direct(self):
        if self.look() != DIRECT:
            try:
                self.networks = self.nm.scan() or self.networks     # for the list on the page, later
            except NetworkError:
                pass
            try:
                self.nm.direct_up()
            except NetworkError:
                self.retry_at = time.monotonic() + 30
                raise
            self.look()
        self.direct_since, self.offline_since = time.monotonic(), None

    def go_wifi(self):
        """Joins a network it knows; back to its own when there is none. True when joined."""
        self.known = self.nm.known()
        if self.known and self.find(self.known):
            self.direct_since = self.offline_since = None
            return True
        self.go_direct()
        return False

    def find(self, wanted):
        """Looks for any of `wanted` (SSID → profile) and joins the strongest that works."""
        if self.look() == DIRECT:
            self.nm.direct_down()
        end = time.monotonic() + self.search
        failed = set()
        while True:
            if self.look() in wanted:               # NetworkManager may have joined by itself
                return True
            try:
                self.networks = self.nm.scan() or self.networks
            except NetworkError:
                pass                                # the radio needs a moment after a switch
            for n in self.networks:
                if n["ssid"] in wanted and n["ssid"] not in failed:
                    try:
                        self.nm.up(wanted[n["ssid"]])
                    except NetworkError:
                        failed.add(n["ssid"])
                        continue
                    self.look()
                    return True
            if failed >= set(wanted) or time.monotonic() >= end:
                return False
            time.sleep(min(2, self.every))

    def join(self, ssid, password):
        """A network picked on the page. When it fails, everything goes back to how it was."""
        was = self.look()
        uuid = None if password else self.nm.known().get(ssid)
        new = uuid is None
        if new:
            security = next((n["security"] for n in self.networks if n["ssid"] == ssid), "")
            uuid = self.nm.add(ssid, password, security)
        if was not in (None, DIRECT, ssid) or (new and was == ssid):
            try:                                    # already on Wi-Fi: straight across
                self.nm.up(uuid)
                joined = True
            except NetworkError:
                joined = False
        else:
            joined = self.find({ssid: uuid})
        self.look()
        if joined:
            if new:
                self.replace(uuid)
            self.direct_since = self.offline_since = None
            return self.set_mode("wifi")
        self.error = f"The stick couldn't join {ssid}. Check the password."
        if new:
            self.nm.delete(uuid)
        if was in (None, DIRECT):
            self.go_direct()
        else:
            self.go_wifi()
