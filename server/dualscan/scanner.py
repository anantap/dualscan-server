"""What the controller needs from a scanner, and a simulated Dual IV for trying it without one."""
import threading
import time
from dataclasses import dataclass

import numpy as np


class ScannerError(Exception):
    pass


class NoHolder(ScannerError):
    def __init__(self):
        super().__init__("There is no film holder in the scanner.")


class Cancelled(ScannerError):
    def __init__(self):
        super().__init__("Cancelled.")


@dataclass
class ScanResult:
    image: np.ndarray          # H×W×3 uint16, linear
    exposure: list | None
    focus: int | None


class SimulatedScanner:
    """A stand-in Dual IV with believable orange negatives. Frame 6 is blank (unexposed film).
    The holder goes in a few seconds after opening and after every eject."""
    display_name = "Simulated Dual IV"
    preview_dpi = 800
    resolutions = [800, 1600, 3200]
    simulated = True

    def __init__(self, speed=1.0):
        self.speed = speed
        self._cancel = threading.Event()
        self._holder_at = None

    def open(self):
        time.sleep(2 * self.speed)
        self._holder_at = time.time() + 4 * self.speed

    def holder_present(self):
        return self._holder_at is not None and time.time() >= self._holder_at

    def eject(self):
        time.sleep(1 * self.speed)
        self._holder_at = time.time() + 3 * self.speed

    def cancel(self):
        self._cancel.set()

    def close(self):
        pass

    def scan(self, position, settings, preview, progress):
        self._cancel.clear()
        dpi = self.preview_dpi if preview else settings["dpi"]
        seconds = 1.2 if preview else 2.0 + dpi / 3200 * 5
        if not preview and settings["multiSample"]:
            seconds *= 3
        if not preview and settings["autofocus"]:
            seconds += 1.5
        steps = 40
        for i in range(1, steps + 1):
            time.sleep(seconds * self.speed / steps)
            if self._cancel.is_set():
                raise Cancelled()
            progress(i / steps)
        return ScanResult(render(position, dpi), [412, 980, 1240], None if preview else 34)


def render(frame, dpi):
    """36 × 24 mm of fake colour negative at `dpi`."""
    w, h = int(36 / 25.4 * dpi), int(24 / 25.4 * dpi)
    v, u = np.mgrid[0:h, 0:w].astype(np.float32)
    u /= w
    v /= h
    L = _scene(frame, u, v)
    rng = np.random.default_rng(frame)
    L = np.maximum(0.0005, L * (1 + (rng.random((h, w, 1), dtype=np.float32) - 0.5) * 0.04))
    base = np.array([0.22, 0.52, 0.82], np.float32)      # orange mask: blue is densest
    d = base + 0.62 * np.maximum(0, np.log10(L) + 2.2)
    px = np.power(10, -d) * (10 ** 0.22) * 0.92
    return np.clip(px * 65535, 0, 65535).astype(np.uint16)


def _scene(frame, u, v):
    """Linear scene light, 0...1, for six simple pictures."""
    def col(c):
        return np.broadcast_to(np.array(c, np.float32), u.shape + (3,)).copy()

    def mix(a, b, t):
        a, b = np.asarray(a, np.float32), np.asarray(b, np.float32)
        return a + (b - a) * np.asarray(t, np.float32)[..., None]

    def hill(y0, amp, f, ph):
        return y0 + amp * np.sin(u * f + ph)

    sky = mix([0.30, 0.45, 0.75], [0.75, 0.80, 0.85], v)
    if frame == 1:
        out = sky.copy()
        out[v > hill(0.62, 0.05, 6, 0.3)] = [0.08, 0.16, 0.06]
    elif frame == 2:
        out = mix([0.25, 0.20, 0.15], [0.10, 0.08, 0.06], v)
        out[np.hypot(u - 0.5, (v - 0.45) * 1.5) < 0.22] = [0.55, 0.38, 0.30]
    elif frame == 3:
        out = mix([0.55, 0.50, 0.55], [0.95, 0.70, 0.45], v)
        land = v > hill(0.50, 0.06, 4, 1.0)
        out[land] = [0.12, 0.22, 0.09]
        out[land & (v > hill(0.72, 0.04, 7, 0.2))] = [0.05, 0.10, 0.04]
        out[np.hypot(u - 0.73, v - 0.28) < 0.08] = [1.0, 0.92, 0.70]
    elif frame == 4:
        out = mix(sky, [0.4, 0.4, 0.42], np.maximum(0, v - 0.8) * 5)
        out[((u > 0.2) & (u < 0.42) & (v > 0.22)) | ((u > 0.55) & (u < 0.78) & (v > 0.35))] = [0.35, 0.25, 0.18]
    elif frame == 5:
        peak = 0.75 - 0.45 * np.maximum(0, 1 - np.abs(u - 0.4) * 3) - 0.3 * np.maximum(0, 1 - np.abs(u - 0.75) * 4)
        out = sky.copy()
        m = v > peak
        out[m] = [0.30, 0.32, 0.35]
        out[m & (v > 0.85)] = [0.15, 0.18, 0.12]
    else:
        out = col([0.0005, 0.0005, 0.0005])   # unexposed: only the film base
    return out
