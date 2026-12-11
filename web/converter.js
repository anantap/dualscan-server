// Negative → positive, the same as the Mac app's Converter and server/dualscan/imaging.py.
//  1. Scanner value (linear transmission) → optical density D = -log10(T).
//  2. Per channel, normalise D between the thinnest point (film base, shadows) and the
//     densest point (highlights). This removes the orange mask.
//  3. An S-shaped "paper curve" to sRGB.
// The iPad edits on a copy of about 2000 pixels; exports are rendered on the stick.

const MAX_V = 65535, BINS = 2048, D_MAX = 5;
const N_MIN = -1, N_MAX = 2, CURVE_N = 32768;
const C_SCALE = (CURVE_N - 1) / (N_MAX - N_MIN);
// One C/M/Y/D step, in the log exposure the paper curve takes: 2 log units span its
// 0...1, so a stop (0.301) is 0.15 and a tenth of a stop about 0.015, like a Noritsu step.
// The same number is CMY_STEP in server/dualscan/imaging.py.
export const CMY_STEP = 0.015;

const DLUT = new Float32Array(65536);
for (let i = 0; i < 65536; i++) DLUT[i] = -Math.log10(Math.max(i, 1) / MAX_V);

// An image: { w, h, data: Uint16Array of RGB }.

export function histogram(img, border = 0.02) {
  const counts = [new Uint32Array(BINS), new Uint32Array(BINS), new Uint32Array(BINS)];
  let total = 0;
  const k = BINS / D_MAX, hi = Math.floor(MAX_V * 0.985);
  const x0 = Math.floor(img.w * border), x1 = img.w - x0;
  const y0 = Math.floor(img.h * border), y1 = img.h - y0;
  const d = img.data;
  for (let y = y0; y < y1; y++) {
    let i = (y * img.w + x0) * 3;
    for (let x = x0; x < x1; x++, i += 3) {
      const r = d[i], g = d[i + 1], b = d[i + 2];
      // Skip blown-through light (sprockets, leaks) and pure black (holder).
      if ((r >= hi && g >= hi && b >= hi) || (r < 3 && g < 3 && b < 3)) continue;
      counts[0][Math.min(BINS - 1, (DLUT[r] * k) | 0)]++;
      counts[1][Math.min(BINS - 1, (DLUT[g] * k) | 0)]++;
      counts[2][Math.min(BINS - 1, (DLUT[b] * k) | 0)]++;
      total++;
    }
  }
  return { counts, total };
}

export function mergeHistograms(list) {
  const counts = [new Uint32Array(BINS), new Uint32Array(BINS), new Uint32Array(BINS)];
  let total = 0;
  for (const h of list) {
    for (let c = 0; c < 3; c++) for (let i = 0; i < BINS; i++) counts[c][i] += h.counts[c][i];
    total += h.total;
  }
  return { counts, total };
}

function percentile(h, total, p) {
  const target = total * p;
  let acc = 0;
  for (let i = 0; i < h.length; i++) {
    acc += h[i];
    if (acc >= target) return (i + 0.5) * D_MAX / BINS;
  }
  return D_MAX;
}

/** The film base: the thinnest part of the scan, including its edge. */
export function estimateBase(img) {
  const h = histogram(img, 0);
  if (!h.total) return null;
  return [0, 1, 2].map(c => percentile(h.counts[c], h.total, 0.0005));
}

/** Mean density around a point, in source pixels. */
export function sampleDensity(img, x, y, r = 6) {
  const s = [0, 0, 0];
  let n = 0;
  for (let yy = Math.max(0, y - r); yy <= Math.min(img.h - 1, y + r); yy++)
    for (let xx = Math.max(0, x - r); xx <= Math.min(img.w - 1, x + r); xx++) {
      const i = (yy * img.w + xx) * 3;
      for (let c = 0; c < 3; c++) s[c] += img.data[i + c];
      n++;
    }
  return s.map(v => -Math.log10(Math.max(v / n, 1) / MAX_V));
}

export function analyze(h, base, clipLo = 0.002, clipHi = 0.002) {
  const lo = [0, 0, 0], hi = [0, 0, 0];
  for (let c = 0; c < 3; c++) {
    if (!h || !h.total) { lo[c] = 0.2; hi[c] = 2.0; continue; }
    lo[c] = percentile(h.counts[c], h.total, clipLo);
    hi[c] = percentile(h.counts[c], h.total, 1 - clipHi);
  }
  if (base && h && h.total) {
    // The film base sets the colour balance in the shadows; the black point sits at
    // the same fraction between base and highlight for every channel.
    const fr = [0, 1, 2].map(c => Math.max(0, (lo[c] - base[c]) / Math.max(0.05, hi[c] - base[c]))).sort((a, b) => a - b);
    for (let c = 0; c < 3; c++) lo[c] = base[c] + fr[1] * (hi[c] - base[c]);
  }
  for (let c = 0; c < 3; c++) if (hi[c] - lo[c] < 0.05) hi[c] = lo[c] + 0.05;
  return { lo, hi };
}

/** Normalised values (no white balance) at a density, for the grey picker. */
export function normalized(an, D, positive) {
  return [0, 1, 2].map(c => {
    const span = an.hi[c] - an.lo[c];
    return positive ? (an.hi[c] - D[c]) / span : (D[c] - an.lo[c]) / span;
  });
}

let curveCache = null;

/** n (log exposure) → 0...255; only contrast, black and white change it, so the last is kept. */
function paperCurve8(contrast, black, white) {
  const key = `${contrast}|${black}|${white}`;
  if (curveCache && curveCache.key === key) return curveCache;
  const R = 2, floor = Math.pow(10, -R);
  const bp = black / 200, wp = 1 + white / 200;
  const k = 0.01 + contrast * 0.08;
  const sig = x => 1 / (1 + Math.exp(-k * (x - 0.5)));
  const s0 = sig(0), s1 = sig(1);
  const curve = new Float32Array(CURVE_N), curve8 = new Uint8ClampedArray(CURVE_N);
  for (let i = 0; i < CURVE_N; i++) {
    const n = N_MIN + i / C_SCALE;
    const x = (n - bp) / (wp - bp);
    let lin = (Math.pow(10, (x - 1) * R) - floor) / (1 - floor);
    lin = Math.min(1, Math.max(0, lin));
    let y = lin <= 0.0031308 ? lin * 12.92 : 1.055 * Math.pow(lin, 1 / 2.4) - 0.055;
    y = Math.min(1, Math.max(0, (sig(y) - s0) / (s1 - s0)));
    curve[i] = y;
    curve8[i] = y * 255;          // Uint8ClampedArray rounds by itself
  }
  curveCache = { key, curve, curve8 };
  return curveCache;
}

export function params(an, e, film) {
  const positive = film === 'slide', t = 0.0015, wb = e.wb || [0, 0, 0];
  const ex = e.exposure * 0.003;
  // Noritsu's way round: C+ is more cyan (less red), M+ less green, Y+ less blue, D+ denser.
  const d = e.density || 0, cmy = [e.cyan || 0, e.magenta || 0, e.yellow || 0].map(v => -(v + d) * CMY_STEP);
  return {
    lo: positive ? an.hi : an.lo,
    scale: [0, 1, 2].map(c => (positive ? -1 : 1) / (an.hi[c] - an.lo[c])),
    off: [ex + wb[0] + e.temp * t + cmy[0], ex + wb[1] - e.tint * t + cmy[1], ex + wb[2] - e.temp * t + cmy[2]],
    curve: paperCurve8(e.contrast, e.black, e.white),
    sat: e.saturation / 100,
    bw: film === 'bw',
  };
}

/** Renders into RGBA pixels (an ImageData's data). */
export function render(img, P, out) {
  const d = img.data, n = img.w * img.h, top = CURVE_N - 1;
  const C = P.curve.curve, C8 = P.curve.curve8;
  const [lo0, lo1, lo2] = P.lo, [s0, s1, s2] = P.scale, [o0, o1, o2] = P.off;
  const doSat = !P.bw && Math.abs(P.sat - 1) > 1e-3, sat = P.sat;
  for (let p = 0, i = 0, o = 0; p < n; p++, i += 3, o += 4) {
    let nr = (DLUT[d[i]] - lo0) * s0 + o0;
    let ng = (DLUT[d[i + 1]] - lo1) * s1 + o1;
    let nb = (DLUT[d[i + 2]] - lo2) * s2 + o2;
    if (P.bw) { const m = 0.25 * nr + 0.5 * ng + 0.25 * nb; nr = ng = nb = m; }
    let ir = ((nr - N_MIN) * C_SCALE) | 0, ig = ((ng - N_MIN) * C_SCALE) | 0, ib = ((nb - N_MIN) * C_SCALE) | 0;
    ir = ir < 0 ? 0 : ir > top ? top : ir;
    ig = ig < 0 ? 0 : ig > top ? top : ig;
    ib = ib < 0 ? 0 : ib > top ? top : ib;
    if (doSat) {
      const r = C[ir], g = C[ig], b = C[ib];
      const l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
      out[o] = (l + (r - l) * sat) * 255;
      out[o + 1] = (l + (g - l) * sat) * 255;
      out[o + 2] = (l + (b - l) * sat) * 255;
    } else {
      out[o] = C8[ir]; out[o + 1] = C8[ig]; out[o + 2] = C8[ib];
    }
    out[o + 3] = 255;
  }
}

const GAMMA = new Uint8ClampedArray(65536);
for (let i = 0; i < 65536; i++) GAMMA[i] = Math.pow(i / 65535, 1 / 2.2) * 255;

/** The raw negative for display: linear values with a 2.2 gamma. */
export function renderNegative(img, out) {
  const d = img.data, n = img.w * img.h;
  for (let p = 0, i = 0, o = 0; p < n; p++, i += 3, o += 4) {
    out[o] = GAMMA[d[i]]; out[o + 1] = GAMMA[d[i + 1]]; out[o + 2] = GAMMA[d[i + 2]]; out[o + 3] = 255;
  }
}

/** Box downscale so the long edge is at most `maxEdge`. */
export function downscale(img, maxEdge) {
  const f = Math.max(1, Math.ceil(Math.max(img.w, img.h) / maxEdge));
  if (f === 1) return img;
  const w = Math.floor(img.w / f), h = Math.floor(img.h / f), out = new Uint16Array(w * h * 3), inv = 1 / (f * f);
  for (let y = 0; y < h; y++)
    for (let x = 0; x < w; x++) {
      let r = 0, g = 0, b = 0;
      for (let yy = 0; yy < f; yy++) {
        let i = ((y * f + yy) * img.w + x * f) * 3;
        for (let xx = 0; xx < f; xx++, i += 3) { r += img.data[i]; g += img.data[i + 1]; b += img.data[i + 2]; }
      }
      const k = (y * w + x) * 3;
      out[k] = r * inv; out[k + 1] = g * inv; out[k + 2] = b * inv;
    }
  return { w, h, data: out };
}

/** Clockwise by 0, 90, 180 or 270 degrees. */
export function rotate(img, degrees) {
  const rot = ((degrees % 360) + 360) % 360;
  if (!rot) return img;
  const W = rot === 180 ? img.w : img.h, H = rot === 180 ? img.h : img.w;
  const out = new Uint16Array(img.data.length), w = img.w, h = img.h, s = img.data;
  for (let y = 0; y < H; y++)
    for (let x = 0; x < W; x++) {
      let sx, sy;
      if (rot === 90) { sx = y; sy = h - 1 - x; }
      else if (rot === 180) { sx = w - 1 - x; sy = h - 1 - y; }
      else { sx = w - 1 - y; sy = x; }
      const si = (sy * w + sx) * 3, di = (y * W + x) * 3;
      out[di] = s[si]; out[di + 1] = s[si + 1]; out[di + 2] = s[si + 2];
    }
  return { w: W, h: H, data: out };
}
