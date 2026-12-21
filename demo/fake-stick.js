// The stick, faked in the browser, for the online demo. It answers the page's requests the way
// server/dualscan/web.py and controller.py do, with the simulated Dual IV of scanner.py, so
// app.js runs unchanged. Loaded before app.js by demo/build.sh; nothing leaves the browser.
import * as conv from './converter.js';

const SPEED = 0.45;                  // the simulated scanner, a bit faster than the real one
const EDIT_EDGE = 2000;
const PREVIEW_DPI = 800;
const RESOLUTIONS = [800, 1600, 3200];
const DEFAULT_EDIT = { exposure: 0, contrast: 30, black: 0, white: 0, temp: 0, tint: 0, saturation: 100, wb: [0, 0, 0],
  cyan: 0, magenta: 0, yellow: 0, density: 0 };
const EDIT_KEYS = new Set(Object.keys(DEFAULT_EDIT));

const sleep = s => new Promise(r => setTimeout(r, s * 1000 * SPEED));
let versions = Date.now() % 1e9;

// ---------------------------------------------------------------- the simulated Dual IV

function rng(seed) {                 // mulberry32
  return () => {
    seed |= 0; seed = seed + 0x6D2B79F5 | 0;
    let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}

const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

/** Linear scene light, 0...1, for six simple pictures (scanner.py's _scene). */
function scene(frame, u, v) {
  const sky = mix([0.30, 0.45, 0.75], [0.75, 0.80, 0.85], v);
  const hill = (y0, amp, f, ph) => y0 + amp * Math.sin(u * f + ph);
  if (frame === 1) return v > hill(0.62, 0.05, 6, 0.3) ? [0.08, 0.16, 0.06] : sky;
  if (frame === 2) return Math.hypot(u - 0.5, (v - 0.45) * 1.5) < 0.22 ? [0.55, 0.38, 0.30] : mix([0.25, 0.20, 0.15], [0.10, 0.08, 0.06], v);
  if (frame === 3) {
    if (Math.hypot(u - 0.73, v - 0.28) < 0.08) return [1.0, 0.92, 0.70];
    const land = v > hill(0.50, 0.06, 4, 1.0);
    if (land && v > hill(0.72, 0.04, 7, 0.2)) return [0.05, 0.10, 0.04];
    return land ? [0.12, 0.22, 0.09] : mix([0.55, 0.50, 0.55], [0.95, 0.70, 0.45], v);
  }
  if (frame === 4) {
    if ((u > 0.2 && u < 0.42 && v > 0.22) || (u > 0.55 && u < 0.78 && v > 0.35)) return [0.35, 0.25, 0.18];
    return mix(sky, [0.4, 0.4, 0.42], Math.max(0, v - 0.8) * 5);
  }
  if (frame === 5) {
    const peak = 0.75 - 0.45 * Math.max(0, 1 - Math.abs(u - 0.4) * 3) - 0.3 * Math.max(0, 1 - Math.abs(u - 0.75) * 4);
    if (v > peak) return v > 0.85 ? [0.15, 0.18, 0.12] : [0.30, 0.32, 0.35];
    return sky;
  }
  return [0.0005, 0.0005, 0.0005];          // unexposed: only the film base
}

/** 36 × 24 mm of fake colour negative, `w` pixels wide. */
function renderNegative(frame, w) {
  const h = Math.round(w * 24 / 36), data = new Uint16Array(w * h * 3), rand = rng(frame);
  const base = [0.22, 0.52, 0.82], gain = Math.pow(10, 0.22) * 0.92 * 65535;
  for (let y = 0, i = 0; y < h; y++) {
    const v = y / h;
    for (let x = 0; x < w; x++, i += 3) {
      const L = scene(frame, x / w, v), noise = 1 + (rand() - 0.5) * 0.04;
      for (let c = 0; c < 3; c++) {
        const l = Math.max(0.0005, L[c] * noise);
        const d = base[c] + 0.62 * Math.max(0, Math.log10(l) + 2.2);
        data[i + c] = Math.min(65535, Math.max(0, Math.pow(10, -d) * gain));
      }
    }
  }
  return { w, h, data };
}

const size = dpi => [Math.floor(36 / 25.4 * dpi), Math.floor(24 / 25.4 * dpi)];

class Cancelled extends Error {}

const scanner = {
  display_name: 'Simulated Dual IV (demo)',
  holderAt: null,
  cancelled: false,
  async open() { await sleep(2); this.holderAt = Date.now() + 4000 * SPEED; },
  holderPresent() { return this.holderAt != null && Date.now() >= this.holderAt; },
  async eject() { await sleep(1); this.holderAt = Date.now() + 3000 * SPEED; },
  cancel() { this.cancelled = true; },
  async scan(position, settings, preview, progress) {
    this.cancelled = false;
    const dpi = preview ? PREVIEW_DPI : settings.dpi;
    let seconds = preview ? 1.2 : 2.0 + dpi / 3200 * 5;
    if (!preview && settings.multiSample) seconds *= 3;
    if (!preview && settings.autofocus) seconds += 1.5;
    for (let i = 1; i <= 40; i++) {
      await sleep(seconds / 40);
      if (this.cancelled) throw new Cancelled();
      progress(i / 40);
    }
    // The stick keeps the full scan and hands the iPad a copy of about 2000 pixels; the demo only
    // makes that copy.
    const [w] = size(dpi);
    return { image: renderNegative(position, Math.min(w, preview ? w : EDIT_EDGE)), full: size(dpi),
      exposure: [412, 980, 1240], focus: preview ? null : 34 };
  },
};

// ---------------------------------------------------------------- the roll (controller.py)

class Frame {
  constructor(number, position) { this.number = number; this.position = position; this.reset(); }
  reset() {
    Object.assign(this, { phase: 'empty', skipped: false, progress: 0, rotation: 0, edit: { ...DEFAULT_EDIT, wb: [0, 0, 0] },
      source: null, sourceVersion: 0, fullSize: null, exposure: null, focus: null, error: null });
  }
  get name() { return String(this.number).padStart(2, '0'); }
  get scanned() { return this.phase === 'scanned' || this.phase === 'exported'; }
  toJSON() {
    return { number: this.number, name: this.name, position: this.position, phase: this.phase, skipped: this.skipped,
      progress: Math.round(this.progress * 1000) / 1000, rotation: this.rotation, edit: this.edit,
      sourceVersion: this.scanned || this.source ? this.sourceVersion : 0,
      sourceKind: this.scanned ? 'scan' : this.source ? 'preview' : null,
      fullSize: this.fullSize, exposure: this.exposure, focus: this.focus, error: this.error };
  }
}

const strip = n => [1, 2, 3, 4, 5, 6].map(p => new Frame((n - 1) * 6 + p, p));

const C = {
  version: 0, connection: 'searching', connectionMessage: null, holderIn: false,
  previewRunning: false, queueRunning: false, pauseRequested: false, active: null, message: null,
  rollName: 'Roll 01', film: 'color', filmBase: null, baseSource: 'measured',
  settings: { dpi: 3200, autoExposure: true, autofocus: true, multiSample: false, exposure: [100, 100, 100] },
  stripNumber: 1, frames: strip(1), earlier: [], exports: new Map(), extraWarmup: 2,
};

function state() {
  return {
    version: C.version,
    scanner: { connection: C.connection, message: C.connectionMessage, name: C.connection === 'searching' ? null : scanner.display_name,
      simulated: true, warmupLeft: 0, extraWarmup: C.extraWarmup, holderIn: C.holderIn, resolutions: RESOLUTIONS },
    previewRunning: C.previewRunning, queueRunning: C.queueRunning, pauseRequested: C.pauseRequested,
    active: C.active ? C.active.number : null, message: C.message, downloads: {}, diskFree: 24e9, canShutDown: false,
    network: null, dial: null, update: null,
    roll: { name: C.rollName, film: C.film, filmBase: C.filmBase, baseSource: C.baseSource, settings: C.settings, strip: C.stripNumber },
    frames: C.frames, earlier: C.earlier,
  };
}

// Every change goes out to the open pages, a few at most per frame of animation.
const pages = new Set();
let sendQueued = false;
function touch() {
  C.version++;
  if (sendQueued) return;
  sendQueued = true;
  setTimeout(() => {
    sendQueued = false;
    const data = JSON.stringify(state());
    for (const p of pages) p._emit('message', data);
  }, 30);
}

const frameOf = n => [...C.frames, ...C.earlier].find(f => f.number === n) || null;

// Commands for the scanner loop, like controller.py's queue.Queue.
const commands = {
  items: [], waiters: [],
  put(x) { const w = this.waiters.shift(); w ? w(x) : this.items.push(x); },
  get(timeout) {
    if (this.items.length) return Promise.resolve(this.items.shift());
    return new Promise(res => {
      let t = null;
      const w = x => { clearTimeout(t); res(x); };
      this.waiters.push(w);
      if (timeout != null) t = setTimeout(() => { this.waiters.splice(this.waiters.indexOf(w), 1); res(null); }, timeout * 1000);
    });
  },
};

const api = {
  queue({ frames = [], on = true }) {
    for (const f of C.frames) {
      if (!frames.includes(f.number)) continue;
      if (on && f.phase === 'previewed' && !f.skipped) f.phase = 'queued';
      else if (!on && f.phase === 'queued') f.phase = 'previewed';
    }
    touch();
  },
  skip({ frames = [], skipped = true }) {
    for (const f of C.frames) if (frames.includes(f.number) && !f.scanned) {
      f.skipped = skipped;
      if (skipped && f.phase === 'queued') f.phase = 'previewed';
    }
    touch();
  },
  'queue/start'() { if (C.frames.some(f => f.phase === 'queued')) commands.put('queue'); },
  'queue/pause'() { if (C.queueRunning) { C.pauseRequested = true; touch(); } },
  eject() { if (!C.queueRunning && !C.previewRunning && C.holderIn) commands.put('eject'); },
  'warmup/skip'() {},
  retry() {},
  roll(b) {
    if ('name' in b && String(b.name).trim()) C.rollName = String(b.name).trim().slice(0, 60);
    if (['color', 'bw', 'slide'].includes(b.film)) C.film = b.film;
    if ('filmBase' in b) { C.filmBase = b.filmBase; C.baseSource = b.baseSource || (b.filmBase ? 'picked' : 'measured'); }
    if (b.settings) {
      if (RESOLUTIONS.includes(b.settings.dpi)) C.settings.dpi = b.settings.dpi;
      for (const k of ['autoExposure', 'autofocus', 'multiSample']) if (k in b.settings) C.settings[k] = !!b.settings[k];
    }
    if ('extraWarmup' in b) C.extraWarmup = Math.max(0, Math.min(15, b.extraWarmup | 0));
    touch();
  },
  'roll/new'({ name }) {
    if (C.queueRunning || C.previewRunning) return false;
    const digits = C.rollName.replace(/\D/g, '');
    C.rollName = (name || (digits ? `Roll ${String(+digits + 1).padStart(2, '0')}` : 'Roll 01')).trim().slice(0, 60);
    Object.assign(C, { filmBase: null, baseSource: 'measured', stripNumber: 1, frames: strip(1), earlier: [] });
    C.exports.clear();
    touch();
    if (C.holderIn) commands.put('preview');
  },
  'message/dismiss'() { C.message = null; touch(); },
  shutdown() { return false; },
  'dial/here'() {},
  'update/check'() {},
  update() { return false; },
};

function setEdit(n, { edit = {}, rotation }) {
  const f = frameOf(n);
  if (!f) return false;
  for (const [k, v] of Object.entries(edit)) if (EDIT_KEYS.has(k)) f.edit[k] = v;
  if (rotation != null) f.rotation = ((rotation | 0) % 360 + 360) % 360;
  touch();
  return true;
}

// ---------------------------------------------------------------- the scanner loop

async function run() {
  C.connection = 'opening'; touch();
  await scanner.open();
  C.connection = 'warming'; touch();         // a simulated lamp needs no wait
  C.connection = 'ready'; touch();
  for (;;) {
    if (!C.holderIn) {
      if (scanner.holderPresent()) { C.holderIn = true; touch(); await previewAll(); }
      else await commands.get(0.5);           // drops commands that need a holder
      continue;
    }
    const cmd = await commands.get(null);
    if (cmd === 'queue') { if (await runQueue() && !stripHasMore()) await eject(); }
    else if (cmd === 'eject') await eject();
    else if (cmd === 'preview') await previewAll();
  }
}

const stripHasMore = () => C.frames.some(f => !f.skipped && !f.scanned && f.phase !== 'scanning');

async function eject() {
  await scanner.eject();
  C.holderIn = false;
  if (C.frames.some(f => f.scanned)) {
    for (const f of C.frames) if (f.scanned) C.earlier.push(f);
    C.stripNumber++;
    C.frames = strip(C.stripNumber);
  } else for (const f of C.frames) f.reset();
  touch();
}

function progress(f) {
  let last = 0;
  return p => { if (p - last >= 0.02 || p >= 1) { last = p; f.progress = p; touch(); } };
}

async function previewAll() {
  C.previewRunning = true; touch();
  try {
    for (const f of C.frames) {
      if (f.phase !== 'empty') continue;
      f.phase = 'previewing'; f.progress = 0; C.active = f; touch();
      const r = await scanner.scan(f.position, C.settings, true, progress(f));
      if (!C.frames.includes(f)) return;     // a new roll meanwhile
      f.source = r.image; f.sourceVersion = ++versions; f.exposure = r.exposure;
      if (f.phase === 'previewing') f.phase = 'previewed';
      touch();
    }
  } finally {
    C.previewRunning = false; C.active = null; touch();
  }
}

async function runQueue() {
  C.queueRunning = true; C.pauseRequested = false; touch();
  try {
    for (;;) {
      if (C.pauseRequested) return false;
      const f = C.frames.find(x => x.phase === 'queued');
      if (!f) return true;
      f.phase = 'scanning'; f.progress = 0; f.error = null; C.active = f; touch();
      let r;
      try { r = await scanner.scan(f.position, { ...C.settings }, false, progress(f)); }
      catch (e) { if (e instanceof Cancelled) { f.phase = 'queued'; return false; } throw e; }
      Object.assign(f, { source: r.image, sourceVersion: ++versions, fullSize: r.full, exposure: r.exposure, focus: r.focus, phase: 'scanned' });
      touch();
    }
  } finally {
    C.queueRunning = false; C.pauseRequested = false; C.active = null; touch();
  }
}

// ---------------------------------------------------------------- exports (exports.py)

const safeName = (t, fallback = 'Roll') =>
  (t.replace(/[\x00-\x1f\x7f/\\:*?"<>|]/g, '-').replace(/^[ .]+|[ .]+$/g, '').slice(0, 120) || fallback);
const stem = f => `${safeName(C.rollName).replace(/ /g, '')}_${f.name}`;

function rgba(img, P) {
  const out = new Uint8ClampedArray(img.w * img.h * 4);
  conv.render(img, P, out);
  return out;
}

function jpeg(img, P) {
  const canvas = document.createElement('canvas');
  canvas.width = img.w; canvas.height = img.h;
  canvas.getContext('2d').putImageData(new ImageData(rgba(img, P), img.w, img.h), 0, 0);
  return new Promise(r => canvas.toBlob(b => r(b), 'image/jpeg', 0.92));
}

/** Baseline TIFF, 16 bits per channel, uncompressed. */
function tiff16(w, h, rgb16) {
  const pixels = w * h * 6, n = 10, ifd = 8, extra = ifd + 2 + n * 12 + 4, start = extra + 6;
  const buf = new ArrayBuffer(start + pixels), v = new DataView(buf);
  v.setUint16(0, 0x4949); v.setUint16(2, 42, true); v.setUint32(4, ifd, true);
  v.setUint16(ifd, n, true);
  const tags = [[256, 4, w], [257, 4, h], [258, 3, 3, extra], [259, 3, 1], [262, 3, 2], [273, 4, start],
    [277, 3, 3], [278, 4, h], [279, 4, pixels], [284, 3, 1]];
  tags.forEach(([tag, type, count, value], i) => {
    const o = ifd + 2 + i * 12;
    v.setUint16(o, tag, true); v.setUint16(o + 2, type, true);
    v.setUint32(o + 4, value === undefined ? 1 : count, true);
    if (value !== undefined) v.setUint32(o + 8, value, true);
    else if (type === 3) v.setUint16(o + 8, count, true);
    else v.setUint32(o + 8, count, true);
  });
  for (let i = 0; i < 3; i++) v.setUint16(extra + i * 2, 16, true);
  new Uint16Array(buf, start).set(rgb16);
  return new Blob([buf], { type: 'image/tiff' });
}

function tiffPositive(img, P) {
  const px = rgba(img, P), out = new Uint16Array(img.w * img.h * 3);
  for (let p = 0, i = 0; i < out.length; p += 4, i += 3) { out[i] = px[p] * 257; out[i + 1] = px[p + 1] * 257; out[i + 2] = px[p + 2] * 257; }
  return tiff16(img.w, img.h, out);
}

const CRC = new Uint32Array(256).map((_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
function crc32(bytes) { let c = ~0; for (let i = 0; i < bytes.length; i++) c = CRC[(c ^ bytes[i]) & 255] ^ (c >>> 8); return ~c >>> 0; }

/** A zip that only stores: photos don't shrink further. */
async function zip(files) {
  const parts = [], central = [], enc = new TextEncoder();
  let offset = 0;
  for (const { name, blob } of files) {
    const data = new Uint8Array(await blob.arrayBuffer()), nm = enc.encode(name), crc = crc32(data);
    const head = new DataView(new ArrayBuffer(30));
    head.setUint32(0, 0x04034b50, true); head.setUint16(4, 20, true); head.setUint16(6, 0x0800, true);
    head.setUint32(14, crc, true); head.setUint32(18, data.length, true); head.setUint32(22, data.length, true);
    head.setUint16(26, nm.length, true);
    parts.push(head, nm, data);
    const c = new DataView(new ArrayBuffer(46));
    c.setUint32(0, 0x02014b50, true); c.setUint16(4, 20, true); c.setUint16(6, 20, true); c.setUint16(8, 0x0800, true);
    c.setUint32(16, crc, true); c.setUint32(20, data.length, true); c.setUint32(24, data.length, true);
    c.setUint16(28, nm.length, true); c.setUint32(42, offset, true);
    central.push(c, nm);
    offset += 30 + nm.length + data.length;
  }
  const size = central.reduce((s, p) => s + p.byteLength, 0), end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
  end.setUint32(12, size, true); end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, end], { type: 'application/zip' });
}

async function prepareExport({ frames: numbers = [], formats = [], analysis, maxEdge }) {
  const frames = numbers.map(frameOf).filter(f => f && f.scanned && f.source);
  formats = ['jpeg', 'tiff', 'raw'].filter(x => formats.includes(x));
  if (!frames.length || !formats.length) throw new Error('There is nothing to export.');
  const files = [], photos = new Map();
  for (const f of frames) {
    let img = conv.rotate(f.source, f.rotation);
    if (maxEdge && Math.max(img.w, img.h) > maxEdge) img = conv.downscale(img, maxEdge);
    const P = conv.params(analysis, { ...DEFAULT_EDIT, ...f.edit }, C.film);
    const photo = await jpeg(img, P);
    photos.set(f.number, URL.createObjectURL(photo));
    for (const fmt of formats) {
      if (fmt === 'jpeg') files.push({ name: `${stem(f)}.jpg`, blob: photo });
      if (fmt === 'tiff') files.push({ name: `${stem(f)}.tif`, blob: tiffPositive(img, P) });
      if (fmt === 'raw') files.push({ name: `${stem(f)}_raw.tif`, blob: tiff16(img.w, img.h, img.data) });
    }
    await new Promise(r => setTimeout(r));     // let the page breathe between photos
  }
  const single = files.length === 1;
  const name = single ? files[0].name : `${safeName(C.rollName).replace(/ /g, '')}.zip`;
  const url = URL.createObjectURL(single ? files[0].blob : await zip(files));
  const id = Math.random().toString(36).slice(2, 14);
  C.exports.set(id, { url, frames, photos });
  for (const old of [...C.exports.keys()].slice(0, -8)) {
    const e = C.exports.get(old);
    URL.revokeObjectURL(e.url);
    for (const u of e.photos.values()) URL.revokeObjectURL(u);
    C.exports.delete(old);
  }
  return { id, name, count: files.length, url };
}

// A tap on Export downloads the file: the frames in it count as exported.
document.addEventListener('click', e => {
  const a = e.target.closest?.('a[href^="blob:"]');
  if (!a) return;
  for (const x of C.exports.values()) if (x.url === a.href) {
    for (const f of x.frames) if (f.phase === 'scanned') f.phase = 'exported';
    touch();
  }
}, true);

// The full-size photo view loads /api/exports/<id>/photo/<n> as a picture.
const srcSetter = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
Object.defineProperty(HTMLImageElement.prototype, 'src', {
  ...srcSetter,
  set(value) {
    const m = /\/api\/exports\/([\w-]+)\/photo\/(\d+)$/.exec(String(value));
    const url = m && C.exports.get(m[1])?.photos.get(+m[2]);
    srcSetter.set.call(this, m ? url || 'data:,' : value);
  },
});

// ---------------------------------------------------------------- fetch and EventSource

const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json' } });
const realFetch = window.fetch.bind(window);

window.fetch = async (input, init = {}) => {
  const url = new URL(typeof input === 'string' ? input : input.url, location.href);
  if (url.origin !== location.origin || !url.pathname.startsWith('/api/')) return realFetch(input, init);
  const path = url.pathname.slice(5), method = (init.method || 'GET').toUpperCase();
  let body = {};
  try { body = init.body ? JSON.parse(init.body) : {}; } catch { body = {}; }
  if (method === 'GET') {
    if (path === 'state') return json(state());
    const m = /^frames\/(\d+)\/source$/.exec(path);
    const f = m && frameOf(+m[1]);
    if (f?.source) return new Response(f.source.data.slice().buffer, { headers: { 'X-Width': String(f.source.w), 'X-Height': String(f.source.h) } });
    return new Response('Not found', { status: 404 });
  }
  let m = /^frames\/(\d+)\/edit$/.exec(path);
  if (m) { const ok = setEdit(+m[1], body); return json({ ok }, ok ? 200 : 404); }
  if (path === 'exports') {
    try { return json(await prepareExport(body)); } catch (e) { return json({ error: e.message }, 400); }
  }
  if (path === 'network' || path === 'dial/pair') return json({ error: 'Not in the demo: this needs the stick.' }, 400);
  if (!(path in api)) return json({ error: 'not found' }, 404);
  return json({ ok: api[path](body) !== false });
};

class FakeEventSource {
  static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
  constructor() {
    this.readyState = FakeEventSource.OPEN;
    this.listeners = {};
    this.onmessage = this.onerror = null;
    pages.add(this);
    setTimeout(() => this._emit('message', JSON.stringify(state())));
    this.ping = setInterval(() => this._emit('ping', ''), 15000);
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter(f => f !== fn); }
  close() { this.readyState = FakeEventSource.CLOSED; pages.delete(this); clearInterval(this.ping); }
  _emit(type, data) {
    if (this.readyState !== FakeEventSource.OPEN) return;
    const e = new MessageEvent(type, { data });
    if (type === 'message') this.onmessage?.(e);
    for (const fn of this.listeners[type] || []) fn(e);
  }
}
window.EventSource = FakeEventSource;

run().catch(e => { C.connection = 'failed'; C.connectionMessage = String(e); touch(); });
