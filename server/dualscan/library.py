"""The library: the roll folders on the NAS, newest first, with pictures made on the stick.

Pictures are made once and kept in a cache on the stick, named after what they show (the
file's size and time, and for a Dual Scan negative its edits and the roll's conversion), so
opening the library again reads nothing from the NAS but the list of folders.

A folder Dual Scan made holds raw negatives (*_raw.tif) and a hidden .dualscan folder with
the 2000-pixel copies the iPad edited on, their histograms and the edits (roll.json). Those
are rendered as positives the way the iPad shows them. Any other folder on the share is
shown as it is: JPEG, PNG and 8-bit TIFF.
"""
import datetime
import hashlib
import io
import json
import os
import re
import threading

import numpy as np
from PIL import Image

from . import imaging
from .nas import SIDECAR, NasError

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
SIZES = {"thumb": 960, "large": 2400}
SKIP = ("@", "#", ".")          # Synology's @eaDir, #recycle, #snapshot; hidden files
DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def plain_name(name):
    """A folder or file name from the page: one path element, nothing hidden."""
    return bool(name) and "/" not in name and "\\" not in name and "\x00" not in name and not name.startswith(SKIP)


class Library:
    def __init__(self, nas, cache_dir, cache_limit=2 * 1024 ** 3):
        self.nas = nas
        self.cache_dir = cache_dir
        self.cache_limit = cache_limit
        self.lock = threading.Lock()
        self.making = threading.Lock()      # one picture at a time: the stick has 2 GB
        self.folders_seen = {}              # name → (mtime_ns, [frame names])
        self.looks = {}                     # folder → (roll.json stat, look)
        self.written = 0
        os.makedirs(cache_dir, exist_ok=True)

    # Folders

    def _ready(self):
        try:
            self.nas.ensure_mounted()
        except NasError:
            self.nas._touch_root()          # mounts it, if it can
            self.nas.ensure_mounted()

    def _frames(self, path):
        names = []
        with os.scandir(path) as it:
            for e in it:
                n = e.name
                if n.startswith(SKIP) or n.endswith(".part") or not n.lower().endswith(IMAGE_EXT):
                    continue
                if e.is_file():
                    names.append(n)
        return sorted(names)

    def folders(self):
        """[{name, count, date, cover, v}] newest first."""
        self._ready()
        out = []
        with os.scandir(self.nas.root) as it:
            entries = [e for e in it if not e.name.startswith(SKIP) and e.is_dir()]
        seen = {}
        for e in entries:
            mtime = e.stat().st_mtime_ns
            known = self.folders_seen.get(e.name)
            frames = known[1] if known and known[0] == mtime else self._frames(e.path)
            seen[e.name] = (mtime, frames)
            m = DATE.match(e.name)
            day = f"{m[1]}-{m[2]}-{m[3]}" if m else datetime.date.fromtimestamp(mtime / 1e9).isoformat()
            cover = frames[0] if frames else None
            out.append({"name": e.name, "count": len(frames), "date": day, "mtime": mtime,
                        "cover": cover, "v": self.key(e.name, cover, "thumb") if cover else None})
        with self.lock:
            self.folders_seen = seen
        out.sort(key=lambda f: (f["date"], f["mtime"]), reverse=True)
        for f in out:
            del f["mtime"]
        return out

    def folder(self, name):
        """{name, frames: [{name, v, large}]}"""
        self._ready()
        path = self._path(name)
        frames = self._frames(path)
        return {"name": name, "frames": [{"name": n, "v": self.key(name, n, "thumb"),
                                          "large": self.key(name, n, "large")} for n in frames]}

    def _path(self, folder, file=None):
        if not plain_name(folder) or (file is not None and not plain_name(file)):
            raise FileNotFoundError(folder)
        path = os.path.join(self.nas.root, folder, *([file] if file else []))
        if not os.path.realpath(path).startswith(self.nas.root + os.sep) or not os.path.exists(path):
            raise FileNotFoundError(path)
        return path

    # The look of a Dual Scan roll

    def look(self, folder):
        """{film, analysis, frames: {file: {number, rotation, edit}}} for a folder Dual Scan made, else None."""
        side = os.path.join(self.nas.root, folder, SIDECAR)
        try:
            st = os.stat(os.path.join(side, "roll.json"))
        except OSError:
            return None
        stamp = (st.st_size, st.st_mtime_ns)
        with self.lock:
            known = self.looks.get(folder)
        if known and known[0] == stamp:
            return known[1]
        with open(os.path.join(side, "roll.json")) as fh:
            roll = json.load(fh)
        frames = roll.get("frames", {})
        hist, bases = None, []
        for info in frames.values():
            try:
                h = np.load(os.path.join(side, f"{info['number']:03d}.hist.npy"))
            except (OSError, ValueError):
                continue
            hist = h if hist is None else hist + h
            if info.get("base"):
                bases.append(info["base"])
        base = roll.get("filmBase") if roll.get("baseSource") != "measured" and roll.get("filmBase") else (
            [min(b[c] for b in bases) for c in range(3)] if bases else None)
        look = {"film": roll.get("film", "color"), "analysis": imaging.analyze(hist, base), "frames": frames}
        with self.lock:
            self.looks[folder] = (stamp, look)
        return look

    # Pictures

    def key(self, folder, file, size):
        """Names the picture after everything that changes it."""
        path = self._path(folder, file)
        st = os.stat(path)
        parts = [folder, file, size, st.st_size, st.st_mtime_ns]
        look = self.look(folder)
        if look and file in look["frames"]:
            info = look["frames"][file]
            parts += [look["film"], [round(x, 4) for x in look["analysis"]["lo"] + look["analysis"]["hi"]],
                      info.get("rotation", 0), info.get("edit")]
        return hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:20]

    def picture(self, folder, file, size):
        """A JPEG of the frame, from the cache or made now."""
        if size not in SIZES:
            raise FileNotFoundError(size)
        key = self.key(folder, file, size)
        cached = os.path.join(self.cache_dir, f"{key}.jpg")
        try:
            with open(cached, "rb") as fh:
                data = fh.read()
            os.utime(cached)                # the cache forgets what was used longest ago
            return data, key
        except OSError:
            pass
        with self.making:
            data = self._make(folder, file, SIZES[size])
        tmp = cached + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, cached)
        self.written += 1
        if self.written % 20 == 1:
            self._prune()
        return data, key

    def _make(self, folder, file, edge):
        path = self._path(folder, file)
        look = self.look(folder)
        if look and file in look["frames"]:
            info = look["frames"][file]
            proxy = os.path.join(self.nas.root, folder, SIDECAR, f"{info['number']:03d}.npy")
            try:
                img = np.load(proxy)
            except (OSError, ValueError):
                img = imaging.downscale(imaging.read_tiff16(path), 2000)
            img = imaging.rotate(img, info.get("rotation", 0))
            img = imaging.resize(img, edge)
            edit = {**_default_edit(), **(info.get("edit") or {})}
            return imaging.jpeg(imaging.render(img, imaging.params(look["analysis"], edit, look["film"])), 88)
        try:
            with Image.open(path) as im:
                im.draft("RGB", (edge, edge))      # JPEGs decode small, which is fast on the stick
                im = im.convert("RGB")
        except (OSError, ValueError):
            # Pillow can't make RGB of a 16-bit TIFF; this reads those, shown as they are.
            img = imaging.resize(imaging.read_tiff16(path), edge)
            im = Image.fromarray((img >> 8).astype(np.uint8), "RGB")
        im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        return buf.getvalue()

    def _prune(self):
        try:
            files = [(e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(self.cache_dir) if e.name.endswith(".jpg")]
        except OSError:
            return
        total = sum(f[1] for f in files)
        for _, size, path in sorted(files):
            if total <= self.cache_limit:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass


def _default_edit():
    from .controller import DEFAULT_EDIT
    return dict(DEFAULT_EDIT)
