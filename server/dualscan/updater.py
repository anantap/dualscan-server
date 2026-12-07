"""Updates over the air: the stick looks on GitHub for a newer version, the iPad offers it.

install.sh writes the installed commit to a version file and a dualscan-update service
(root) that fetches main and runs install.sh again. This user may only start that service.
"""
import json
import subprocess
import threading
import time
import urllib.request

API = "https://api.github.com/repos/anantap/dualscan-server"
CHECK_EVERY = 6 * 3600
UNIT = "dualscan-update.service"


class Updater:
    def __init__(self, controller, version_file):
        self.c = controller
        self.version_file = version_file
        self.current = self._read_version()
        self.latest = None
        self.notes = []
        self.updating = False
        self.error = None
        self.checked_at = 0
        self._checking = threading.Lock()

    def _read_version(self):
        try:
            with open(self.version_file) as f:
                return f.read().strip() or None
        except OSError:
            return None

    def to_json(self):
        return {"current": (self.current or "")[:7], "latest": (self.latest or "")[:7],
                "available": self.available, "notes": self.notes,
                "updating": self.updating, "error": self.error}

    @property
    def available(self):
        return bool(self.current and self.latest and self.latest != self.current)

    def _changed(self):
        with self.c.lock:
            self.c.touch()

    def _get(self, path):
        req = urllib.request.Request(API + path, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "dualscan-server"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)

    # Checking

    def start(self):
        def loop():
            time.sleep(20)                       # let the network come up
            while True:
                self.check()
                time.sleep(CHECK_EVERY)
        threading.Thread(target=loop, daemon=True, name="updater").start()

    def check(self, max_age=0):
        """Asks GitHub for the newest commit on main. Quietly gives up without internet."""
        if not self.current or self.updating or time.time() - self.checked_at < max_age:
            return
        if not self._checking.acquire(blocking=False):
            return
        try:
            latest = self._get("/commits/main")["sha"]
            notes = []
            if latest != self.current:
                try:
                    cmp = self._get(f"/compare/{self.current}...{latest}")
                    notes = [x["commit"]["message"].split("\n")[0] for x in cmp.get("commits", [])][-8:][::-1]
                except (OSError, ValueError, KeyError):
                    pass
            self.latest, self.notes, self.checked_at = latest, notes, time.time()
            self._changed()
        except (OSError, ValueError, KeyError):
            pass
        finally:
            self._checking.release()

    # Updating

    def apply(self):
        """Starts the root update service; it restarts this server when it is done."""
        with self.c.lock:
            if self.updating or self.c.queue_running or self.c.preview_running:
                return False
            self.updating, self.error = True, None
            self.c.touch()
        self.c.save()
        r = subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", UNIT],
                           capture_output=True, text=True)
        if r.returncode != 0:
            self._failed("The stick could not start the update. Run install.sh once more by hand.")
            return False
        threading.Thread(target=self._watch, daemon=True).start()
        return True

    def _watch(self):
        """While the update runs this server is still up; it only finds out when it fails."""
        started = time.time()
        seen_running = False
        while time.time() - started < 45 * 60:
            time.sleep(5)
            state = subprocess.run(["systemctl", "is-active", UNIT], capture_output=True, text=True).stdout.strip()
            if state in ("active", "activating", "reloading"):
                seen_running = True
            elif state == "failed" or (seen_running and state == "inactive"):
                return self._failed("The update did not finish. The stick keeps the version it had.")
            elif not seen_running and time.time() - started > 60:
                return self._failed("The update did not start.")
        self._failed("The update is taking too long.")

    def _failed(self, message):
        with self.c.lock:
            self.updating, self.error = False, message
            self.c.message = message
            self.c.touch()
