"""16-bit TIFFs, downscaling and the negative → positive conversion for exports.

The conversion is the same as the Mac app's Converter (and web/converter.js, which the
iPad uses while editing): density, normalise per channel, paper curve. Exports are
rendered here at full resolution, in strips of rows so a 2 GB stick has room.
"""
import io
import struct

import numpy as np
from PIL import Image

MAX_V = 65535.0
N_MIN, N_MAX, CURVE_N = -1.0, 2.0, 32768
C_SCALE = (CURVE_N - 1) / (N_MAX - N_MIN)
# One C/M/Y/D step in the log exposure of the paper curve, about 1/10 stop like a Noritsu step.
# The same number is CMY_STEP in web/converter.js.
CMY_STEP = 0.015
DLUT = (-np.log10(np.maximum(np.arange(65536), 1) / MAX_V)).astype(np.float32)


# TIFF

def tiff16(img, linear=False):
    """Uncompressed 16-bit RGB TIFF (little-endian) as bytes."""
    h, w, _ = img.shape
    data = np.ascontiguousarray(img, dtype="<u2").tobytes()
    entries = [
        (256, 4, 1, w), (257, 4, 1, h), (258, 3, 3, None), (259, 3, 1, 1), (262, 3, 1, 2),
        (273, 4, 1, None), (277, 3, 1, 3), (278, 4, 1, h), (279, 4, 1, len(data)), (284, 3, 1, 1),
    ]
    n = len(entries)
    ifd_at = 8
    extra_at = ifd_at + 2 + n * 12 + 4
    bits_at = extra_at
    data_at = bits_at + 6
    out = bytearray(b"II*\x00" + struct.pack("<I", ifd_at))
    out += struct.pack("<H", n)
    for tag, typ, count, value in entries:
        if tag == 258:
            out += struct.pack("<HHII", tag, typ, count, bits_at)
        elif tag == 273:
            out += struct.pack("<HHII", tag, typ, count, data_at)
        elif typ == 3:
            out += struct.pack("<HHIHH", tag, typ, count, value, 0)
        else:
            out += struct.pack("<HHII", tag, typ, count, value)
    out += struct.pack("<I", 0)
    out += struct.pack("<HHH", 16, 16, 16)
    out += data
    return bytes(out)


def read_tiff16(path):
    """Reads back a TIFF written by `tiff16`."""
    with open(path, "rb") as f:
        b = f.read()
    (ifd,) = struct.unpack_from("<I", b, 4)
    (n,) = struct.unpack_from("<H", b, ifd)
    tags = {}
    for k in range(n):
        tag, typ, count, value = struct.unpack_from("<HHII", b, ifd + 2 + k * 12)
        if typ == 3 and count == 1:
            value &= 0xFFFF
        tags[tag] = value
    w, h, off = tags[256], tags[257], tags[273]
    return np.frombuffer(b, dtype="<u2", count=w * h * 3, offset=off).reshape(h, w, 3).copy()


# Sizes

def downscale(img, max_edge):
    """Box downscale so the long edge is at most `max_edge`."""
    h, w, _ = img.shape
    f = max(1, -(-max(w, h) // max_edge))
    if f == 1:
        return img
    hh, ww = h // f, w // f
    out = np.empty((hh, ww, 3), np.uint16)
    step = max(1, 256 // f)
    for y in range(0, hh, step):
        y1 = min(hh, y + step)
        block = img[y * f:y1 * f, :ww * f].reshape(y1 - y, f, ww, f, 3).astype(np.uint32)
        out[y:y1] = (block.sum(axis=(1, 3)) // (f * f)).astype(np.uint16)
    return out


def resize(img, max_edge):
    """Smooth downscale so the long edge is exactly `max_edge`; smaller images stay as they are."""
    h, w, _ = img.shape
    if max(w, h) <= max_edge:
        return img
    scale = max_edge / max(w, h)
    ww, hh = max(1, round(w * scale)), max(1, round(h * scale))
    out = np.empty((hh, ww, 3), np.uint16)
    for c in range(3):              # Pillow has no 16-bit RGB, so one channel at a time
        channel = Image.fromarray(img[..., c].astype(np.float32)).resize((ww, hh), Image.Resampling.HAMMING)
        out[..., c] = np.clip(np.asarray(channel) + 0.5, 0, 65535)
    return out


def rotate(img, degrees):
    """Clockwise by 0, 90, 180 or 270 degrees."""
    k = (degrees // 90) % 4
    return np.ascontiguousarray(np.rot90(img, -k)) if k else img


# Conversion

def paper_curve(contrast, black, white):
    """n (log exposure) → 0...1: linear light over ~2 log units, sRGB, then an S-curve."""
    R = 2.0
    floor = 10 ** -R
    bp, wp = black / 200, 1 + white / 200
    k = 0.01 + contrast * 0.08
    n = N_MIN + np.arange(CURVE_N, dtype=np.float64) / C_SCALE
    x = (n - bp) / (wp - bp)
    lin = np.clip((np.power(10, (x - 1) * R) - floor) / (1 - floor), 0, 1)
    y = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)

    def sig(t):
        return 1 / (1 + np.exp(-k * (t - 0.5)))

    s0, s1 = sig(0.0), sig(1.0)
    return np.clip((sig(y) - s0) / (s1 - s0), 0, 1).astype(np.float32)


def params(analysis, edit, film):
    """The render parameters for an edit; `analysis` is {lo: [3], hi: [3]} from the iPad."""
    positive = film == "slide"
    t = 0.0015
    e = edit.get("exposure", 0) * 0.003
    wb = edit.get("wb", [0, 0, 0])
    temp, tint = edit.get("temp", 0), edit.get("tint", 0)
    lo_a, hi_a = analysis["lo"], analysis["hi"]
    # Noritsu's way round: C+ is more cyan (less red), M+ less green, Y+ less blue, D+ denser.
    d = edit.get("density", 0)
    cmy = [-(edit.get(k, 0) + d) * CMY_STEP for k in ("cyan", "magenta", "yellow")]
    return {
        "lo": np.array(hi_a if positive else lo_a, np.float32),
        "scale": np.array([(-1 if positive else 1) / (hi_a[c] - lo_a[c]) for c in range(3)], np.float32),
        "off": np.array([e + wb[0] + temp * t + cmy[0], e + wb[1] - tint * t + cmy[1], e + wb[2] - temp * t + cmy[2]], np.float32),
        "curve": paper_curve(edit.get("contrast", 30), edit.get("black", 0), edit.get("white", 0)),
        "sat": edit.get("saturation", 100) / 100,
        "bw": film == "bw",
    }


def render(img, P, bits=8):
    """Linear negative (H×W×3 uint16) → sRGB positive, uint8 or uint16."""
    h, w, _ = img.shape
    out = np.empty((h, w, 3), np.uint8 if bits == 8 else np.uint16)
    top = CURVE_N - 1
    scale_out = 255 if bits == 8 else 65535
    do_sat = not P["bw"] and abs(P["sat"] - 1) > 1e-3
    for y in range(0, h, 256):
        block = img[y:y + 256]
        n = (DLUT[block] - P["lo"]) * P["scale"] + P["off"]
        if P["bw"]:
            m = 0.25 * n[..., 0] + 0.5 * n[..., 1] + 0.25 * n[..., 2]
            n = np.repeat(m[..., None], 3, axis=2)
        idx = np.clip(((n - N_MIN) * C_SCALE).astype(np.int32), 0, top)
        c = P["curve"][idx]
        if do_sat:
            lum = (0.2126 * c[..., 0] + 0.7152 * c[..., 1] + 0.0722 * c[..., 2])[..., None]
            c = np.clip(lum + (c - lum) * P["sat"], 0, 1)
        out[y:y + 256] = (c * scale_out + 0.5).astype(out.dtype)
    return out


def jpeg(rgb8, quality=92):
    buf = io.BytesIO()
    Image.fromarray(rgb8, "RGB").save(buf, "JPEG", quality=int(quality), subsampling=0, optimize=True)
    return buf.getvalue()


# Analysis: the same as web/converter.js, for pictures rendered on the stick (the library)

BINS, D_MAX = 2048, 5.0


def histogram(img, border=0.02):
    """Density histograms per channel, [3, BINS], skipping blown-through light and black holder."""
    h, w, _ = img.shape
    x0, y0 = int(w * border), int(h * border)
    px = img[y0:h - y0, x0:w - x0].reshape(-1, 3)
    hi = int(MAX_V * 0.985)
    keep = ~(((px >= hi).all(axis=1)) | ((px < 3).all(axis=1)))
    px = px[keep]
    k = BINS / D_MAX
    bins = np.minimum(BINS - 1, (DLUT[px] * k).astype(np.int32))
    return np.stack([np.bincount(bins[:, c], minlength=BINS) for c in range(3)]).astype(np.int64)


def _percentile(counts, total, p):
    acc = np.cumsum(counts)
    i = int(np.searchsorted(acc, total * p))
    return (i + 0.5) * D_MAX / BINS if i < len(counts) else D_MAX


def estimate_base(img):
    """The film base: the thinnest part of the scan, including its edge."""
    h = histogram(img, 0)
    total = int(h[0].sum())
    return [_percentile(h[c], total, 0.0005) for c in range(3)] if total else None


def analyze(hist, base, clip_lo=0.002, clip_hi=0.002):
    """{lo, hi} per channel from a (merged) histogram and the film base, like converter.js."""
    total = int(hist[0].sum()) if hist is not None else 0
    lo, hi = [0.2] * 3, [2.0] * 3
    if total:
        lo = [_percentile(hist[c], total, clip_lo) for c in range(3)]
        hi = [_percentile(hist[c], total, 1 - clip_hi) for c in range(3)]
        if base:
            fr = sorted(max(0.0, (lo[c] - base[c]) / max(0.05, hi[c] - base[c])) for c in range(3))
            lo = [base[c] + fr[1] * (hi[c] - base[c]) for c in range(3)]
    hi = [hi[c] if hi[c] - lo[c] >= 0.05 else lo[c] + 0.05 for c in range(3)]
    return {"lo": lo, "hi": hi}
