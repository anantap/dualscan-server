"""A copy of every scan on a USB stick named "Backup", plugged into the stick.

install.sh mounts a stick with that name at /media/backup whenever it's plugged in (a udev rule
and a systemd mount unit), as the dualscan user. Dual Scan only writes there while a stick is
really mounted, never to the empty folder, so nothing lands on the eMMC by mistake.
"""
import os
import queue
import shutil
import subprocess
import threading
import time


class BackupError(Exception):
    pass


def mount_points():
    """The mount points in /proc/self/mountinfo."""
    points = set()
    try:
        with open("/proc/self/mountinfo") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) > 4:
                    points.add(parts[4].replace("\\040", " "))
    except OSError:
        pass
    return points


class Backup:
    """Copies files to `root` in the background, in order, while a stick is there.
    `checked=False` (tests, the simulator) takes any existing folder for a stick."""

    def __init__(self, root, changed=None, checked=True, eject_command=None):
        self.root = os.path.abspath(root)
        self.checked = checked
        self.changed = changed or (lambda: None)
        self.eject_command = eject_command
        self.jobs = queue.Queue()
        self.pending = 0
        self.error = None
        self.present = self._mounted()
        self.ejecting = False
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self.on_arrival = None          # called when a stick is plugged in

    _pulled = False                     # without a real mount: ejected, so taken for pulled out

    def _mounted(self):
        if self._pulled or not os.path.isdir(self.root):
            return False
        return self.root in mount_points() if self.checked else True

    def to_json(self):
        free = None
        if self.present:
            try:
                free = shutil.disk_usage(self.root).free
            except OSError:
                pass
        return {"present": self.present, "pending": self.pending, "error": self.error,
                "free": free, "ejecting": self.ejecting}

    def start(self):
        threading.Thread(target=self._watch, daemon=True, name="backup-watch").start()
        threading.Thread(target=self._work, daemon=True, name="backup").start()

    # Plugged in, pulled out

    def _watch(self):
        while True:
            time.sleep(2)
            self.check()

    def check(self):
        now = self._mounted()
        if now == self.present:
            return
        self.present = now
        if now:
            self.error, self.ejecting = None, False
        self.changed()
        if now and self.on_arrival:
            self.on_arrival()

    def eject(self):
        """Finishes what's waiting, then unmounts, so the stick can be pulled out."""
        if not self.present:
            return False
        self.ejecting = True
        self.changed()
        threading.Thread(target=self._eject, daemon=True).start()
        return True

    def _eject(self):
        self.wait_idle(120)
        try:
            os.sync()
            if self.eject_command:
                subprocess.run(self.eject_command, check=True, timeout=60, capture_output=True)
        except (OSError, subprocess.SubprocessError) as e:
            self.error = f"The backup stick couldn't be ejected: {e}"
            self.ejecting = False
        if not self.eject_command:      # nothing to unmount: tests and the simulator
            self._pulled = True
        self.check()
        self.ejecting = False
        self.changed()

    # Copying

    def add(self, job, done=None):
        """`job(backup)` runs in the background; `done()` after it succeeded."""
        with self._lock:
            self.pending += 1
        self.jobs.put((job, done))
        self.changed()

    def wait_idle(self, timeout=None):
        end = None if timeout is None else time.time() + timeout
        with self._lock:
            while self.pending:
                left = None if end is None else end - time.time()
                if left is not None and left <= 0:
                    return False
                self._idle.wait(left)
        return True

    def _work(self):
        while True:
            job, done = self.jobs.get()
            ok = False
            try:
                if self.present:        # while ejecting too: that waits for these
                    job(self)
                    ok = True
            except BackupError as e:
                self.error = str(e)
            except OSError as e:
                self.error = f"Writing to the backup stick failed: {e.strerror or e}"
            if ok:
                self.error = None
                if done:
                    done()
            with self._lock:
                self.pending -= 1
                self._idle.notify_all()
            self.changed()

    def path(self, *parts):
        p = os.path.abspath(os.path.join(self.root, *parts))
        if not p.startswith(self.root + os.sep):
            raise BackupError("That isn't on the backup stick.")
        return p

    def _ready(self):
        if not self._mounted():
            self.present = False
            raise BackupError("The backup stick isn't plugged in.")

    def write(self, rel, data):
        """Writes bytes to root/rel: a .part file first, so a pulled stick never leaves half a file."""
        self._ready()
        dst = self.path(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dst)

    def copy(self, src, rel):
        self._ready()
        dst = self.path(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".part"
        with open(src, "rb") as a, open(tmp, "wb") as b:
            shutil.copyfileobj(a, b, 4 << 20)
            b.flush()
            os.fsync(b.fileno())
        os.replace(tmp, dst)

    def free_name(self, name):
        """`name`, or name_2, name_3… if a folder of that name is already on the stick."""
        n, candidate = 1, name
        while os.path.exists(self.path(candidate)):
            n += 1
            candidate = f"{name}_{n}"
        return candidate

    def rename(self, old, new):
        self._ready()
        a, b = self.path(old), self.path(new)
        if os.path.isdir(a) and not os.path.exists(b):
            os.rename(a, b)
            return new
        return old
