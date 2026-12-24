"""The roll and the scanner, as one state that the iPad watches.

One thread owns the scanner (SANE is not thread-safe). It connects, waits for the lamp,
previews a strip as soon as the holder goes in, scans the queue and ejects. Everything
else (the web server) only changes the state under the lock and hands the scanner
thread a command.
"""
import datetime
import itertools
import json
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time

import numpy as np

from . import imaging
from .exports import Export, safe_name
from .nas import SIDECAR, NasError
from .scanner import Cancelled, NoHolder, ScannerError

EDIT_EDGE = 2000          # long edge of the copy the iPad edits on
DEFAULT_EDIT = {"exposure": 0, "contrast": 30, "black": 0, "white": 0,
                "temp": 0, "tint": 0, "saturation": 100, "wb": [0, 0, 0],
                "cyan": 0, "magenta": 0, "yellow": 0, "density": 0}    # C/M/Y/D in Noritsu steps
EDIT_KEYS = set(DEFAULT_EDIT)
# Source versions are unique across rolls and restarts, so the iPad never keeps a stale copy.
_versions = itertools.count(int(time.time() * 1000) % 1_000_000_000)


class Frame:
    def __init__(self, number, position):
        self.number = number            # on the roll: strip 1 is 1–6, strip 2 is 7–12, …
        self.position = position        # place in the holder, 1...6
        self.reset()

    def reset(self):
        self.phase = "empty"            # empty previewing previewed queued scanning scanned exported
        self.skipped = False
        self.progress = 0.0
        self.rotation = 0
        self.edit = dict(DEFAULT_EDIT)
        self.source = None              # what the iPad edits: the preview, then the scan's proxy
        self.source_version = 0
        self.full_size = None
        self.raw_path = None
        self.exposure = None
        self.focus = None
        self.base = None                # the film base measured on the scan, for the library
        self.error = None

    @property
    def name(self):
        return f"{self.number:02d}"

    @property
    def scanned(self):
        return self.phase in ("scanned", "exported")

    def to_json(self):
        return {
            "number": self.number, "name": self.name, "position": self.position, "phase": self.phase,
            "skipped": self.skipped, "progress": round(self.progress, 3), "rotation": self.rotation,
            "edit": self.edit, "sourceVersion": self.source_version if self.scanned or self.source is not None else 0,
            "sourceKind": "scan" if self.scanned else ("preview" if self.source is not None else None),
            "fullSize": self.full_size, "exposure": self.exposure, "focus": self.focus, "error": self.error,
        }


class Stream:
    """One open page. A page that reconnects has two for a while."""
    def __init__(self, page):
        self.page = page


class Controller:
    def __init__(self, make_scanner, data_root, find_scanner=None, nas=None):
        self.make_scanner = make_scanner      # () -> scanner, or None while there is none
        self.data_root = data_root
        # With a NAS, every roll gets a folder there when it starts and scans go nowhere else.
        self.nas = nas
        self.nas_status = None                # checking ok failed
        self.nas_error = None
        self.session = secrets.token_hex(8)   # which NAS folder is this roll's
        self.sidecar_written = None
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.version = 0
        self.commands = queue.Queue()
        self.scanner = None

        self.connection = "searching"         # searching opening warming ready failed
        self.connection_message = None
        self.warmup_until = None
        self.extra_warmup = 2                 # minutes, after the driver's own lamp wait
        self.holder_in = False
        self.preview_running = False
        self.queue_running = False
        self.pause_requested = False
        self.active = None
        self.message = None

        self.day = datetime.date.today().isoformat()
        self.roll_name = "Roll 01"
        self.roll_folder = None
        self.film = "color"
        self.film_base = None
        self.base_source = "measured"
        self.settings = {"dpi": 3200, "autoExposure": True, "autofocus": True, "multiSample": False,
                         "exposure": [100, 100, 100]}
        self.strip_number = 1
        self.frames = self._strip(1)
        self.earlier = []                     # scanned frames of earlier strips
        self.exports = {}                     # id → Export, the last few
        self.downloads = {}                   # id → [files sent, files], while they download
        self.pages = []                       # the streams to open pages, the one that gets the Dial last
        self.turns = []                       # what the Dial did that this page hasn't heard yet
        self._load()
        self._clean_old_rolls()

    # State

    def _strip(self, n):
        return [Frame((n - 1) * 6 + p, p) for p in range(1, 7)]

    def touch(self):
        """Call with the lock held: tells everyone watching that the state changed."""
        self.version += 1
        self.changed.notify_all()
        self._save_soon()

    def state(self):
        with self.lock:
            s = self.scanner
            dial = self.dial.to_json() if self.dial else None
            return {
                "version": self.version,
                "scanner": {
                    "connection": self.connection, "message": self.connection_message,
                    "name": getattr(s, "display_name", None), "simulated": getattr(s, "simulated", False),
                    "warmupLeft": max(0, self.warmup_until - time.time()) if self.warmup_until and self.connection == "warming" else 0,
                    "extraWarmup": self.extra_warmup, "holderIn": self.holder_in,
                    "resolutions": getattr(s, "resolutions", [800, 1600, 3200]),
                },
                "previewRunning": self.preview_running, "queueRunning": self.queue_running,
                "pauseRequested": self.pause_requested, "active": self.active.number if self.active else None,
                "message": self.message,
                "downloads": self.downloads,
                "diskFree": self._disk_free(),
                "nas": {"status": self.nas_status, "error": self.nas_error, "root": self.nas.root,
                        "folder": os.path.basename(self.roll_folder) if self.roll_folder and self.nas_status == "ok" else None}
                       if self.nas else None,
                "canShutDown": self.can_shut_down,
                "network": self.network.to_json() if self.network else None,
                "dial": {**dial, "page": self.pages[-1].page if self.pages else None} if dial else None,
                "update": self.updater.to_json() if self.updater else None,
                "roll": {"name": self.roll_name, "film": self.film, "filmBase": self.film_base,
                         "baseSource": self.base_source, "settings": self.settings, "strip": self.strip_number},
                "frames": [f.to_json() for f in self.frames],
                "earlier": [f.to_json() for f in self.earlier],
            }

    def _disk_free(self):
        if self.nas:
            return self.nas.free()
        try:
            return shutil.disk_usage(self.data_root).free
        except OSError:
            return None

    can_shut_down = False
    library = None
    updater = None
    network = None
    dial = None
    requests = 0                # being answered now, downloads and open pages included

    def shut_down(self):
        """Turns the stick off cleanly (systemd, allowed for this user by install.sh)."""
        with self.lock:
            if self.queue_running or not self.can_shut_down:
                return False
        if self.scanner:
            self.scanner.cancel()
        subprocess.Popen(["sudo", "-n", "/usr/bin/systemctl", "poweroff"])
        return True

    def frame(self, number):
        for f in self.frames + self.earlier:
            if f.number == number:
                return f
        return None

    # The Dial: one page gets its actions, or two iPads would both change the value

    def dial_action(self, *action):
        with self.lock:
            if not self.pages:
                return
            last = self.turns[-1] if self.turns else None
            if action[0] in ("turn", "zoom") and last and last[0] == action[0]:
                last[1] += action[1]            # a quick turn is one message
            else:
                self.turns.append(list(action))
            self.changed.notify_all()

    def page_opened(self, page):
        with self.lock:
            stream = Stream(page)
            self.pages.append(stream)
            self._dial_moved()
            return stream

    def page_touched(self, page):
        with self.lock:
            for stream in [s for s in self.pages if s.page == page][-1:]:
                self.pages.remove(stream)
                self.pages.append(stream)
                self._dial_moved()

    def page_gone(self, stream):
        with self.lock:
            self.pages.remove(stream)
            self._dial_moved()

    def _dial_moved(self):
        self.turns = []
        if self.dial:
            self.touch()

    def dial_turns(self, stream):
        """What the Dial did, for the page it works on."""
        with self.lock:
            if not self.turns or self.pages[-1] is not stream:
                return []
            turns, self.turns = self.turns, []
            return turns

    # Commands from the iPad

    def queue_frames(self, numbers, on=True):
        with self.lock:
            for f in self.frames:
                if f.number not in numbers:
                    continue
                if on and f.phase == "previewed" and not f.skipped:
                    f.phase = "queued"
                elif not on and f.phase == "queued":
                    f.phase = "previewed"
            self.touch()

    def skip(self, numbers, skipped):
        with self.lock:
            for f in self.frames:
                if f.number in numbers and not f.scanned:
                    f.skipped = skipped
                    if skipped and f.phase == "queued":
                        f.phase = "previewed"
            self.touch()

    def start_queue(self):
        with self.lock:
            if not any(f.phase == "queued" for f in self.frames):
                return
            if self.nas and self.nas_status != "ok":
                # Scans go to the NAS or nowhere: never to the stick instead.
                self.message = f"Not scanning: the NAS isn't reachable. {self.nas_error or ''}".strip()
                self.touch()
                return
        self.commands.put("queue")

    def pause_queue(self):
        with self.lock:
            if self.queue_running:
                self.pause_requested = True
                self.touch()

    def eject(self):
        with self.lock:
            if self.queue_running or self.preview_running or not self.holder_in:
                return
        self.commands.put("eject")

    def skip_warmup(self):
        with self.lock:
            if self.connection == "warming":
                self.warmup_until = time.time()
                self.touch()

    def retry(self):
        with self.lock:
            if self.connection != "failed":
                return
        self.commands.put("retry")

    def set_edit(self, number, edit, rotation=None):
        with self.lock:
            f = self.frame(number)
            if not f:
                return False
            for k, v in edit.items():
                if k in EDIT_KEYS:
                    f.edit[k] = v
            if rotation is not None:
                f.rotation = int(rotation) % 360
            self.touch()
            return True

    def set_roll(self, changes):
        with self.lock:
            if "name" in changes and str(changes["name"]).strip():
                self.roll_name = str(changes["name"]).strip()[:60]
                self._rename_folder()
            if changes.get("film") in ("color", "bw", "slide"):
                self.film = changes["film"]
            if "filmBase" in changes:
                self.film_base = changes["filmBase"]
                self.base_source = changes.get("baseSource", "picked" if changes["filmBase"] else "measured")
            if "settings" in changes:
                s = changes["settings"]
                if s.get("dpi") in getattr(self.scanner, "resolutions", [800, 1600, 3200]):
                    self.settings["dpi"] = s["dpi"]
                for k in ("autoExposure", "autofocus", "multiSample"):
                    if k in s:
                        self.settings[k] = bool(s[k])
            if "extraWarmup" in changes:
                self.extra_warmup = max(0, min(15, int(changes["extraWarmup"])))
            self.touch()

    def _rename_folder(self):
        """Call with the lock held: the roll's NAS folder follows its name."""
        if not (self.nas and self.roll_folder and self.nas_status == "ok"):
            return
        try:
            new = self.nas.rename_folder(self.roll_folder, self.day, self.roll_name)
        except NasError as e:
            self.message = f"{e} The scans stay in {os.path.basename(self.roll_folder)}."
            return
        if new != self.roll_folder:
            old, self.roll_folder = self.roll_folder, new
            for f in self.frames + self.earlier:
                if f.raw_path and f.raw_path.startswith(old + os.sep):
                    f.raw_path = new + f.raw_path[len(old):]
            self.sidecar_written = None

    def open_session(self):
        """With a NAS: makes this roll's folder there, or says loudly why it can't. Blocks for up to
        the NAS timeout, so the web server and the scanner thread call it aside."""
        if not self.nas:
            return
        with self.lock:
            self.nas_status, self.nas_error = "checking", None
            folder, session, day, name = self.roll_folder, self.session, self.day, self.roll_name
            self.touch()
        error = None
        try:
            self.nas.check()
            if not self.nas.owns(folder, session):
                folder = self.nas.new_folder(day, name, session)
        except NasError as e:
            error = str(e)
        except OSError as e:
            error = f"The NAS: {e.strerror or e}."
        with self.lock:
            if self.session != session:
                return              # a newer roll started meanwhile
            if error:
                self.nas_status, self.nas_error = "failed", error
            else:
                self.nas_status, self.roll_folder, self.sidecar_written = "ok", folder, None
            self.touch()

    def retry_nas(self):
        threading.Thread(target=self.open_session, daemon=True, name="nas").start()

    def new_roll(self, name=None):
        with self.lock:
            if self.queue_running or self.preview_running:
                return False
            old = None if self.nas else self.roll_folder      # a roll on the NAS is the archive: it stays
            self.roll_name = (name or self._next_roll_name()).strip()[:60]
            self.roll_folder = None
            self.film_base, self.base_source = None, "measured"
            self.strip_number = 1
            self.frames = self._strip(1)
            self.earlier = []
            self.day = datetime.date.today().isoformat()
            self.session = secrets.token_hex(8)
            self.touch()
        if self.nas:
            self.retry_nas()
        # The stick only holds a roll while you work on it: the old one goes now.
        if old:
            threading.Thread(target=self._remove_roll, args=(old,), daemon=True).start()
        if self.holder_in:
            self.commands.put("preview")
        return True

    def _is_roll_folder(self, path):
        return os.path.isdir(os.path.join(path, "Raw")) or os.path.isdir(os.path.join(path, ".work"))

    def _remove_roll(self, path):
        if self.nas and os.path.realpath(path).startswith(self.nas.root + os.sep):
            return                  # never anything on the NAS
        if os.path.dirname(os.path.abspath(path)) == os.path.abspath(self.data_root) and self._is_roll_folder(path):
            shutil.rmtree(path, ignore_errors=True)

    def _clean_old_rolls(self):
        """At start: delete rolls left behind (a crash, a pulled plug), keep only the current one."""
        keep = os.path.abspath(self.roll_folder) if self.roll_folder else None
        try:
            names = os.listdir(self.data_root)
        except OSError:
            return
        for n in names:
            path = os.path.abspath(os.path.join(self.data_root, n))
            if path != keep and self._is_roll_folder(path) and not (self.nas and path.startswith(self.nas.root + os.sep)):
                shutil.rmtree(path, ignore_errors=True)

    def _next_roll_name(self):
        digits = "".join(ch for ch in self.roll_name if ch.isdigit())
        return f"Roll {int(digits) + 1:02d}" if digits else "Roll 01"

    # Files

    def folder(self):
        """Where this roll's files go: <data>/<date> <roll>; fixed once the first scan is saved.
        With a NAS: the folder made there when the roll started, and nowhere else."""
        if self.nas:
            if not self.roll_folder or self.nas_status != "ok":
                raise NasError(self.nas_error or "This roll has no folder on the NAS.")
            return self.roll_folder
        if not self.roll_folder:
            self.roll_folder = os.path.join(self.data_root, f"{self.day} {safe_name(self.roll_name)}")
        return self.roll_folder

    def stem(self, f):
        return f"{safe_name(self.roll_name).replace(' ', '')}_{f.name}"

    def _work(self):
        if self.nas:
            return os.path.join(self.folder(), SIDECAR)       # made by the first write there
        d = os.path.join(self.folder(), ".work")
        os.makedirs(d, exist_ok=True)
        return d

    def source_bytes(self, number):
        """The iPad's copy to edit: width, height and little-endian 16-bit RGB."""
        with self.lock:
            f = self.frame(number)
            src = f.source if f else None
            if src is None and f and f.scanned:
                path = os.path.join(self._work(), f"{f.number:03d}.npy")
                if os.path.exists(path):
                    src = np.load(path)
        if src is None:
            return None
        h, w, _ = src.shape
        return w, h, np.ascontiguousarray(src, dtype="<u2").tobytes()

    def prepare_export(self, numbers, formats, analysis, max_edge=None, quality=92):
        """Remembers what to export, with the edits as they are now. Rendering waits for the download."""
        with self.lock:
            frames = [f for f in map(self.frame, numbers) if f and f.scanned and f.raw_path]
            formats = [x for x in ("jpeg", "tiff", "raw") if x in formats]
            if not frames or not formats:
                raise ScannerError("There is nothing to export.")
            files, photos = [], {}
            for f in frames:
                stem = self.stem(f)
                look = (f.raw_path, f.rotation, imaging.params(analysis, dict(f.edit), self.film), max_edge, quality)
                keep = self._nas_export_dir(f)
                photos[f.number] = self._kept(lambda look=look: self._render("jpeg", *look), keep, f"{stem}.jpg")
                for fmt in formats:
                    name, mime = {"jpeg": (f"{stem}.jpg", "image/jpeg"), "tiff": (f"{stem}.tif", "image/tiff"),
                                  "raw": (f"{stem}_raw.tif", "image/tiff")}[fmt]
                    make = lambda fmt=fmt, look=look: self._render(fmt, *look)
                    # The raw scan is on the NAS already; the finished photos get a copy beside it.
                    files.append((name, mime, make if fmt == "raw" else self._kept(make, keep, name)))
            e = Export(secrets.token_urlsafe(9), safe_name(self.roll_name).replace(" ", ""), frames, files, photos)
            self.exports[e.id] = e
            for old in list(self.exports)[:-8]:
                del self.exports[old]
            return e

    def _nas_export_dir(self, f):
        """Call with the lock held: <roll folder on the NAS>/Export for a frame scanned to the NAS, else None."""
        if not (self.nas and f.raw_path and f.raw_path.startswith(self.nas.root + os.sep)):
            return None
        return os.path.join(os.path.dirname(f.raw_path), "Export")

    def _kept(self, make, folder, name):
        """`make`, which also leaves a copy of what it made on the NAS. The download never waits on a
        failed copy: it goes ahead, and the page says the copy is missing."""
        if not folder:
            return make

        def run():
            data = make()
            try:
                self.nas.write(os.path.join(folder, name), data)
            except NasError as e:
                with self.lock:
                    self.message = f"Exported, but {name} isn't on the NAS: {e}"
                    self.touch()
            return data
        return run

    def _render(self, fmt, raw_path, rotation, P, max_edge, quality):
        if fmt == "raw":
            with open(raw_path, "rb") as fh:
                return fh.read()
        img = imaging.rotate(imaging.read_tiff16(raw_path), rotation)
        if max_edge:
            img = imaging.resize(img, int(max_edge))
        if fmt == "tiff":
            return imaging.tiff16(imaging.render(img, P, bits=16))
        return imaging.jpeg(imaging.render(img, P, bits=8), quality)

    def downloading(self, e, sent):
        """How far a download is, for the page; None when it is over."""
        with self.lock:
            if sent is None:
                self.downloads.pop(e.id, None)
            else:
                self.downloads[e.id] = [sent, len(e.files)]
            self.touch()

    def exported(self, e):
        """The whole download reached the iPad."""
        with self.lock:
            for f in e.frames:
                if f.phase == "scanned":
                    f.phase = "exported"
            self.touch()

    def export_failed(self, error):
        with self.lock:
            self.message = f"The download stopped: {error}"
            self.touch()

    # Saved between restarts

    def _state_path(self):
        return os.path.join(self.data_root, "state.json")

    def _save_soon(self):
        self._dirty = True

    def save(self):
        with self.lock:
            if not getattr(self, "_dirty", False):
                return
            self._dirty = False

            def fr(f):
                return {"number": f.number, "position": f.position, "phase": f.phase, "skipped": f.skipped,
                        "rotation": f.rotation, "edit": f.edit, "fullSize": f.full_size, "raw": f.raw_path,
                        "exposure": f.exposure, "focus": f.focus, "base": f.base}
            data = {"session": self.session, "day": self.day, "name": self.roll_name, "folder": self.roll_folder, "film": self.film,
                    "filmBase": self.film_base, "baseSource": self.base_source, "settings": self.settings,
                    "extraWarmup": self.extra_warmup, "strip": self.strip_number,
                    "frames": [fr(f) for f in self.frames], "earlier": [fr(f) for f in self.earlier]}
            # As text: the frames' edit dicts change in place, so a kept dict would always look written.
            sidecar = json.dumps(self._sidecar(), indent=1) if self.nas and self.nas_status == "ok" and self.roll_folder else None
            folder = self.roll_folder
        os.makedirs(self.data_root, exist_ok=True)
        tmp = self._state_path() + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self._state_path())
        if sidecar and sidecar != self.sidecar_written:
            try:
                self.nas.write(os.path.join(folder, SIDECAR, "roll.json"), sidecar.encode())
                self.sidecar_written = sidecar
            except NasError:
                pass                # the next scan says so loudly; the edits are written when it's back

    def _sidecar(self):
        """Call with the lock held: the edits, for the library to show the roll as it looks here."""
        frames = {}
        for f in self.earlier + self.frames:
            if f.scanned and f.raw_path and f.raw_path.startswith(self.roll_folder + os.sep):
                frames[os.path.basename(f.raw_path)] = {"number": f.number, "rotation": f.rotation,
                                                        "edit": f.edit, "base": f.base}
        return {"name": self.roll_name, "film": self.film, "filmBase": self.film_base,
                "baseSource": self.base_source, "frames": frames}

    def _load(self):
        try:
            with open(self._state_path()) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return
        self.day, self.roll_name, self.roll_folder = d["day"], d["name"], d.get("folder")
        self.session = d.get("session", self.session)
        self.film, self.film_base, self.base_source = d["film"], d.get("filmBase"), d.get("baseSource", "measured")
        self.settings.update(d.get("settings", {}))
        self.extra_warmup = d.get("extraWarmup", 2)
        self.strip_number = d["strip"]

        def fr(x):
            f = Frame(x["number"], x["position"])
            f.skipped, f.rotation, f.edit = x["skipped"], x["rotation"], {**DEFAULT_EDIT, **x["edit"]}
            f.full_size, f.raw_path, f.exposure, f.focus = x["fullSize"], x["raw"], x["exposure"], x["focus"]
            f.base = x.get("base")
            # Only finished scans survive a restart; the holder may have changed meanwhile.
            # A scan on the NAS isn't looked for now: with the NAS off that would hang, then forget it.
            on_nas = self.nas and f.raw_path and f.raw_path.startswith(self.nas.root + os.sep)
            if x["phase"] in ("scanned", "exported") and f.raw_path and (on_nas or os.path.exists(f.raw_path)):
                f.phase = x["phase"]
                f.source_version = next(_versions)
            return f
        self.earlier = [f for f in map(fr, d["earlier"]) if f.scanned]
        self.frames = [fr(x) for x in d["frames"]]

    # The scanner thread

    def run(self):
        threading.Thread(target=self._saver, daemon=True).start()
        if self.nas:
            self.retry_nas()
        while True:
            try:
                self._connect()
                self._loop()
            except Exception as e:      # keep serving the iPad whatever the scanner does
                self._failed(str(e) if isinstance(e, ScannerError) else f"{type(e).__name__}: {e}")
                self._wait_for("retry")
            if self.scanner:
                self.scanner.close()
                self.scanner = None

    def _failed(self, message):
        """The scanner stopped. The frame it was on goes back a step, so trying again picks it up."""
        with self.lock:
            for f in self.frames:
                f.phase = {"previewing": "empty", "scanning": "queued"}.get(f.phase, f.phase)
            self.connection, self.connection_message = "failed", message
            self.touch()

    def _saver(self):
        while True:
            time.sleep(2)
            try:
                self.save()
            except OSError:
                pass

    def _wait_for(self, command):
        while self.commands.get() != command:
            pass

    def _connect(self):
        with self.lock:
            self.connection, self.connection_message, self.holder_in = "searching", None, False
            self.touch()
        while True:
            s = self.make_scanner()
            if s:
                break
            time.sleep(2)
        with self.lock:
            self.scanner = s
            self.connection = "opening"
            self.touch()
        s.open()
        with self.lock:
            self.connection = "warming"
            self.warmup_until = time.time() + (0 if s.simulated else self.extra_warmup * 60)
            self.touch()
        while time.time() < self.warmup_until:
            time.sleep(0.25)
            with self.lock:
                self.touch()        # the countdown
        with self.lock:
            self.connection = "ready"
            self.touch()

    def _loop(self):
        while True:
            if not self.holder_in:
                if self.scanner.holder_present():
                    with self.lock:
                        self.holder_in = True
                        self.touch()
                    self._preview_all()
                else:
                    self._next(timeout=1.5)     # drops commands that need a holder
                continue
            cmd = self._next(timeout=None)
            if cmd == "queue":
                if self._run_queue() and not self._strip_has_more():
                    self._eject()
            elif cmd == "eject":
                self._eject()
            elif cmd == "preview":
                self._preview_all()

    def _next(self, timeout):
        try:
            return self.commands.get(timeout=timeout)
        except queue.Empty:
            return None

    def _strip_has_more(self):
        with self.lock:
            return any(not f.skipped and not f.scanned and f.phase != "scanning" for f in self.frames)

    def _eject(self):
        try:
            self.scanner.eject()
        except ScannerError as e:
            with self.lock:
                self.message = str(e)
        self._holder_out()

    def _holder_out(self):
        """Ejected, or pulled out by hand: what goes in next may be another strip."""
        with self.lock:
            self.holder_in = False
            if any(f.scanned for f in self.frames):
                # The next strip: its frames continue the numbering.
                for f in self.frames:
                    if f.scanned:
                        f.source = None         # read back from disk when asked
                        self.earlier.append(f)
                self.strip_number += 1
                self.frames = self._strip(self.strip_number)
            else:
                for f in self.frames:
                    f.reset()                   # nothing scanned: the same strip can go back in
            self.touch()

    def _preview_all(self):
        with self.lock:
            self.preview_running = True
            self.touch()
        try:
            for f in self.frames:
                with self.lock:
                    if f.phase != "empty":
                        continue
                    f.phase, f.progress, self.active = "previewing", 0.0, f
                    self.touch()
                try:
                    r = self.scanner.scan(f.position, self.settings, True, self._progress(f))
                except NoHolder:
                    self._holder_out()
                    return
                with self.lock:
                    f.source = r.image
                    f.source_version = next(_versions)
                    f.exposure = r.exposure
                    if f.phase == "previewing":
                        f.phase = "previewed"
                    self.touch()
        finally:
            with self.lock:
                self.preview_running, self.active = False, None
                self.touch()

    def _progress(self, f):
        last = [0.0]

        def report(p):
            if p - last[0] >= 0.02 or p >= 1:
                last[0] = p
                with self.lock:
                    f.progress = p
                    self.touch()
        return report

    def _run_queue(self):
        """Scans the queue; True when it ran out (not paused or cancelled, holder still in).
        Any other scanner error means reconnecting, so it goes up to `run`."""
        with self.lock:
            self.queue_running, self.pause_requested = True, False
            self.touch()
        try:
            while True:
                with self.lock:
                    if self.pause_requested:
                        return False
                    f = next((x for x in self.frames if x.phase == "queued"), None)
                    if not f:
                        return True
                    f.phase, f.progress, f.error, self.active = "scanning", 0.0, None, f
                    settings = dict(self.settings)
                    self.touch()
                try:
                    r = self.scanner.scan(f.position, settings, False, self._progress(f))
                except Cancelled:
                    with self.lock:
                        f.phase = "queued"
                    return False
                except NoHolder as e:
                    with self.lock:
                        self.message = str(e)
                    self._holder_out()
                    return False
                try:
                    self._finish(f, r)
                except NasError as e:
                    # Not saved anywhere: the frame goes back in the queue and the queue stops.
                    with self.lock:
                        f.phase, f.progress, f.error = "queued", 0.0, str(e)
                        self.nas_status, self.nas_error = "failed", str(e)
                        self.message = f"Stopped: frame {f.name} couldn't be saved to the NAS. {e}"
                        self.touch()
                    return False
        finally:
            with self.lock:
                self.queue_running, self.pause_requested, self.active = False, False, None
                self.touch()

    def _finish(self, f, r):
        """Keeps the raw scan and makes the copy the iPad edits."""
        img = r.image
        proxy = imaging.downscale(img, EDIT_EDGE)
        base = imaging.estimate_base(proxy)
        with self.lock:
            if self.nas:
                raw_dir = self.folder()                 # the frames sit right in the roll's folder
            else:
                raw_dir = os.path.join(self.folder(), "Raw")
            path = os.path.join(raw_dir, f"{self.stem(f)}_raw.tif")
            work = self._work()
        if self.nas:
            self.nas.write(path, imaging.tiff16(img, linear=True))
            self.nas.write_npy(os.path.join(work, f"{f.number:03d}.npy"), proxy)
            self.nas.write_npy(os.path.join(work, f"{f.number:03d}.hist.npy"), imaging.histogram(proxy))
        else:
            os.makedirs(raw_dir, exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(imaging.tiff16(img, linear=True))
            np.save(os.path.join(work, f"{f.number:03d}.npy"), proxy)
        with self.lock:
            f.base = base
            f.raw_path = path
            f.full_size = [img.shape[1], img.shape[0]]
            f.exposure, f.focus = r.exposure, r.focus
            f.source = proxy
            f.source_version = next(_versions)
            f.phase = "scanned"
            self.touch()
