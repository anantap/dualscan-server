"""The NAS share the scans go to. Nothing is ever written to the stick instead.

A share mounted at /mnt/nas (cifs, see the README) looks like any folder, and an empty
folder is what /mnt/nas is when the NAS is off. So before every write this checks that a
cifs file system is mounted right there, and every file is written under a temporary name
and renamed when complete, so a dropped connection never leaves half a frame behind.
"""
import datetime
import io
import json
import os
import secrets
import threading

from .exports import safe_name

NETWORK_FS = ("cifs", "smb3")
SIDECAR = ".dualscan"           # in each roll folder: the proxies the iPad edits on, and the edits


class NasError(Exception):
    pass


def _mount_point_unescape(s):
    return s.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def mounted_fs(path, mountinfo="/proc/self/mountinfo"):
    """The file system type mounted exactly at `path`, or None."""
    want = os.path.realpath(path)
    found = None
    try:
        with open(mountinfo) as fh:
            for line in fh:
                left, _, right = line.partition(" - ")
                fields = left.split()
                if len(fields) > 4 and _mount_point_unescape(fields[4]) == want:
                    found = right.split()[0]        # the last mount on top wins
    except OSError:
        return None
    return found


class Nas:
    """`root` is the mount point. `check_mount=False` is for the simulator and the tests,
    where the root is a plain folder."""

    def __init__(self, root, check_mount=True, mountinfo="/proc/self/mountinfo", timeout=20):
        self.root = os.path.realpath(root)
        self.check_mount = check_mount
        self.mountinfo = mountinfo
        self.timeout = timeout

    # Is it there?

    def _touch_root(self):
        """Reading the folder makes systemd mount the share (x-systemd.automount). It can hang while
        the NAS doesn't answer, so it runs aside and gets `timeout` seconds."""
        result = {}

        def look():
            try:
                os.listdir(self.root)
                result["ok"] = True
            except OSError as e:
                result["error"] = e
        t = threading.Thread(target=look, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive():
            raise NasError(f"The NAS didn't answer within {self.timeout} seconds.")
        if "error" in result:
            e = result["error"]
            raise NasError(f"Can't open {self.root}: {e.strerror or e}.")

    def ensure_mounted(self):
        """Quick, before every write: the share is mounted at the root, not just an empty folder."""
        if not self.check_mount:
            if not os.path.isdir(self.root):
                raise NasError(f"{self.root} doesn't exist.")
            return
        fs = mounted_fs(self.root, self.mountinfo)
        if fs not in NETWORK_FS:
            raise NasError(f"The NAS share isn't mounted at {self.root}" + (f" (found {fs})." if fs else "."))

    def check(self):
        """Thorough, when a roll starts: mounted, and a file can be written and removed."""
        self._touch_root()
        self.ensure_mounted()
        probe = os.path.join(self.root, f".dualscan-probe-{secrets.token_hex(4)}")
        try:
            with open(probe, "wb") as fh:
                fh.write(b"ok")
                fh.flush()
                os.fsync(fh.fileno())
            os.remove(probe)
        except OSError as e:
            raise NasError(f"Can't write to the NAS: {e.strerror or e}.")

    def free(self):
        try:
            st = os.statvfs(self.root)
            return st.f_bavail * st.f_frsize
        except OSError:
            return None

    # Roll folders

    def folder_name(self, day, roll_name):
        return f"{day}_{safe_name(roll_name)}"

    def new_folder(self, day, roll_name, session):
        """Makes YYYY-MM-DD_<roll name>, with _2, _3, … when that name is taken."""
        self.ensure_mounted()
        base = self.folder_name(day, roll_name)
        for k in range(1, 1000):
            name = base if k == 1 else f"{base}_{k}"
            path = os.path.join(self.root, name)
            try:
                os.mkdir(path)
            except FileExistsError:
                continue
            except OSError as e:
                raise NasError(f"Can't make the folder {name} on the NAS: {e.strerror or e}.")
            self.write_json(os.path.join(path, SIDECAR, "session.json"),
                            {"session": session, "started": datetime.datetime.now().isoformat(timespec="seconds")})
            return path
        raise NasError(f"Too many folders called {base} on the NAS.")

    def owns(self, path, session):
        """True when `path` is a folder on the NAS that this session made."""
        if not path or os.path.dirname(os.path.realpath(path)) != self.root:
            return False
        try:
            with open(os.path.join(path, SIDECAR, "session.json")) as fh:
                return json.load(fh).get("session") == session
        except (OSError, ValueError):
            return False

    def rename_folder(self, path, day, roll_name):
        """The roll got a new name: its folder follows, if that name is free."""
        self.ensure_mounted()
        base = self.folder_name(day, roll_name)
        for k in range(1, 1000):
            name = base if k == 1 else f"{base}_{k}"
            new = os.path.join(self.root, name)
            if new == path:
                return path
            if os.path.exists(new):
                continue
            try:
                os.rename(path, new)
            except OSError as e:
                raise NasError(f"Can't rename the folder on the NAS: {e.strerror or e}.")
            return new
        return path

    # Writing

    def inside(self, path):
        real = os.path.realpath(path)
        if not real.startswith(self.root + os.sep):
            raise NasError(f"{path} isn't on the NAS.")      # never anywhere else
        return real

    def write(self, path, data):
        """Writes bytes under a temporary name, then renames: a frame is there whole or not at all."""
        self.ensure_mounted()
        path = self.inside(path)
        part = path + ".part"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(part, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(part, path)
        except OSError as e:
            try:
                os.remove(part)
            except OSError:
                pass
            raise NasError(f"Writing {os.path.basename(path)} to the NAS failed: {e.strerror or e}.")

    def write_json(self, path, obj):
        self.write(path, json.dumps(obj, indent=1).encode())

    def write_npy(self, path, array):
        import numpy as np
        buf = io.BytesIO()
        np.save(buf, array)
        self.write(path, buf.getvalue())
