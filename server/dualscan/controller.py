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
from .backup import BackupError
from .exports import Export, safe_name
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
        self.error = None
        self.backed_up = False          # the raw scan is on the backup stick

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
            "backedUp": self.backed_up,
        }


class Stream:
    """One open page. A page that reconnects has two for a while."""
    def __init__(self, page):
        self.page = page


class Controller:
    def __init__(self, make_scanner, data_root, find_scanner=None):
        self.make_scanner = make_scanner      # () -> scanner, or None while there is none
        self.data_root = data_root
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
        self.backup_folder = None             # this roll's folder on the backup stick, once it has one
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
                "canShutDown": self.can_shut_down,
                "network": self.network.to_json() if self.network else None,
                "dial": {**dial, "page": self.pages[-1].page if self.pages else None} if dial else None,
                "update": self.updater.to_json() if self.updater else None,
                "backup": {**self.backup.to_json(), "folder": self.backup_folder,
                           "missing": len(self._not_backed_up())} if self.backup else None,
                "roll": {"name": self.roll_name, "film": self.film, "filmBase": self.film_base,
                         "baseSource": self.base_source, "settings": self.settings, "strip": self.strip_number},
                "frames": [f.to_json() for f in self.frames],
                "earlier": [f.to_json() for f in self.earlier],
            }

    def _disk_free(self):
        try:
            return shutil.disk_usage(self.data_root).free
        except OSError:
            return None

    can_shut_down = False
    backup = None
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
            self._sidecar_due = True
            self.touch()
            return True

    def set_roll(self, changes):
        with self.lock:
            if "name" in changes and str(changes["name"]).strip():
                self.roll_name = str(changes["name"]).strip()[:60]
                self._rename_backup_folder()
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

    def new_roll(self, name=None, force=False):
        """Starts the next roll and deletes this one from the stick. With a backup stick in use,
        scans that aren't on it yet are only deleted with `force`: else {"confirm": how many}."""
        with self.lock:
            if self.queue_running or self.preview_running:
                return False
            if self.backup and not force and self._not_backed_up():
                return {"confirm": len(self._not_backed_up())}
            old = self.roll_folder
            self.backup_folder = None
            self.roll_name = (name or self._next_roll_name()).strip()[:60]
            self.roll_folder = None
            self.film_base, self.base_source = None, "measured"
            self.strip_number = 1
            self.frames = self._strip(1)
            self.earlier = []
            self.day = datetime.date.today().isoformat()
            self.touch()
        # The stick only holds a roll while you work on it: the old one goes now.
        if old:
            threading.Thread(target=self._remove_roll, args=(old,), daemon=True).start()
        if self.holder_in:
            self.commands.put("preview")
        return True

    def _is_roll_folder(self, path):
        return os.path.isdir(os.path.join(path, "Raw")) or os.path.isdir(os.path.join(path, ".work"))

    def _remove_roll(self, path):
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
            if path != keep and self._is_roll_folder(path):
                shutil.rmtree(path, ignore_errors=True)

    def _next_roll_name(self):
        digits = "".join(ch for ch in self.roll_name if ch.isdigit())
        return f"Roll {int(digits) + 1:02d}" if digits else "Roll 01"

    # The backup stick

    def _not_backed_up(self):
        return [f for f in self.earlier + self.frames if f.scanned and not f.backed_up]

    def _backup_dir(self, b):
        """Call with the lock held: this roll's folder on the stick, <date>_<roll>, made the first time."""
        if not self.backup_folder:
            self.backup_folder = b.free_name(f"{self.day}_{safe_name(self.roll_name)}")
            self.touch()
        return self.backup_folder

    def _backup_frame(self, f):
        """Queues the copy of a frame's raw scan, and the edits with it."""
        if not self.backup:
            return

        def job(b):
            with self.lock:
                if f not in self.frames and f not in self.earlier or not f.raw_path:
                    return              # another roll by now
                src, folder = f.raw_path, self._backup_dir(b)
            b.copy(src, os.path.join(folder, os.path.basename(src)))
            self._write_sidecar(b)

        def done():
            with self.lock:
                if f in self.frames or f in self.earlier:
                    f.backed_up = True
                    self.touch()
        self.backup.add(job, done)

    def backup_all(self):
        """A stick was plugged in: copy what isn't on it yet."""
        with self.lock:
            missing = self._not_backed_up()
        for f in missing:
            self._backup_frame(f)

    def _sidecar(self):
        """Call with the lock held: the roll and its edits, so the scans can be developed again later."""
        return json.dumps({
            "roll": self.roll_name, "date": self.day, "film": self.film, "filmBase": self.film_base,
            "frames": {os.path.basename(f.raw_path): {"number": f.number, "rotation": f.rotation, "edit": f.edit}
                       for f in self.earlier + self.frames if f.scanned and f.raw_path},
        }, indent=1).encode()

    def _write_sidecar(self, b):
        with self.lock:
            if not self.backup_folder:
                return
            folder, data = self.backup_folder, self._sidecar()
        b.write(os.path.join(folder, "roll.json"), data)

    def _sidecar_soon(self):
        """From the saver thread: the edits changed, so roll.json on the stick is rewritten."""
        if not (self.backup and self.backup.present and getattr(self, "_sidecar_due", False)):
            return
        with self.lock:
            self._sidecar_due = False
            if not self.backup_folder:
                return
        self.backup.add(self._write_sidecar)

    def _rename_backup_folder(self):
        """Call with the lock held: the roll got a new name, and so does its folder on the stick."""
        old = self.backup_folder
        if not (self.backup and old):
            return

        def job(b):
            with self.lock:
                if self.backup_folder != old:
                    return
                new = f"{self.day}_{safe_name(self.roll_name)}"
            if new != old and not os.path.exists(b.path(new)):
                got = b.rename(old, new)
                with self.lock:
                    if self.backup_folder == old:
                        self.backup_folder = got
                        self.touch()
        self.backup.add(job)

    def eject_backup(self):
        return bool(self.backup) and self.backup.eject()

    def _kept(self, make, name):
        """Call with the lock held: `make`, which also leaves a copy of what it made in the roll's
        Export folder on the backup stick. A failed copy never holds up the download."""
        b = self.backup
        if not b:
            return make

        def run():
            data = make()
            if b.present and not b.ejecting:
                try:
                    with self.lock:
                        folder = self._backup_dir(b)
                    b.write(os.path.join(folder, "Export", name), data)
                except (BackupError, OSError) as e:
                    with self.lock:
                        self.message = f"Exported, but {name} isn't on the backup stick: {getattr(e, 'strerror', None) or e}"
                        self.touch()
            return data
        return run

    # Files

    def folder(self):
        """Where this roll's files go: <data>/<date> <roll>; fixed once the first scan is saved."""
        if not self.roll_folder:
            self.roll_folder = os.path.join(self.data_root, f"{self.day} {safe_name(self.roll_name)}")
        return self.roll_folder

    def stem(self, f):
        return f"{safe_name(self.roll_name).replace(' ', '')}_{f.name}"

    def _work(self):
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
                photos[f.number] = self._kept(lambda look=look: self._render("jpeg", *look), f"{stem}.jpg")
                for fmt in formats:
                    name, mime = {"jpeg": (f"{stem}.jpg", "image/jpeg"), "tiff": (f"{stem}.tif", "image/tiff"),
                                  "raw": (f"{stem}_raw.tif", "image/tiff")}[fmt]
                    make = lambda fmt=fmt, look=look: self._render(fmt, *look)
                    # The raw scan is on the backup stick already; the finished photos get a copy.
                    files.append((name, mime, make if fmt == "raw" else self._kept(make, name)))
            e = Export(secrets.token_urlsafe(9), safe_name(self.roll_name).replace(" ", ""), frames, files, photos)
            self.exports[e.id] = e
            for old in list(self.exports)[:-8]:
                del self.exports[old]
            return e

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
                        "exposure": f.exposure, "focus": f.focus, "backedUp": f.backed_up}
            data = {"day": self.day, "name": self.roll_name, "folder": self.roll_folder,
                    "backupFolder": self.backup_folder, "film": self.film,
                    "filmBase": self.film_base, "baseSource": self.base_source, "settings": self.settings,
                    "extraWarmup": self.extra_warmup, "strip": self.strip_number,
                    "frames": [fr(f) for f in self.frames], "earlier": [fr(f) for f in self.earlier]}
        os.makedirs(self.data_root, exist_ok=True)
        tmp = self._state_path() + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self._state_path())

    def _load(self):
        try:
            with open(self._state_path()) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return
        self.day, self.roll_name, self.roll_folder = d["day"], d["name"], d.get("folder")
        self.backup_folder = d.get("backupFolder")
        self.film, self.film_base, self.base_source = d["film"], d.get("filmBase"), d.get("baseSource", "measured")
        self.settings.update(d.get("settings", {}))
        self.extra_warmup = d.get("extraWarmup", 2)
        self.strip_number = d["strip"]

        def fr(x):
            f = Frame(x["number"], x["position"])
            f.skipped, f.rotation, f.edit = x["skipped"], x["rotation"], {**DEFAULT_EDIT, **x["edit"]}
            f.full_size, f.raw_path, f.exposure, f.focus = x["fullSize"], x["raw"], x["exposure"], x["focus"]
            f.backed_up = x.get("backedUp", False)
            # Only finished scans survive a restart; the holder may have changed meanwhile.
            if x["phase"] in ("scanned", "exported") and f.raw_path and os.path.exists(f.raw_path):
                f.phase = x["phase"]
                f.source_version = next(_versions)
            return f
        self.earlier = [f for f in map(fr, d["earlier"]) if f.scanned]
        self.frames = [fr(x) for x in d["frames"]]

    # The scanner thread

    def run(self):
        threading.Thread(target=self._saver, daemon=True).start()
        if self.backup:
            self.backup.on_arrival = self.backup_all
            if self.backup.present:
                self.backup_all()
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
            self._sidecar_soon()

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
                self._finish(f, r)
        finally:
            with self.lock:
                self.queue_running, self.pause_requested, self.active = False, False, None
                self.touch()

    def _finish(self, f, r):
        """Keeps the raw scan and makes the copy the iPad edits."""
        img = r.image
        with self.lock:
            raw_dir = os.path.join(self.folder(), "Raw")
            path = os.path.join(raw_dir, f"{self.stem(f)}_raw.tif")
            work = self._work()
        os.makedirs(raw_dir, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(imaging.tiff16(img, linear=True))
        proxy = imaging.downscale(img, EDIT_EDGE)
        np.save(os.path.join(work, f"{f.number:03d}.npy"), proxy)
        with self.lock:
            f.raw_path = path
            f.full_size = [img.shape[1], img.shape[0]]
            f.exposure, f.focus = r.exposure, r.focus
            f.source = proxy
            f.source_version = next(_versions)
            self._backup_frame(f)       # queued before the page hears it's done
            f.phase = "scanned"
            self.touch()
