"""The Dimage Scan Dual IV through SANE's avision driver, called with ctypes.

SANE is not thread-safe: every call here must come from the one scanner thread
(see controller.py). Only `cancel` may be called from elsewhere.
"""
import ctypes
import os
import threading

import numpy as np

from .scanner import ScanResult, ScannerError, NoHolder, Cancelled

# SANE constants (sane/sane.h)
GOOD, UNSUPPORTED, CANCELLED, DEVICE_BUSY, INVAL, EOF, JAMMED, NO_DOCS = range(8)
TYPE_BOOL, TYPE_INT, TYPE_FIXED, TYPE_STRING, TYPE_BUTTON, TYPE_GROUP = range(6)
ACTION_GET, ACTION_SET = 0, 1
CONSTRAINT_NONE, CONSTRAINT_RANGE, CONSTRAINT_WORD_LIST, CONSTRAINT_STRING_LIST = range(4)
CAP_INACTIVE = 1 << 5
FRAME_GRAY = 0


class Device(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("vendor", ctypes.c_char_p),
                ("model", ctypes.c_char_p), ("type", ctypes.c_char_p)]


class Range(ctypes.Structure):
    _fields_ = [("min", ctypes.c_int), ("max", ctypes.c_int), ("quant", ctypes.c_int)]


class Constraint(ctypes.Union):
    _fields_ = [("string_list", ctypes.POINTER(ctypes.c_char_p)),
                ("word_list", ctypes.POINTER(ctypes.c_int)),
                ("range", ctypes.POINTER(Range))]


class OptionDescriptor(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("title", ctypes.c_char_p), ("desc", ctypes.c_char_p),
                ("type", ctypes.c_int), ("unit", ctypes.c_int), ("size", ctypes.c_int),
                ("cap", ctypes.c_int), ("constraint_type", ctypes.c_int), ("constraint", Constraint)]


class Parameters(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("last_frame", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int), ("pixels_per_line", ctypes.c_int),
                ("lines", ctypes.c_int), ("depth", ctypes.c_int)]


class Sane:
    """The library, loaded once from our own build (prefix/lib/libsane.so.1)."""

    def __init__(self, prefix):
        # The config inside the prefix lists only avision.
        os.environ["SANE_CONFIG_DIR"] = os.path.join(prefix, "etc", "sane.d")
        lib = ctypes.CDLL(os.path.join(prefix, "lib", "libsane.so.1"))
        lib.sane_init.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_void_p]
        lib.sane_get_devices.argtypes = [ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(Device))), ctypes.c_int]
        lib.sane_open.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.sane_close.argtypes = [ctypes.c_void_p]
        lib.sane_get_option_descriptor.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.sane_get_option_descriptor.restype = ctypes.POINTER(OptionDescriptor)
        lib.sane_control_option.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                            ctypes.POINTER(ctypes.c_int)]
        lib.sane_start.argtypes = [ctypes.c_void_p]
        lib.sane_get_parameters.argtypes = [ctypes.c_void_p, ctypes.POINTER(Parameters)]
        lib.sane_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.sane_cancel.argtypes = [ctypes.c_void_p]
        lib.sane_strstatus.argtypes = [ctypes.c_int]
        lib.sane_strstatus.restype = ctypes.c_char_p
        self.lib = lib
        self.initialized = False

    def strstatus(self, st):
        return self.lib.sane_strstatus(st).decode()

    def find(self, models=("Dual IV",)):
        """Looks for the scanner on USB; (device name, "vendor model") or None.
        When none is found SANE shuts down again, so the next call rescans USB."""
        if not self.initialized:
            version = ctypes.c_int()
            if self.lib.sane_init(ctypes.byref(version), None) != GOOD:
                return None
            self.initialized = True
        devs = ctypes.POINTER(ctypes.POINTER(Device))()
        if self.lib.sane_get_devices(ctypes.byref(devs), 0) == GOOD:
            i = 0
            while devs[i]:
                d = devs[i].contents
                model = (d.model or b"").decode(errors="replace")
                if any(m.lower() in model.lower() for m in models):
                    return d.name.decode(), f"{(d.vendor or b'').decode(errors='replace')} {model}"
                i += 1
        self.lib.sane_exit()
        self.initialized = False
        return None


class SaneScanner:
    preview_dpi = 800
    resolutions = [800, 1600, 3200]
    simulated = False

    def __init__(self, sane, device_name, display_name):
        self.sane = sane
        self.lib = sane.lib
        self.device_name = device_name
        self.display_name = display_name
        self.handle = ctypes.c_void_p()
        self._cancel = threading.Event()

    # The scanner

    def open(self):
        """Opens the device: the driver waits for the lamp and calibrates."""
        st = self.lib.sane_open(self.device_name.encode(), ctypes.byref(self.handle))
        if st != GOOD:
            raise ScannerError(f"Could not open the scanner: {self.sane.strstatus(st)}")

    def holder_present(self):
        # Reading the frame option senses the holder again; it is inactive without one.
        found = self._option("frame")
        if not found:
            return False
        i, _ = found
        v = ctypes.c_int()
        self.lib.sane_control_option(self.handle, i, ACTION_GET, ctypes.byref(v), None)
        d = self.lib.sane_get_option_descriptor(self.handle, i)
        return bool(d) and not (d.contents.cap & CAP_INACTIVE)

    def eject(self):
        found = self._option("eject")
        if not found:
            return
        st = self.lib.sane_control_option(self.handle, found[0], ACTION_SET, None, None)
        if st != GOOD:
            raise ScannerError(f"Could not eject the holder: {self.sane.strstatus(st)}")

    def cancel(self):
        """Stops a running scan; safe from any thread."""
        self._cancel.set()
        if self.handle:
            self.lib.sane_cancel(self.handle)

    def close(self):
        if self.handle:
            self.lib.sane_close(self.handle)
            self.handle = ctypes.c_void_p()
        # Start SANE afresh next time, so a scanner that was unplugged is found again.
        if self.sane.initialized:
            self.lib.sane_exit()
            self.sane.initialized = False

    def scan(self, position, settings, preview, progress):
        """Scans one frame (1...6) of the holder; returns linear 16-bit RGB (H×W×3)."""
        self._cancel.clear()
        self._set_string("mode", ["16bit Color", "12bit Color", "Color"])
        self._set_bool("preview", False)
        self._set_number("resolution", self.preview_dpi if preview else settings["dpi"])
        self._set_number("frame", position)
        self._set_bool("multi-sample", False if preview else settings["multiSample"])
        self._set_bool("autofocus", False if preview else settings["autofocus"])
        if preview or settings["autoExposure"]:
            self._set_bool("ae", True)
        else:
            self._set_bool("ae", False)
            for c, v in zip("rgb", settings["exposure"]):
                self._set_number(f"scan-exposure-time-{c}", v)

        st = self.lib.sane_start(self.handle)
        if st == NO_DOCS:
            raise NoHolder()
        if st == CANCELLED:
            raise Cancelled()
        if st != GOOD:
            raise ScannerError(f"The scan did not start: {self.sane.strstatus(st)}")
        try:
            p = Parameters()
            st = self.lib.sane_get_parameters(self.handle, ctypes.byref(p))
            if st != GOOD:
                raise ScannerError(f"No scan parameters: {self.sane.strstatus(st)}")
            bpl, width, lines = p.bytes_per_line, p.pixels_per_line, p.lines
            total = max(1, bpl * max(lines, 1))
            out = bytearray()
            buf = (ctypes.c_ubyte * (256 * 1024))()
            n = ctypes.c_int()
            last = 0.0
            while True:
                if self._cancel.is_set():
                    raise Cancelled()
                st = self.lib.sane_read(self.handle, buf, len(buf), ctypes.byref(n))
                if st == EOF:
                    break
                if st == CANCELLED:
                    raise Cancelled()
                if st != GOOD:
                    raise ScannerError(f"Reading the scan failed: {self.sane.strstatus(st)}")
                out += bytes(buf[:n.value])
                f = min(1.0, len(out) / total)
                if lines > 0 and f - last > 0.01:
                    last = f
                    progress(f)
            progress(1.0)
        finally:
            self.lib.sane_cancel(self.handle)

        rows = len(out) // bpl
        raw = np.frombuffer(bytes(out[:rows * bpl]), dtype=np.uint8).reshape(rows, bpl)
        gray = p.format == FRAME_GRAY
        ch = 1 if gray else 3
        if p.depth == 16:
            img = raw.view(np.uint16)[:, :width * ch]   # SANE: host byte order
        else:
            img = raw[:, :width * ch].astype(np.uint16) * 257
        img = img.reshape(rows, width, ch)
        if gray:
            img = np.repeat(img, 3, axis=2)
        exposure = [self._get_int(f"scan-exposure-time-{c}") or 100 for c in "rgb"]
        return ScanResult(np.ascontiguousarray(img), exposure, self._get_int("focus"))

    # Options

    def _option(self, name):
        count = ctypes.c_int()
        if self.lib.sane_control_option(self.handle, 0, ACTION_GET, ctypes.byref(count), None) != GOOD:
            return None
        for i in range(1, max(1, count.value)):
            d = self.lib.sane_get_option_descriptor(self.handle, i)
            if d and d.contents.name and d.contents.name.decode() == name:
                return i, d.contents
        return None

    def _active(self, name):
        found = self._option(name)
        return found if found and not (found[1].cap & CAP_INACTIVE) else None

    def _set_number(self, name, value):
        found = self._active(name)
        if not found:
            return
        i, d = found
        w = ctypes.c_int(int(value * 65536) if d.type == TYPE_FIXED else int(value))
        self.lib.sane_control_option(self.handle, i, ACTION_SET, ctypes.byref(w), None)

    def _set_bool(self, name, value):
        found = self._active(name)
        if found:
            w = ctypes.c_int(1 if value else 0)
            self.lib.sane_control_option(self.handle, found[0], ACTION_SET, ctypes.byref(w), None)

    def _get_int(self, name):
        found = self._active(name)
        if not found:
            return None
        i, d = found
        w = ctypes.c_int()
        if self.lib.sane_control_option(self.handle, i, ACTION_GET, ctypes.byref(w), None) != GOOD:
            return None
        return w.value // 65536 if d.type == TYPE_FIXED else w.value

    def _set_string(self, name, preferring):
        """Sets the first value from `preferring` that the option offers."""
        found = self._active(name)
        if not found:
            return
        i, d = found
        offered = []
        if d.constraint_type == CONSTRAINT_STRING_LIST and d.constraint.string_list:
            k = 0
            while d.constraint.string_list[k]:
                offered.append(d.constraint.string_list[k].decode())
                k += 1
        pick = next((s for s in preferring if not offered or s in offered), None)
        if pick is None:
            return
        buf = ctypes.create_string_buffer(pick.encode(), max(d.size, len(pick) + 1))
        self.lib.sane_control_option(self.handle, i, ACTION_SET, buf, None)
