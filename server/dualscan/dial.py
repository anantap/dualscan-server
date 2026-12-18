"""The Ulanzi Dial D100H on the stick's Bluetooth: pairing it, and its buttons and knob as actions for the page.

The Dial is a Bluetooth keyboard that sends media keys and Cmd+C/V/Z. We read it from /dev/input
(install.sh lets this user), keep those keys to ourselves, and turn them into the actions of `ACTIONS`
in app.js. BlueZ's bluetoothctl does the pairing.

Turning the knob while it's held down looks the same as just turning it, so zooming is holding a
left side button and turning.
"""
import fcntl
import glob
import os
import queue
import re
import select
import struct
import subprocess
import threading
import time

NAME = "Ulanzi Dial"
VENDOR, PRODUCT = 0xfff1, 0x0082

# Linux's numbers for what the Dial sends (linux/input-event-codes.h).
EV_KEY, EV_SYN, SYN_DROPPED = 1, 0, 3
SHIFT = (42, 54)
KEY_C, KEY_V, KEY_Z = 46, 47, 44
MUTE, VOLUME_DOWN, VOLUME_UP, NEXT_SONG, PLAY_PAUSE, PREVIOUS_SONG = 113, 114, 115, 163, 164, 165
EVIOCGRAB = 0x40044590
EVENT = struct.Struct("llHHi")

# button: (pressed, held); a left side button changes the setting, or zooms while it's held and you turn.
BUTTONS = {
    "top left": (["previous"], None),
    "top right": (["next"], ["eject"]),
    "right upper": (["undo"], ["reset"]),
    "right lower": (["redo"], ["takePrevious"]),
    "left upper": (["setting", -1], None),
    "left lower": (["setting", 1], None),
    "top middle": (["queue"], None),            # pressed twice: scan
}
KEYS = {PREVIOUS_SONG: "top left", PLAY_PAUSE: "top middle", NEXT_SONG: "top right", KEY_V: "left upper", KEY_C: "left lower"}


class Gestures:
    """Keys in, actions out. `now` is in seconds, so the tests needn't wait."""
    hold = 0.6
    double = 0.35

    def __init__(self, do):
        self.do = do
        self.reset()

    def reset(self):
        self.down = {}              # button → when it went down, or None once that press is used
        self.shift = set()
        self.z = None               # which of the two Z buttons is down
        self.single = None          # when the middle button's first press becomes a single one

    def key(self, code, pressed, now):
        self.tick(now)
        if code in SHIFT:
            (self.shift.add if pressed else self.shift.discard)(code)
        elif code in (VOLUME_UP, VOLUME_DOWN):
            if pressed:
                self._turn(1 if code == VOLUME_UP else -1)
        elif code == MUTE:
            if pressed:
                self.do("press")
        else:
            if code == KEY_Z:       # Shift can be up before Z is, so remember which it was
                if pressed:
                    self.z = "right upper" if self.shift else "right lower"
                button = self.z
            else:
                button = KEYS.get(code)
            if button:
                (self._press if pressed else self._release)(button, now)

    def _turn(self, by):
        held = [b for b in ("left upper", "left lower") if b in self.down]
        for b in held:
            self.down[b] = None
        self.do("zoom" if held else "turn", by)

    def _press(self, button, now):
        if button == "top middle" and self.single is not None:
            self.single = None
            self.do("scan")
            self.down[button] = None
        else:
            self.down[button] = now

    def _release(self, button, now):
        since = self.down.pop(button, None)
        if since is None:
            return
        if button == "top middle":
            self.single = now + self.double
        elif BUTTONS[button][1] or not button.startswith("left") or now - since < self.hold:
            self.do(*BUTTONS[button][0])

    def tick(self, now):
        """Does what only time decides: a button held long enough, or no second press."""
        if self.single is not None and now >= self.single:
            self.single = None
            self.do("queue")
        for button, since in self.down.items():
            if since is not None and BUTTONS[button][1] and now - since >= self.hold:
                self.down[button] = None
                self.do(*BUTTONS[button][1])

    def wait(self, now):
        """Seconds until tick has something to do, or None."""
        ends = [since + self.hold for b, since in self.down.items() if since is not None and BUTTONS[b][1]]
        if self.single is not None:
            ends.append(self.single)
        return max(0, min(ends) - now) if ends else None


class DialError(Exception):
    pass


class Bluetooth:
    """BlueZ, through bluetoothctl."""
    search = 30             # seconds to look for a Dial
    patience = 20           # and for each step after that

    def ready(self):
        return bool(glob.glob("/sys/class/bluetooth/hci*"))

    def _ask(self, *args):
        try:
            r = subprocess.run(["bluetoothctl", *args], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return r.stdout

    def _dials(self, which=()):
        return [m.group(1) for m in re.finditer(r"^Device ([0-9A-F:]{17}) (.*)$", self._ask("devices", *which), re.M)
                if m.group(2).strip().startswith(NAME)]

    def status(self):
        """(paired, connected)"""
        return bool(self._dials(["Paired"])), bool(self._dials(["Connected"]))

    def _until(self, check, seconds, error):
        end = time.monotonic() + seconds
        while True:
            found = check()
            if found:
                return found
            if time.monotonic() > end:
                raise DialError(error)
            time.sleep(0.5)

    def pair(self):
        for old in self._dials():           # a Dial that was paired elsewhere since has forgotten us
            self._ask("remove", old)
        # One bluetoothctl stays open: the search and the pairing end when it does.
        with subprocess.Popen(["bluetoothctl", "--agent", "NoInputNoOutput"], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True) as ctl:
            def say(line):
                ctl.stdin.write(line + "\n")
                ctl.stdin.flush()
            try:
                time.sleep(1)               # it drops what comes before it has found BlueZ
                say("power on")
                say("default-agent")
                say("scan le")
                mac = self._until(self._dials, self.search, "No Dial found. Is it on, and on a channel that's free?")[0]
                say("scan off")
                say(f"pair {mac}")
                self._until(lambda: self._dials(["Paired"]), self.patience, "The Dial didn't pair. Try again.")
                say(f"trust {mac}")
                say(f"connect {mac}")
                self._until(lambda: self._dials(["Connected"]), self.patience, "The Dial is paired but didn't connect. Turn it off and on.")
            except OSError as e:
                raise DialError(f"Bluetooth stopped: {e}")
            finally:
                try:
                    say("quit")
                    ctl.wait(3)
                except (OSError, subprocess.TimeoutExpired):
                    ctl.kill()


class SimulatedBluetooth:
    """Finds a Dial after a moment. Nobody turns it."""

    def __init__(self, delay=2.0):
        self.delay, self.paired = delay, False

    def ready(self):
        return True

    def status(self):
        return self.paired, self.paired

    def pair(self):
        time.sleep(self.delay)
        self.paired = True


def find_inputs():
    """The Dial's /dev/input files: Linux splits it in a keyboard and media keys."""
    out = []
    for d in glob.glob("/sys/class/input/event*"):
        try:
            with open(d + "/device/id/vendor") as v, open(d + "/device/id/product") as p:
                if (int(v.read(), 16), int(p.read(), 16)) == (VENDOR, PRODUCT):
                    out.append("/dev/input/" + os.path.basename(d))
        except (OSError, ValueError):
            pass
    return out


class Dial:
    every = 4               # seconds between looks at Bluetooth
    grace = 8               # gone for less than this doesn't count

    def __init__(self, bluetooth, do, changed=lambda: None):
        """`do(action, *args)` gets the actions; `changed()` is called when to_json() differs."""
        self.bluetooth, self.changed = bluetooth, changed
        self.gestures = Gestures(do)
        self.paired = self.connected = self.pairing = False
        self.is_ready = False
        self.error = None
        self.seen = 0
        self.commands = queue.Queue()

    def to_json(self):
        if not self.is_ready:
            return None
        return {"paired": self.paired, "connected": self.connected, "pairing": self.pairing, "error": self.error}

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="dial").start()
        threading.Thread(target=self.read, daemon=True, name="dial keys").start()

    # Bluetooth

    def ask_pair(self):
        if not self.is_ready:
            raise DialError("The stick has no Bluetooth.")
        if self.pairing:
            return
        self.pairing, self.error = True, None
        self.changed()
        self.commands.put("pair")

    def run(self):
        while True:
            try:
                self.look()
            except Exception as e:          # keep looking, whatever BlueZ says
                print("dial:", e, flush=True)
            try:
                self.commands.get(timeout=self.every)
            except queue.Empty:
                continue
            self.pair()

    def look(self, now=None):
        now = time.monotonic() if now is None else now
        before = self.to_json()
        self.is_ready = self.bluetooth.ready()
        paired, connected = self.bluetooth.status() if self.is_ready else (False, False)
        if connected:
            self.seen = now
        self.paired = paired
        self.connected = connected or (self.connected and now - self.seen < self.grace)
        if self.connected:
            self.error = None
        if self.to_json() != before:
            self.changed()

    def pair(self):
        try:
            self.bluetooth.pair()
        except Exception as e:
            self.error = str(e) if isinstance(e, DialError) else "Pairing failed. Try again."
            print("dial:", e, flush=True)
        self.pairing = False
        self.look()
        self.changed()

    # Its keys

    def read(self):
        files, looked = {}, 0
        while True:
            now = time.monotonic()
            if now - looked > 1:
                looked = now
                self._open(files)
            self.gestures.tick(now)
            wait = self.gestures.wait(now)
            ready = select.select(list(files), [], [], 1 if wait is None else min(1, wait))[0]
            for fd in ready:
                try:
                    data = os.read(fd, EVENT.size * 64)
                except BlockingIOError:
                    continue
                except OSError:             # it left
                    os.close(fd)
                    del files[fd]
                    self.gestures.reset()
                    continue
                self.events(data, time.monotonic())

    def _open(self, files):
        for path in find_inputs():
            if path in files.values():
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:                 # udev is still giving it to us
                continue
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)       # so Cmd+Z and the volume do nothing else here
            except OSError as e:
                print("dial:", e, flush=True)
            files[fd] = path

    def events(self, data, now):
        for _, _, kind, code, value in EVENT.iter_unpack(data):
            if kind == EV_KEY and value != 2:       # 2 is a repeat
                self.gestures.key(code, value == 1, now)
            elif kind == EV_SYN and code == SYN_DROPPED:
                self.gestures.reset()
