// Dual Scan on the iPad: watches the stick's state, edits on a copy of each frame,
// and asks the stick for full-size exports.
import * as conv from './converter.js';

const $ = id => document.getElementById(id);
const THUMB_EDGE = 360;
// What you can correct, in steps. `step` is one step in the edit's own numbers; `dial` is what
// Dial view shows.
const SETTINGS = [
  { key: 'cyan', label: 'Cyan', group: 'Colour', min: -30, max: 30, def: 0, step: 1, dial: true },
  { key: 'magenta', label: 'Magenta', group: 'Colour', min: -30, max: 30, def: 0, step: 1, dial: true },
  { key: 'yellow', label: 'Yellow', group: 'Colour', min: -30, max: 30, def: 0, step: 1, dial: true },
  { key: 'density', label: 'Density', group: 'Colour', min: -30, max: 30, def: 0, step: 1, dial: true },
  { key: 'temp', label: 'Temperature', group: 'Colour', min: -100, max: 100, def: 0, step: 5 },
  { key: 'tint', label: 'Tint', group: 'Colour', min: -100, max: 100, def: 0, step: 5 },
  { key: 'exposure', label: 'Exposure', group: 'Tone', min: -100, max: 100, def: 0, step: 5 },
  { key: 'contrast', label: 'Contrast', group: 'Tone', min: 0, max: 100, def: 30, step: 2, dial: true },
  { key: 'black', label: 'Blacks', group: 'Tone', min: -50, max: 50, def: 0, step: 2, dial: true },
  { key: 'white', label: 'Whites', group: 'Tone', min: -50, max: 50, def: 0, step: 2, dial: true },
  { key: 'saturation', label: 'Saturation', group: 'Tone', min: 0, max: 200, def: 100, step: 2, dial: true },
];
const DEFAULT_EDIT = { exposure: 0, contrast: 30, black: 0, white: 0, temp: 0, tint: 0, saturation: 100, wb: [0, 0, 0],
  cyan: 0, magenta: 0, yellow: 0, density: 0 };

let S = null;                       // the stick's state
const cache = new Map();            // number → { version, src, rotation, display, thumb, hist, base }
const local = new Map();            // number → { edit, rotation, until }: edits not yet echoed back
let selected = null;                // frame number on the stage
let selection = new Set();
let selectMode = false;
let showNegative = false;
let picking = null;                 // 'base' | 'grey'
let warmupEnd = 0;
let tab = 'edit';                   // edit, tools, scan, export: the right column
let mode = 'home';                  // a phone held upright: home, edit, tools, scan or export
let scaleOpen = true;               // the scale under the chosen setting
let adjustStart = null;             // a phone's Adjust: the edits it started from, for ✕
let dialView = localStorage.dialView === '1';
let setting = 'cyan';               // the one the keys and the Dial change

// ---------------------------------------------------------------- talking to the stick

async function post(path, body = {}) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  return r.ok ? r.json().catch(() => ({})) : Promise.reject(new Error((await r.json().catch(() => ({}))).error || r.statusText));
}

let events, heard = 0;
const PAGE = Math.random().toString(36).slice(2);     // which open page this is: the Dial works on one
function connect() {
  events?.close();
  heard = Date.now();
  events = new EventSource('/api/events?page=' + PAGE);
  events.onmessage = e => { heard = Date.now(); onState(JSON.parse(e.data)); };
  events.addEventListener('dial', e => { heard = Date.now(); for (const [action, ...args] of JSON.parse(e.data)) if (allowed(action)) run(action, ...(action === 'main' ? ['dial'] : args)); });
  events.addEventListener('ping', () => { heard = Date.now(); });
  events.onerror = () => { $('statusText').textContent = 'Reconnecting to the stick…'; };
}
// Safari can give up after the iPad slept or changed networks. The stick says something every 15 seconds.
setInterval(() => {
  const quiet = Date.now() - heard;
  if (quiet > 25000 || (quiet > 4000 && events?.readyState !== EventSource.OPEN)) connect();
}, 2000);

const fetching = new Set();
async function loadSource(f) {
  if (fetching.has(f.number)) return;
  fetching.add(f.number);
  try {
    const r = await fetch(`/api/frames/${f.number}/source?v=${f.sourceVersion}`);
    if (!r.ok) return;
    const w = +r.headers.get('X-Width'), h = +r.headers.get('X-Height');
    const src = { w, h, data: new Uint16Array(await r.arrayBuffer()) };
    const c = { version: f.sourceVersion, src, hist: conv.histogram(src), base: conv.estimateBase(src) };
    cache.set(f.number, c);
    makeDisplay(f.number);
    renderAll();
  } catch {                             // offline for a moment: the next state asks again
  } finally {
    fetching.delete(f.number);
    // A newer version may have arrived meanwhile.
    const now = allFrames().find(x => x.number === f.number);
    if (now && now.sourceVersion && now.sourceVersion !== f.sourceVersion) loadSource(now);
  }
}

// ---------------------------------------------------------------- state

function allFrames() { return S ? [...S.earlier, ...S.frames] : []; }
function frame(n) { return allFrames().find(f => f.number === n); }
function isScanned(f) { return f.phase === 'scanned' || f.phase === 'exported'; }

function editOf(f) {
  const l = local.get(f.number);
  return l ? l.edit : { ...DEFAULT_EDIT, ...f.edit };
}
function rotationOf(f) {
  const l = local.get(f.number);
  return l && l.rotation != null ? l.rotation : f.rotation;
}

function onState(s) {
  const first = !S;
  S = s;
  const now = Date.now();
  for (const [n, l] of local) if (l.until < now) local.delete(n);
  if (s.scanner.connection === 'warming') warmupEnd = now + s.scanner.warmupLeft * 1000;

  for (const f of allFrames()) {
    if (f.sourceVersion && cache.get(f.number)?.version !== f.sourceVersion) loadSource(f);
    const c = cache.get(f.number);
    if (c && c.rotation !== rotationOf(f)) makeDisplay(f.number);
  }
  const numbers = new Set(allFrames().map(f => f.number));
  if (selected == null || !numbers.has(selected)) selected = S.frames[0]?.number ?? null;
  selection = new Set([...selection].filter(n => numbers.has(n)));
  if (!selection.size && selected != null) selection.add(selected);

  update();
  updateDial();
  if (first) renderAll();
}

// ---------------------------------------------------------------- conversion

function rollBase() {
  if (S.roll.baseSource !== 'measured' && S.roll.filmBase) return S.roll.filmBase;
  const bases = allFrames().map(f => cache.get(f.number)?.base).filter(Boolean);
  return bases.length ? [0, 1, 2].map(c => Math.min(...bases.map(b => b[c]))) : null;
}

/** The conversion is shared by the roll: scanned frames when there are any, else the previews. */
function rollAnalysis() {
  const scanned = allFrames().filter(isScanned).map(f => cache.get(f.number)?.hist).filter(Boolean);
  const pool = scanned.length ? scanned : S.frames.filter(f => !f.skipped).map(f => cache.get(f.number)?.hist).filter(Boolean);
  return conv.analyze(pool.length ? conv.mergeHistograms(pool) : null, rollBase());
}

function makeDisplay(n) {
  const c = cache.get(n), f = frame(n);
  if (!c || !f) return;
  c.rotation = rotationOf(f);
  c.display = conv.rotate(c.src, c.rotation);
  c.thumb = conv.downscale(c.display, THUMB_EDGE);
}

let stageQueued = false, thumbsQueued = new Set();
function renderAll() { for (const f of allFrames()) thumbsQueued.add(f.number); scheduleRender(); }
function renderFrame(n) { thumbsQueued.add(n); scheduleRender(); }

function scheduleRender() {
  if (stageQueued) return;
  stageQueued = true;
  requestAnimationFrame(() => {
    stageQueued = false;
    if (!S) return;
    const an = rollAnalysis();
    drawStage(an);
    for (const n of thumbsQueued) drawThumb(n, an);
    thumbsQueued.clear();
  });
}

function drawInto(canvas, img, f, an, negative) {
  if (canvas.width !== img.w || canvas.height !== img.h) { canvas.width = img.w; canvas.height = img.h; }
  const ctx = canvas.getContext('2d');
  const id = ctx.createImageData(img.w, img.h);
  if (negative) conv.renderNegative(img, id.data);
  else conv.render(img, conv.params(an, editOf(f), S.roll.film), id.data);
  ctx.putImageData(id, 0, 0);
}

function drawStage(an) {
  const f = frame(selected), c = f && cache.get(f.number), canvas = $('canvas');
  const empty = $('stageEmpty');
  if (!c?.display) {
    canvas.hidden = true;
    empty.textContent = !f ? '' : f.phase === 'previewing' ? 'Previewing…' : 'Not previewed yet';
    return;
  }
  canvas.hidden = false;
  empty.textContent = '';
  drawInto(canvas, c.display, f, an, showNegative);
}

function drawThumb(n, an) {
  const el = document.querySelector(`.thumb[data-n="${n}"] canvas`);
  const f = frame(n), c = cache.get(n);
  if (el && f && c?.thumb) drawInto(el, c.thumb, f, an, false);
}

// ---------------------------------------------------------------- the page

function update() {
  const sc = S.scanner;
  const hasPreviews = allFrames().some(f => cache.has(f.number) || f.sourceVersion);
  const screen = sc.connection !== 'ready' && !hasPreviews ? 'connect'
    : !sc.holderIn && !hasPreviews ? 'insert' : 'work';
  $('connect').hidden = screen !== 'connect';
  $('insert').hidden = screen !== 'insert';
  $('work').hidden = screen !== 'work';
  if (screen === 'connect') updateConnect();
  if (screen === 'work') updateWork();
  if (S.message) toast(S.message, () => post('/api/message/dismiss'));
  updateUpdate(screen);
  updateNetwork();
  updateNas();
}

// ---------------------------------------------------------------- the NAS and the library

/** Scans go to the NAS or nowhere, so a missing NAS is said loudly and stays said. */
function updateNas() {
  const n = S.nas, bar = $('nasBar');
  $('libraryOpen').hidden = !n;
  bar.hidden = !n || n.status === 'ok' || !n.status;
  if (bar.hidden) return;
  bar.classList.toggle('checking', n.status === 'checking');
  $('nasText').textContent = n.status === 'checking' ? `Looking for the NAS at ${n.root}…`
    : `${n.error || 'The NAS isn\'t reachable.'} Nothing is scanned until it's back; nothing is kept on the stick instead.`;
}

const lib = { folder: null, frames: [] };
const libPic = (folder, file, size, v) =>
  `/api/library/picture?folder=${encodeURIComponent(folder)}&file=${encodeURIComponent(file)}&size=${size}&v=${v}`;

async function libGet(url) {
  const r = await fetch(url);
  const b = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(b.error || `The stick said ${r.status}.`);
  return b;
}

function libEmpty(text) {
  $('libEmpty').hidden = !text;
  $('libEmpty').textContent = text || '';
}

async function openLibrary() {
  $('more').hidden = true;
  $('library').hidden = false;
  lib.folder = null;
  $('libTitle').textContent = 'Library';
  $('libCount').textContent = '';
  $('libFrames').replaceChildren();
  libEmpty('Reading the NAS…');
  try {
    const { folders } = await libGet('/api/library');
    if (lib.folder) return;
    $('libCount').textContent = `${folders.length} roll${folders.length === 1 ? '' : 's'}`;
    $('libGrid').replaceChildren(...folders.map(f => {
      const b = document.createElement('button');
      b.innerHTML = (f.cover ? `<img class="pic" loading="lazy" decoding="async" alt="">` : `<div class="pic"></div>`)
        + `<span class="name"></span><span class="count">${f.count} frame${f.count === 1 ? '' : 's'}</span>`;
      if (f.cover) b.querySelector('img').src = libPic(f.name, f.cover, 'thumb', f.v);
      b.querySelector('.name').textContent = f.name;
      b.onclick = () => openFolder(f.name);
      return b;
    }));
    libEmpty(folders.length ? '' : 'No rolls on the NAS yet.');
  } catch (err) {
    $('libGrid').replaceChildren();
    libEmpty(err.message);
  }
}

async function openFolder(name) {
  lib.folder = name;
  $('libGrid').replaceChildren();
  $('libTitle').textContent = name;
  $('libCount').textContent = '';
  libEmpty('Reading the folder…');
  $('library').scrollTop = 0;
  try {
    const f = await libGet(`/api/library/folder?name=${encodeURIComponent(name)}`);
    if (lib.folder !== name) return;
    lib.frames = f.frames;
    $('libCount').textContent = `${f.frames.length} frame${f.frames.length === 1 ? '' : 's'}`;
    $('libFrames').replaceChildren(...f.frames.map((x, i) => {
      const b = document.createElement('button');
      b.innerHTML = `<img class="pic" loading="lazy" decoding="async" alt="">`;
      b.querySelector('img').src = libPic(name, x.name, 'large', x.large);
      b.querySelector('img').alt = x.name;
      b.onclick = () => openViewer(i);
      return b;
    }));
    libEmpty(f.frames.length ? '' : 'No frames in this folder.');
  } catch (err) {
    libEmpty(err.message);
  }
}

function openViewer(i) {
  lib.at = (i + lib.frames.length) % lib.frames.length;
  const x = lib.frames[lib.at];
  $('viewerImg').src = libPic(lib.folder, x.name, 'large', x.large);
  $('viewerText').textContent = `${x.name} · ${lib.at + 1} / ${lib.frames.length}`;
  $('viewer').hidden = false;
}

function libraryBack() {
  if (!$('viewer').hidden) { $('viewer').hidden = true; return true; }
  if ($('library').hidden) return false;
  if (lib.folder) { openLibrary(); return true; }
  $('library').hidden = true;
  $('libFrames').replaceChildren();
  return true;
}

function libraryKeys(e) {
  if ($('library').hidden) return false;
  if (e.key === 'Escape' || (e.key === 'Backspace' && $('viewer').hidden)) { libraryBack(); }
  else if (!$('viewer').hidden && (e.key === 'ArrowRight' || e.key === ' ')) openViewer(lib.at + 1);
  else if (!$('viewer').hidden && e.key === 'ArrowLeft') openViewer(lib.at - 1);
  else return true;      // the library is in front: the editor's keys stay off
  e.preventDefault();
  return true;
}

// ---------------------------------------------------------------- Wi-Fi or Direct

let net = { view: 'home' };         // home, direct, wifi, join (ssid), other, moving (to)
const netActive = () => S.network?.active === 'direct' ? 'direct' : 'wifi';

function updateNetwork() {
  const n = S.network;
  for (const b of document.querySelectorAll('.netOpen')) b.hidden = !n;
  if (!n) { $('network').hidden = true; return; }
  if (net.view === 'moving' && !n.switching) net = { view: 'home' };      // it's back, joined or not
  if (!$('network').hidden) drawNetwork();
}

function showNet(view, more = {}) {
  net = { view, ...more };
  $('netName').value = $('netPassword').value = '';
  drawNetwork();
  if (view === 'join') $('netPassword').focus();
  if (view === 'other') $('netName').focus();
}

function drawNetwork() {
  const n = S.network, v = net.view, text = $('netText');
  const form = v === 'join' || v === 'other';
  setSeg($('netMode'), v === 'direct' || v === 'wifi' ? v : netActive());
  $('netMode').hidden = form || v === 'moving';
  $('netForm').hidden = !form;
  $('netName').hidden = v !== 'other';
  $('netList').hidden = v !== 'home';
  $('netBack').hidden = v === 'home' || v === 'moving';
  $('netGo').hidden = v === 'home' || v === 'moving';
  $('netGo').parentElement.hidden = $('netGo').hidden;
  $('netGo').textContent = { direct: 'Switch to Direct', wifi: 'Switch to Wi-Fi', join: 'Join', other: 'Save' }[v] || '';
  $('netError').textContent = net.error || (v === 'home' && n.error) || '';
  $('netError').hidden = !$('netError').textContent;
  // `*` around a word makes it bold; everything goes in as text.
  const say = s => text.replaceChildren(...s.split('*').map((t, i) => { const e = document.createElement(i % 2 ? 'b' : 'span'); e.textContent = t; return e; }));
  const bold = s => s.replaceAll('*', '∗');
  const own = `*${bold(n.direct.ssid)}* (password *${bold(n.direct.password)}*)`;
  const there = net.to === 'direct' ? own : net.to ? `*${bold(net.to)}*` : "the stick's Wi-Fi";
  if (v === 'moving') say(`Switching. Now open Settings › Wi-Fi on this iPad and join ${there}. This page comes back by itself. If it doesn't within a minute, join ${net.to === 'direct' ? 'your Wi-Fi' : own} again.`);
  else if (v === 'direct') say(`The stick makes its own Wi-Fi, ${own}. After you switch, join it on this iPad. It has no internet. A download that's running stops.`);
  else if (v === 'wifi') say('The stick joins a Wi-Fi it knows. After you switch, join the same one on this iPad.');
  else if (v === 'join') say(`The password of *${bold(net.ssid)}*. The stick leaves the network it's on.`);
  else if (v === 'other') say("Save a Wi-Fi for later, like your home's. The stick joins it when it's in range.");
  else if (n.active === 'direct') say(n.mode === 'direct' ? "Direct: this iPad is connected straight to the stick." : "The stick found no Wi-Fi it knows, so it made its own.");
  else say(n.name ? `The stick is on *${bold(n.name)}*.` : 'The stick is not on a Wi-Fi.');
  if (v === 'home') drawNetworkList(n);
}

function drawNetworkList(n) {
  const key = JSON.stringify([n.networks, n.saved, n.name]);
  if ($('netList').dataset.key === key) return;
  $('netList').dataset.key = key;
  const row = (name, note, click) => {
    const b = document.createElement('button'), a = document.createElement('span'), d = document.createElement('span');
    a.textContent = name; d.textContent = note; d.className = 'dim';
    b.append(a, d);
    b.onclick = click;
    return b;
  };
  const near = n.networks.filter(w => w.ssid !== n.name);
  const away = n.saved.filter(s => s !== n.name && !near.some(w => w.ssid === s));
  $('netList').replaceChildren(
    ...near.map(w => row(w.ssid, w.known ? 'Saved' : w.secure ? '' : 'No password', () => w.secure || w.known ? showNet('join', { ssid: w.ssid, known: w.known }) : moveNetwork('join', w.ssid))),
    ...away.map(s => row(s, 'Saved, not in range', () => {})),
    row('Save another Wi-Fi…', '', () => showNet('other')));
  for (const b of $('netList').children) if (b.lastChild.textContent.includes('not in range')) b.disabled = true;
}

async function askNetwork(action, ssid, password) {
  try { await post('/api/network', { action, ssid, password }); return true; }
  catch (e) { net.error = e.message; drawNetwork(); return false; }
}
async function moveNetwork(action, ssid, password) {
  if (await askNetwork(action, ssid, password)) { S.network.switching = true; showNet('moving', { to: action === 'direct' ? 'direct' : ssid }); }
}

async function networkGo() {
  const name = $('netName').value.trim(), password = $('netPassword').value;
  net.error = null;
  if (net.view === 'direct' || net.view === 'wifi') return moveNetwork(net.view);
  if (net.view === 'join') {
    if (!password && !net.known) { net.error = 'Type the password.'; return drawNetwork(); }
    return moveNetwork('join', net.ssid, password);
  }
  if (net.view === 'other' && await askNetwork('save', name, password)) { showNet('home'); toast(`${name} is saved.`); }
}

function bindNetwork() {
  for (const b of document.querySelectorAll('.netOpen')) b.onclick = () => {
    $('network').hidden = false;
    showNet('home');
    if (netActive() === 'wifi') post('/api/network', { action: 'scan' }).catch(() => {});
  };
  $('netClose').onclick = () => { $('network').hidden = true; };
  $('netBack').onclick = () => showNet('home');
  $('netGo').onclick = networkGo;
  $('netForm').onsubmit = e => e.preventDefault();
  $('netForm').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); networkGo(); } };
  $('netMode').onclick = e => { const v = e.target.dataset.v; if (v) showNet(v === netActive() ? 'home' : v); };
}

// ---------------------------------------------------------------- updates over the air

let bootVersion;
function updateUpdate(screen) {
  const u = S.update;
  if (!u) return;
  if (bootVersion === undefined) { bootVersion = u.current; post('/api/update/check'); }
  else if (u.current && u.current !== bootVersion) { location.reload(); return; }
  const busy = S.queueRunning || S.previewRunning;
  $('updateChip').hidden = !u.available || u.updating || screen !== 'work';
  $('updateChip').disabled = busy;
  $('updateBar').hidden = !(u.updating || (u.available && screen !== 'work'));
  $('updateText').textContent = u.updating ? 'Updating the stick. It restarts in a few minutes; the roll stays.' : 'A new version of Dual Scan is available.';
  $('updateBtn').hidden = u.updating;
  $('updateBtn').disabled = busy;
}

function startUpdate() {
  const notes = S.update.notes.length ? '\n\nWhat is new:\n' + S.update.notes.map(n => '• ' + n).join('\n') : '';
  if (!confirm(`Update the stick?${notes}\n\nIt takes a few minutes and restarts. Your roll stays.`)) return;
  post('/api/update').catch(e => toast(e.message));
}

function updateConnect() {
  const c = S.scanner.connection;
  const order = ['searching', 'opening', 'warming', 'ready'];
  const at = order.indexOf(c);
  const state = { plug: at > 0 ? 'done' : 'now', warm: at >= 3 ? 'done' : at >= 1 ? 'now' : 'todo', cal: at >= 2 ? 'done' : 'todo', holder: 'todo' };
  if (c === 'failed') Object.assign(state, { plug: 'now', warm: 'todo', cal: 'todo' });
  for (const el of document.querySelectorAll('.step')) el.className = 'step ' + state[el.dataset.step];
  $('plugDetail').textContent = c === 'searching' ? 'Looking for a Dimage Scan Dual IV on USB' : `${S.scanner.name || 'Scanner'} is answering`;
  $('skipWarmup').hidden = c !== 'warming' || S.scanner.simulated;
  $('retry').hidden = c !== 'failed';
  $('connectMessage').textContent = c === 'failed' ? S.scanner.message || 'The scanner stopped answering.' : '';
}

function tickClock() {
  if (S?.scanner.connection === 'warming') {
    const s = Math.max(0, Math.round((warmupEnd - Date.now()) / 1000));
    $('warmClock').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  } else if (S?.scanner.connection === 'opening') {
    $('warmClock').textContent = '…';
  } else $('warmClock').textContent = '';
}
setInterval(tickClock, 500);

function updateWork() {
  const r = S.roll, sc = S.scanner;
  const ph = phone.matches;
  document.body.classList.toggle('phone', ph);
  document.body.dataset.mode = ph ? mode : '';
  // In a sheet the big button moves down to the bottom, over the tools and tabs it hides.
  if (ph) $('work').style.setProperty('--below', `${$('quick').offsetHeight + $('nav').offsetHeight}px`);
  if (document.activeElement !== $('rollName')) $('rollName').value = r.name;
  setSeg($('film'), r.film);
  $('statusText').textContent = statusText();
  $('scannerName').textContent = sc.name || '';
  $('dialCell').hidden = !dialView;
  // Once there are pictures the connecting screen stays away, so its buttons live here.
  const failed = sc.connection === 'failed';
  $('reconnect').hidden = !failed && (sc.connection !== 'warming' || sc.simulated);
  $('reconnect').textContent = failed ? 'Try again' : 'Skip the extra warm-up';
  if (failed && !wasFailed) toast('Scanner problem: ' + (sc.message || 'it stopped answering.'));
  wasFailed = failed;
  $('newRoll').disabled = S.queueRunning || S.previewRunning;
  $('shutDown').hidden = !S.canShutDown;
  $('shutDown').disabled = S.queueRunning;

  // What you do to this frame: the tools
  const f = frame(selected);
  $('adjustFrame').textContent = f ? f.name : '';
  const sel = selectedFrames().filter(x => S.frames.includes(x));
  const skippable = sel.filter(x => !isScanned(x));
  setCell('skipToggle', skippable.length && skippable.every(x => x.skipped) ? 'Unskip' : 'Skip frame');
  $('skipToggle').disabled = !skippable.length;
  const shown = !!cache.get(selected)?.display;
  for (const id of ['rotate', 'negative', 'pickBase', 'pickGrey', 'copyAll', 'resetEdit']) $(id).disabled = !shown;
  $('negative').classList.toggle('on', showNegative);
  $('resetBase').hidden = r.baseSource === 'measured';
  $('baseNote').textContent = r.baseSource === 'measured' ? 'Film base: measured from the roll. If the whole roll looks off, pick a clear piece of film with Film base.'
    : 'Film base: picked by hand. Measure base goes back to measuring it from the roll.';
  $('pickBase').classList.toggle('on', picking === 'base');
  $('pickGrey').classList.toggle('on', picking === 'grey');
  for (const b of document.querySelectorAll('[data-press]')) {
    const t = $(b.dataset.press);
    b.disabled = t.disabled;
    b.classList.toggle('on', t.classList.contains('on'));
  }
  $('canvasWrap').classList.toggle('picking', !!picking);
  $('pickHint').hidden = !picking;
  $('pickHint').textContent = picking === 'base' ? 'Tap bare, unexposed film' : 'Tap something that should be grey or white';

  // The right column, or on a phone the sheet
  const pane = paneShown();
  setSeg($('tabs'), pane);
  $('paneEdit').hidden = pane !== 'edit' && !(ph && mode === 'edit');
  $('paneTools').hidden = pane !== 'tools';
  $('paneScan').hidden = pane !== 'scan';
  $('paneExport').hidden = pane !== 'export';
  updateSettings(f);
  const dpi = $('dpi');
  if (dpi.dataset.list !== String(sc.resolutions)) {
    dpi.innerHTML = sc.resolutions.map(v => `<button data-v="${v}">${v}</button>`).join('');
    dpi.dataset.list = String(sc.resolutions);
  }
  setSeg(dpi, String(r.settings.dpi));
  setSeg($('ae'), r.settings.autoExposure ? '1' : '0');
  setSeg($('af'), r.settings.autofocus ? '1' : '0');
  setSeg($('ms'), r.settings.multiSample ? '1' : '0');
  const queued = S.frames.filter(x => x.phase === 'queued');
  $('queueNote').textContent = queued.length ? `Queue: ${queued.map(x => x.name).join(' · ')}` : 'The queue is empty. Add frames with the big button.';
  updateMain();
  updateExport();

  updateStrip();
  $('eject').disabled = S.queueRunning || S.previewRunning || !sc.holderIn;
  $('selectMode').classList.toggle('on', selectMode);
  $('selectMode').textContent = selectMode ? 'Done' : 'Select';
  scheduleRender();
}
let wasFailed = false;

function setCell(id, text) { const el = $(id).querySelector('.val') || $(id); if (el.textContent !== text) el.textContent = text; }

const DIAL_MARK = '<svg class="dialmark" viewBox="0 0 20 16" aria-hidden="true"><rect x="1" y="3" width="18" height="12" rx="3"/><path d="M5 1h2M13 1h2"/><path class="mid" d="M8.5 1h3"/></svg>';
/** A big button. `progress` (0...1) fills it up; `dial` marks the one the Dial's middle button presses. */
function setMain(el, words, progress = null, dial = false) {
  const html = (dial ? DIAL_MARK : '') + words.filter(Boolean).map(w => `<span>${w}</span>`).join('');
  if (el.dataset.html !== html) { el.innerHTML = html; el.dataset.html = html; }
  el.classList.toggle('busy', progress != null);
  el.style.setProperty('--p', `${Math.round((progress || 0) * 100)}%`);
}

/** What the big button, and the small one beside it, do now. It follows the frame on the stage. */
function plan() {
  const a = S.active != null ? frame(S.active) : null;
  const queued = S.frames.filter(f => f.phase === 'queued').length;
  const sel = selectedFrames().filter(x => S.frames.includes(x) || isScanned(x));
  const canQueue = sel.filter(x => x.phase === 'previewed' && !x.skipped && S.frames.includes(x));
  const inQueue = sel.filter(x => x.phase === 'queued'), scanned = sel.filter(isScanned);
  const name = list => list.length === 1 ? list[0].name : `${list.length}`;
  const noNas = S.nas && S.nas.status !== 'ok';         // scans would have nowhere to go
  const scanN = { words: [noNas ? 'No NAS' : `Scan ${queued} frame${queued > 1 ? 's' : ''}`], act: 'start', disabled: noNas };
  const scanSmall = queued && !noNas ? { text: `Scan ${queued}`, act: 'start' } : null;
  if (S.previewRunning) return { main: { words: ['Reading', a ? `${a.position} / 6` : ''], progress: a?.progress || 0, disabled: true } };
  if (S.queueRunning) {
    const done = S.frames.filter(isScanned).length;
    return { main: { words: [S.pauseRequested ? 'Pausing…' : 'Pause', a ? `${done + 1} of ${done + queued + 1}` : ''], progress: a?.progress || 0, disabled: S.pauseRequested, act: 'pause' } };
  }
  if (canQueue.length) return { main: { words: [`Add ${name(canQueue)} to queue`], act: 'add', frames: canQueue }, second: scanSmall };
  if (inQueue.length) return { main: scanN, second: { text: 'Remove', act: 'remove', frames: inQueue } };
  if (scanned.length) return { main: { words: [`Export ${name(scanned)}`], act: 'export' }, second: scanSmall };
  if (queued) return { main: scanN };
  return { main: { words: ['Scan'], disabled: true } };
}
let planned = null;

function updateMain() {
  planned = plan();
  const m = planned.main, b = $('mainBtn'), s2 = $('secondBtn');
  const exporting = paneShown() === 'export';
  b.hidden = exporting;
  setMain(b, m.words, m.progress ?? null, !!S.dial?.connected);
  b.disabled = !!m.disabled || !m.act;
  s2.hidden = exporting || !planned.second;
  if (planned.second) s2.textContent = planned.second.text;
}

function act(what, fromDial = false) {
  if (!what?.act || what.disabled) return;
  const frames = (what.frames || []).map(f => f.number);
  ({
    add: () => post('/api/queue', { frames, on: true }),
    remove: () => post('/api/queue', { frames, on: false }),
    start: () => post('/api/queue/start'),
    pause: () => post('/api/queue/pause'),
    // A download needs a tap on the screen: from the Dial, go on to the next frame instead.
    export: () => fromDial ? step(1) : openPane('export'),
  })[what.act]();
}

/** In or out of the queue, for the selected frames (Space). */
function toggleQueue() {
  const sel = selectedFrames().filter(f => S.frames.includes(f));
  const add = sel.some(f => f.phase === 'previewed' && !f.skipped);
  if (sel.length) post('/api/queue', { frames: sel.map(f => f.number), on: add });
}

function statusText() {
  const free = S.diskFree != null ? S.diskFree / 1e9 : null;
  const film = { color: 'Colour', bw: 'B&W', slide: 'Slide' }[S.roll.film] || '';
  // A phone has room for less: the film type is in the Scan sheet, and "dpi" goes.
  const text = (phone.matches ? [`${S.roll.settings.dpi}`, statusWords()] : [film, `${S.roll.settings.dpi} dpi`, statusWords()]).join(' · ');
  return free != null && free < 10 ? `${text} · ${free.toFixed(1)} GB free` : text;
}

function statusWords() {
  const sc = S.scanner;
  if (sc.connection === 'failed') return 'Problem';
  if (sc.connection !== 'ready') return 'Connecting';
  if (S.previewRunning) return 'Reading';
  if (S.queueRunning) return 'Scanning';
  if (!sc.holderIn) return 'Insert a strip';
  return 'Ready';
}

function frameNote(f) {
  if (f.skipped) return 'Skip';
  return { previewing: 'Reading', queued: 'Queue', scanning: `${Math.round(f.progress * 100)}%`, scanned: 'Done', exported: 'Saved' }[f.phase] || '';
}

function updateStrip() {
  const strip = $('strip');
  const groups = [];
  const byStrip = new Map();
  for (const f of S.earlier) {
    const k = Math.floor((f.number - 1) / 6) + 1;
    if (!byStrip.has(k)) byStrip.set(k, []);
    byStrip.get(k).push(f);
  }
  for (const [k, list] of byStrip) groups.push([`Strip ${k}`, list]);
  groups.push([`Strip ${S.roll.strip}`, S.frames]);
  const key = groups.map(([l, list]) => l + list.map(f => f.number).join(',')).join('|');
  if (strip.dataset.key !== key) {
    strip.innerHTML = groups.map(([label, list]) =>
      `<div class="stripsep">${label}</div>` + list.map(f =>
        `<div class="thumb" data-n="${f.number}"><div class="pic"><canvas></canvas></div><div class="meta"><i class="sq"></i><span>${f.name}</span><span class="pm">±</span><span class="lb"></span></div></div>`).join('')).join('');
    strip.dataset.key = key;
    strip.scrollLeft = [...strip.querySelectorAll('.stripsep')].pop().nextElementSibling.offsetLeft - strip.offsetLeft - 8;   // the strip in the scanner
    renderAll();
  }
  for (const f of allFrames()) {
    const el = strip.querySelector(`.thumb[data-n="${f.number}"]`);
    if (!el) continue;
    el.classList.toggle('sel', f.number === selected);
    el.classList.toggle('multi', f.number !== selected && selection.has(f.number));
    el.classList.toggle('skipped', f.skipped);
    el.classList.toggle('corrected', isCorrected(editOf(f)));
    const busy = f.phase === 'scanning' || f.phase === 'previewing';
    el.style.setProperty('--p', busy ? `${Math.round(f.progress * 100)}%` : '0%');
    const note = el.querySelector('.lb'), text = frameNote(f);
    if (note.textContent !== text) note.textContent = text;
  }
}

function setSeg(el, value) {
  for (const b of el.querySelectorAll('button')) b.classList.toggle('on', b.dataset.v === value);
}

function selectedFrames() { return [...selection].sort((a, b) => a - b).map(frame).filter(Boolean); }
function editTargets() { return selectedFrames().filter(f => cache.get(f.number)?.display); }

// ---------------------------------------------------------------- editing

const pendingPosts = new Map();
function setLocal(f, changes) {
  const l = local.get(f.number) || { edit: editOf(f), rotation: rotationOf(f) };
  if (changes.edit) l.edit = { ...l.edit, ...changes.edit };
  if (changes.rotation != null) l.rotation = changes.rotation;
  l.until = Date.now() + 4000;          // the stick's echo can lag behind a fast slider
  local.set(f.number, l);
  clearTimeout(pendingPosts.get(f.number));
  pendingPosts.set(f.number, setTimeout(() => {
    post(`/api/frames/${f.number}/edit`, { edit: l.edit, rotation: l.rotation }).catch(e => toast(e.message));
  }, 250));
}

// Every edit goes through here, so it can be undone: per frame, with the edit as it was before.
const history = new Map();          // number → { undo: [], redo: [], group, at }
function applyEdit(f, changes, group = null) {
  const h = history.get(f.number) || { undo: [], redo: [] };
  const now = Date.now();
  // A dragged slider or a key held down is one step back, not fifty.
  if (!group || h.group !== group || now - h.at > 1000) h.undo.push(editOf(f));
  if (h.undo.length > 100) h.undo.shift();
  h.redo = [];
  h.group = group;
  h.at = now;
  history.set(f.number, h);
  setLocal(f, { edit: changes });
  renderFrame(f.number);
}

function stepBack(from, to) {
  const f = frame(selected), h = f && history.get(f.number);
  if (!h?.[from].length) return;
  h[to].push(editOf(f));
  h.group = null;
  setLocal(f, { edit: h[from].pop() });
  renderFrame(f.number);
  update();
}

const settingOf = key => SETTINGS.find(s => s.key === key);
const shownSettings = () => SETTINGS.filter(s => !dialView || s.dial);
const stepsOf = (s, e) => Math.round((e[s.key] - s.def) / s.step);
const minSteps = s => Math.ceil((s.min - s.def) / s.step), maxSteps = s => Math.floor((s.max - s.def) / s.step);
const isCorrected = e => Object.keys(DEFAULT_EDIT).some(k => String(e[k]) !== String(DEFAULT_EDIT[k]));
const signed = v => v > 0 ? `+${v}` : v < 0 ? `−${-v}` : '0';

/** Puts a setting on the selected frames: `to` gets each frame's steps and returns the new ones. */
function change(key, to, group) {
  const s = settingOf(key);
  for (const f of editTargets()) {
    const was = stepsOf(s, editOf(f)), v = Math.max(minSteps(s), Math.min(maxSteps(s), to(was)));
    if (v !== was) { applyEdit(f, { [key]: s.def + v * s.step }, group); lightUp = key; }
  }
  if (shownSettings().includes(s)) setting = key;
  scaleOpen = true;
  if (!phone.matches) tab = 'edit';
  update();
}
function nudge(key, by) { change(key, v => v + by, 'key ' + key); }
function moveSetting(by) {
  const list = shownSettings().map(s => s.key);
  setting = list[(list.indexOf(setting) + by + list.length) % list.length];
  scaleOpen = true;
  if (!phone.matches) tab = 'edit';
  update();
}

function setDialView(on) {
  dialView = on;
  localStorage.dialView = on ? '1' : '0';
  if (!shownSettings().includes(settingOf(setting))) setting = 'cyan';
  buildSettings();
  update();
  updateHelp();
}

let lightUp = null;                 // the setting that just changed
const litTimers = new Map();
// A phone held upright edits like Snapseed: the photo stays in view, one setting at a time on the big scale.
const phone = matchMedia('(max-width: 600px)');
function buildSettings() {
  document.body.classList.toggle('dial', dialView);
  $('scale')?.remove();
  const groups = [...new Set(SETTINGS.map(s => s.group))];
  $('paneEdit').innerHTML = groups.map(g => `<div class="group"><span class="lb">${g}</span>` + shownSettings().filter(s => s.group === g).map(s =>
    `<button class="set" data-k="${s.key}" role="slider" aria-label="${s.label}" aria-valuemin="${minSteps(s)}" aria-valuemax="${maxSteps(s)}"><span>${s.label}</span><b class="val"></b></button>`).join('') + '</div>').join('') +
    '<div id="scale"><div class="track"></div></div>';
}

/** The scale opens under the chosen setting; on a phone it sits in the Adjust bar. */
function placeScale() {
  const scale = $('scale'), pane = $('paneEdit');
  const row = pane.querySelector('.set.sel');
  if (phone.matches) { if (scale.parentElement !== $('adjustBar')) $('setName').after(scale); }
  else if (row && row.nextElementSibling !== scale) {
    // Moved under another setting: it opens there, rather than jumping.
    row.after(scale);
    scale.classList.add('shut');
    scale.offsetHeight;
  }
  scale.classList.toggle('shut', !phone.matches && (!scaleOpen || !row));
  if (scale.dataset.key === setting) return;
  scale.dataset.key = setting;
  const s = settingOf(setting), a = minSteps(s), z = maxSteps(s);
  let html = '';
  for (let k = 0; k < 2; k++) html += `<i style="left:${a * 48}px;width:${(z - a) * 48 + 1}px"></i>`;
  for (let v = a; v <= z; v++) html += `<span data-v="${v}" style="left:${v * 48}px">${signed(v)}</span>`;
  scale.firstChild.innerHTML = html;
}

function updateSettings(f) {
  const e = f && cache.get(f.number)?.display ? editOf(f) : null;
  for (const row of document.querySelectorAll('.set')) {
    const s = settingOf(row.dataset.k), v = e ? stepsOf(s, e) : 0;
    row.lastChild.textContent = e ? signed(v) : '–';
    row.setAttribute('aria-valuenow', v);
    row.classList.toggle('zero', !v);
    row.classList.toggle('sel', s.key === setting);
    if (s.key === lightUp) {
      row.classList.add('lit');
      clearTimeout(litTimers.get(s.key));
      litTimers.set(s.key, setTimeout(() => row.classList.remove('lit'), 350));
    }
  }
  lightUp = null;
  const s = settingOf(setting), v = e ? stepsOf(s, e) : 0;
  $('setName').children[1].textContent = s.label;
  $('setName').lastChild.textContent = e ? signed(v) : '–';
  placeScale();
  const scale = $('scale');
  scale.style.setProperty('--v', v);
  for (const n of scale.querySelectorAll('span')) n.classList.toggle('at', +n.dataset.v === v);
}

function pickSetting(key) {
  if (setting === key) scaleOpen = !scaleOpen;
  else { setting = key; scaleOpen = true; }
  update();
}

function bindSettings() {
  const pane = $('paneEdit');
  pane.addEventListener('click', e => {
    const row = e.target.closest('.set');
    // A phone's list of settings lies over the photo: picking one closes it, so you see the photo again.
    if (phone.matches) { $('side').classList.remove('listing'); if (row) { setting = row.dataset.k; update(); } return; }
    if (row) pickSetting(row.dataset.k);
  });
  $('side').addEventListener('click', e => { if (phone.matches && e.target === $('side')) $('side').classList.remove('listing'); });
  pane.addEventListener('dblclick', e => { const row = e.target.closest('.set'); if (row) change(row.dataset.k, () => 0); });
  // The scale moves with the finger, and the value is what comes under the line.
  let drag = null;
  addEventListener('pointerdown', e => {
    const el = e.target.closest('#scale'), f = frame(selected);
    if (!el || !f || !editTargets().length) return;
    drag = { key: setting, x: e.clientX, from: stepsOf(settingOf(setting), editOf(f)), id: e.pointerId, group: 'drag ' + Date.now(), el };
    el.setPointerCapture(e.pointerId);
    el.classList.add('dragging');
  });
  addEventListener('pointermove', e => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x, s = settingOf(drag.key);
    const v = Math.max(minSteps(s), Math.min(maxSteps(s), drag.from - Math.round(dx / 48)));
    // The scale follows the finger exactly; the value is the tick under the line.
    drag.el.style.setProperty('--d', `${Math.max(-24, Math.min(24, dx + (v - drag.from) * 48))}px`);
    if (v !== drag.last) { drag.last = v; change(drag.key, () => v, drag.group); }
  });
  for (const type of ['pointerup', 'pointercancel']) addEventListener(type, () => {
    if (!drag) return;
    drag.el.classList.remove('dragging');
    drag.el.style.setProperty('--d', '0px');    // settles on the tick
    drag = null;
  });
  addEventListener('resize', placeScale);
  phone.addEventListener('change', () => { mode = 'home'; update(); });

  // A phone's Adjust: swipe up or down on the photo for another setting, as in Snapseed.
  let swipe = null;
  const wrap = $('canvasWrap');
  wrap.addEventListener('pointerdown', e => {
    if (!phone.matches || mode !== 'edit' || picking || view.z > 1) return;
    swipe = { id: e.pointerId, y: e.clientY, from: shownSettings().findIndex(s => s.key === setting), on: false };
  });
  wrap.addEventListener('pointermove', e => {
    if (!swipe || e.pointerId !== swipe.id) return;
    const dy = e.clientY - swipe.y;
    if (!swipe.on && Math.abs(dy) < 12) return;
    swipe.on = true;
    $('side').classList.add('listing');
    const list = shownSettings(), i = Math.max(0, Math.min(list.length - 1, swipe.from + Math.round(dy / 32)));
    if (list[i].key !== setting) { setting = list[i].key; update(); }
  });
  for (const type of ['pointerup', 'pointercancel']) wrap.addEventListener(type, () => { if (swipe?.on) $('side').classList.remove('listing'); swipe = null; });
  $('setName').onclick = () => $('side').classList.toggle('listing');
}

// ---------------------------------------------------------------- export

let scope = 'frame', exportSize = 0;
const formats = new Set(['jpeg']);
let ready = null;                   // { key, id, name, url }: what a tap on the button downloads
let preparing = null, prepareTimer = null;

function exportList() { return (scope === 'roll' ? allFrames() : selectedFrames()).filter(isScanned); }

/** Everything that decides what comes out of an export. */
function exportKey(list) {
  const scans = allFrames().filter(isScanned);
  return JSON.stringify([list.map(f => [f.number, editOf(f), rotationOf(f)]), [...formats], exportSize, S.roll.film, S.roll.name,
    S.roll.filmBase, S.roll.baseSource, scans.map(f => f.sourceVersion)]);
}

function updateExport() {
  const list = exportList(), b = $('export'), n = selectedFrames().length;
  b.hidden = paneShown() !== 'export';
  $('scope').firstElementChild.textContent = n > 1 ? `${n} frames` : 'This frame';
  setSeg($('scope'), scope);
  setSeg($('size'), String(exportSize));
  for (const x of $('formats').children) x.classList.toggle('on', formats.has(x.dataset.v));
  // The download is an ordinary link, so it has to be there before the tap.
  const loaded = allFrames().every(f => !isScanned(f) || cache.get(f.number)?.version === f.sourceVersion);
  const key = paneShown() === 'export' && list.length && loaded ? exportKey(list) : null;
  if (key && key !== ready?.key && key !== preparing) {
    preparing = key;
    clearTimeout(prepareTimer);
    prepareTimer = setTimeout(() => prepare(key, list), 300);
  }
  const ok = key && ready?.key === key;
  if (ok) { b.href = ready.url; b.download = ready.name; } else b.removeAttribute('href');
  $('saveName').textContent = ok ? ready.name : '–';
  $('toPhotos').disabled = !ok || list.length !== 1;
  const going = ok && S.downloads?.[ready.id];
  if (going) setMain(b, ['Downloading', `${Math.min(going[0] + 1, going[1])} / ${going[1]}`], going[0] / going[1]);
  else setMain(b, [!list.length ? 'Nothing scanned yet' : !loaded ? 'Loading the scans' : `Export ${list.length} photo${list.length > 1 ? 's' : ''}`]);
}

async function prepare(key, list) {
  try {
    // The stick renders with the edits it has; make sure the latest ones are there.
    for (const f of list) {
      clearTimeout(pendingPosts.get(f.number));
      const l = local.get(f.number);
      if (l) await post(`/api/frames/${f.number}/edit`, { edit: l.edit, rotation: l.rotation });
    }
    const e = await post('/api/exports', { frames: list.map(f => f.number), formats: [...formats], analysis: rollAnalysis(), maxEdge: exportSize || null });
    ready = { key, ...e };
  } catch (e) {
    toast('Export failed: ' + e.message);
  }
  update();
}

/** Which pane shows: the right column's tab, or on a phone the sheet that is open. */
function paneShown() { return phone.matches ? (mode === 'home' ? null : mode) : tab; }
function setTab(v) { if (phone.matches) setMode(v); else { tab = v; update(); } }
function openPane(v) { setTab(v); }
/** A phone: home, Adjust (edit), or a sheet (tools, scan, export). */
function setMode(m) {
  if (m === 'edit' && mode !== 'edit') adjustStart = new Map(editTargets().map(f => [f.number, editOf(f)]));
  if (m === mode) return;
  // The photo gets more or less room; it glides to its new size instead of jumping (FLIP).
  const c = $('canvas'), from = c.getBoundingClientRect();
  mode = m;
  $('side').classList.remove('listing');
  update();
  const to = c.getBoundingClientRect();
  if (from.width && to.width && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const k = from.width / to.width;
    c.style.transition = 'none';
    c.style.transformOrigin = '0 0';
    c.style.transform = `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(${k})`;
    c.offsetHeight;
    c.style.transition = 'transform .35s cubic-bezier(.2, .8, .2, 1)';
    c.style.transform = '';
    setTimeout(() => { c.style.transition = c.style.transformOrigin = ''; }, 400);
  }
}
function cancelAdjust() {
  for (const [n, e] of adjustStart || []) { const f = frame(n); if (f && JSON.stringify(editOf(f)) !== JSON.stringify(e)) applyEdit(f, { ...e, wb: [...e.wb] }); }
  setMode('home');
}
function exportNow() {
  if (paneShown() !== 'export') return openPane('export');
  if ($('export').href) $('export').click();
}

/** The full-size JPEG as a picture, so touch and hold offers Save to Photos. */
function openPhoto(url) {
  const img = $('photoImg');
  $('photoText').textContent = 'Getting the photo ready…';
  img.hidden = true;
  img.onload = () => { img.hidden = false; $('photoText').textContent = 'Touch and hold the photo, then tap Save to Photos.'; };
  img.onerror = () => { $('photoText').textContent = 'This photo could not be opened.'; };
  img.src = url;
  $('photo').hidden = false;
}

function closePhoto() {
  const img = $('photoImg');
  $('photo').hidden = true;
  img.onload = img.onerror = null;
  img.removeAttribute('src');
}

// ---------------------------------------------------------------- toast

let toastDone = null;
function toast(text, onClose) {
  $('toast').innerHTML = '';
  const span = document.createElement('span');
  span.textContent = text;
  const b = document.createElement('button');
  b.className = 'chip';
  b.textContent = 'OK';
  b.onclick = () => { $('toast').hidden = true; onClose?.(); };
  $('toast').append(span, b);
  $('toast').hidden = false;
  clearTimeout(toastDone);
  if (!onClose) toastDone = setTimeout(() => { $('toast').hidden = true; }, 6000);
}

// ---------------------------------------------------------------- input

function select(n) {
  if (selectMode) {
    if (selection.has(n) && selection.size > 1) {
      selection.delete(n);
      if (selected === n) selected = [...selection][0];
    } else { selection.add(n); selected = n; }
  } else {
    selection = new Set([n]);
    selected = n;
  }
  showNegative = false;
  zoomTo(1);
  update();
}

// ---------------------------------------------------------------- zoom

const view = { z: 1, x: 0, y: 0 };  // how far the photo is enlarged, and moved from the middle
function showZoom() {
  const c = $('canvas'), w = $('canvasWrap');
  // Its edges stay at or outside the edges of the window.
  for (const [k, size, room] of [['x', c.offsetWidth, w.clientWidth], ['y', c.offsetHeight, w.clientHeight]]) {
    const most = Math.max(0, (size * view.z - room) / 2);
    view[k] = Math.max(-most, Math.min(most, view[k]));
  }
  c.style.transform = view.z === 1 ? '' : `translate(${view.x}px, ${view.y}px) scale(${view.z})`;
  w.classList.toggle('zoomed', view.z > 1);
}
/** Zooms to `z`, around a point given from the middle of the window. */
function zoomTo(z, px = 0, py = 0) {
  z = Math.max(1, Math.min(6, z));
  if (z < 1.05) z = 1;
  view.x = px - (px - view.x) * z / view.z;
  view.y = py - (py - view.y) * z / view.z;
  view.z = z;
  showZoom();
}
function zoom(by) { zoomTo(view.z * 1.25 ** by); }

function bindZoom() {
  const wrap = $('canvasWrap'), fingers = new Map();
  const middle = list => [list.reduce((s, p) => s + p.x, 0) / list.length, list.reduce((s, p) => s + p.y, 0) / list.length];
  const apart = ([a, b]) => Math.hypot(a.x - b.x, a.y - b.y);
  wrap.addEventListener('pointerdown', e => {
    if (picking) return;
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    wrap.setPointerCapture(e.pointerId);
  });
  wrap.addEventListener('pointermove', e => {
    if (!fingers.has(e.pointerId) || fingers.size > 2) return;
    const was = [...fingers.values()], [ax, ay] = middle(was), gap = was.length === 2 ? apart(was) : 0;
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const now = [...fingers.values()], [bx, by] = middle(now);
    view.x += bx - ax;
    view.y += by - ay;
    const r = wrap.getBoundingClientRect();
    if (gap) zoomTo(view.z * apart(now) / gap, bx - r.left - r.width / 2, by - r.top - r.height / 2);
    else if (view.z > 1) showZoom();
  });
  for (const type of ['pointerup', 'pointercancel']) addEventListener(type, e => fingers.delete(e.pointerId));
  // Two fingers on the photo are ours, not a scroll.
  wrap.addEventListener('touchmove', e => { if (e.touches.length > 1 || view.z > 1) e.preventDefault(); }, { passive: false });
  addEventListener('resize', showZoom);
}

function rotateBy(degrees) {
  for (const f of editTargets()) {
    setLocal(f, { rotation: (rotationOf(f) + degrees) % 360 });
    makeDisplay(f.number);
    renderFrame(f.number);
  }
  update();
}

// ---------------------------------------------------------------- actions and keys

/** Shows one frame, and only that one, like a tap on it. */
function goTo(n) {
  if (!frame(n)) return;
  selectMode = false;
  select(n);
  const strip = $('strip'), t = strip.querySelector('.thumb.sel').getBoundingClientRect(), s = strip.getBoundingClientRect();
  if (t.left < s.left) strip.scrollLeft += t.left - s.left - 8;
  else if (t.right > s.right) strip.scrollLeft += t.right - s.right + 8;
}

function step(by) {
  const list = allFrames().map(f => f.number);
  goTo(list[list.indexOf(selected) + by]);
}

/** As if the button was tapped: nothing happens while it can't be. */
function press(id) {
  const b = $(id);
  if (!b.disabled && !b.hidden) b.click();
}

function pasteEdit(edit) {
  if (!edit) return;
  for (const f of editTargets()) applyEdit(f, { ...edit, wb: [...edit.wb] });
  update();
}

let copied = null;
// What a key does. Another input (a number pad, a MIDI controller) can call the same: run('next').
const ACTIONS = {
  nudge,
  setting: moveSetting,
  turn: by => nudge(setting, by),                  // the Dial's knob, a click
  press: () => change(setting, () => 0),          // and the knob pressed
  dialView: () => setDialView(!dialView),
  zoom,
  tab: setTab,
  next: () => step(1),
  previous: () => step(-1),
  accept: () => step(1),
  frame: n => goTo(S.frames[n - 1]?.number),
  queue: toggleQueue,
  main: from => act(planned?.main, from === 'dial'),
  second: () => act(planned?.second),
  skip: () => press('skipToggle'),
  scan: () => { if (S.queueRunning) post('/api/queue/pause'); else if (S.frames.some(f => f.phase === 'queued')) post('/api/queue/start'); },
  eject: () => press('eject'),
  export: exportNow,
  reset: () => press('resetEdit'),
  rotateLeft: () => press('rotate'),
  rotateRight: () => { if (!$('rotate').disabled) rotateBy(90); },
  copy: () => { const f = frame(selected); if (f) { copied = editOf(f); toast(`Frame ${f.name} is copied.`); } },
  paste: () => pasteEdit(copied),
  takePrevious: () => { const list = allFrames(), f = list[list.findIndex(x => x.number === selected) - 1]; if (f) pasteEdit(editOf(f)); },
  undo: () => stepBack('undo', 'redo'),
  redo: () => stepBack('redo', 'undo'),
  help: () => { $('keys').hidden = !$('keys').hidden; helpPage = dialView ? 'dial' : 'keys'; updateHelp(); },
  close: closeTop,
};
function run(action, ...args) { ACTIONS[action](...args); }

// Places on the keyboard (event.code), so other languages and Shift don't matter.
const KEYS = {
  ArrowRight: ['next'], ArrowLeft: ['previous'], Enter: ['accept'], Space: ['queue'], KeyX: ['skip'], KeyV: ['takePrevious'],
  BracketLeft: ['rotateLeft'], BracketRight: ['rotateRight'], Backspace: ['reset'], Escape: ['close'], 'Shift+Slash': ['help'],
  'Cmd+Enter': ['scan'], 'Cmd+KeyC': ['copy'], 'Cmd+KeyV': ['paste'], 'Cmd+KeyZ': ['undo'], 'Cmd+Shift+KeyZ': ['redo'],
  'Cmd+KeyE': ['export'], 'Cmd+Shift+KeyE': ['eject'],
  ArrowUp: ['setting', -1], ArrowDown: ['setting', 1], Equal: ['turn', 1], 'Shift+Equal': ['turn', 1], Minus: ['turn', -1],
  NumpadAdd: ['turn', 1], NumpadSubtract: ['turn', -1], Digit0: ['press'], KeyL: ['dialView'], KeyZ: ['zoom', 1], 'Shift+KeyZ': ['zoom', -1],
};
for (let n = 1; n <= 6; n++) KEYS['Digit' + n] = ['frame', n];
// Top row up, the row below down; Shift is five steps at once.
for (const [up, down, key, by] of [['Q', 'A', 'cyan', 1], ['W', 'S', 'magenta', 1], ['E', 'D', 'yellow', 1], ['R', 'F', 'density', 1],
  ['T', 'G', 'contrast', 1], ['Y', 'H', 'black', 1], ['U', 'J', 'white', 1], ['I', 'K', 'saturation', 1]]) {
  KEYS['Key' + up] = ['nudge', key, by];
  KEYS['Key' + down] = ['nudge', key, -by];
  KEYS['Shift+Key' + up] = ['nudge', key, 5 * by];
  KEYS['Shift+Key' + down] = ['nudge', key, -5 * by];
}
const REPEATS = ['zoom', 'nudge', 'setting', 'turn', 'next', 'previous', 'undo', 'redo'];      // while held down

/** Behind a dialog, and before there are pictures, only a few work. */
function allowed(action) {
  const open = document.querySelector('.sheet:not([hidden])');
  return open ? action === 'close' || (action === 'help' && open.id === 'keys') : !$('work').hidden || action === 'help';
}

function onKey(e) {
  if (libraryKeys(e)) return;
  if (e.target.matches('input:not([type=range]):not([type=checkbox]), textarea') || e.isComposing) return;
  if (e.ctrlKey || e.altKey) return;
  const combo = (e.metaKey ? 'Cmd+' : '') + (e.shiftKey ? 'Shift+' : '') + e.code.replace('NumpadEnter', 'Enter');
  const found = e.key === '?' && !e.metaKey ? ['help'] : KEYS[combo];
  if (!found) return;
  const [action, ...args] = found;
  if (!allowed(action)) return;
  e.preventDefault();
  if (!e.repeat || REPEATS.includes(action)) run(action, ...args);
}

/** Escape: the dialog on top closes, or picking stops. */
function closeTop() {
  const open = [...document.querySelectorAll('.sheet:not([hidden])')].pop();
  if (open) ({ keys: () => run('help'), photo: closePhoto, network: () => press('netClose'), more: () => { $('more').hidden = true; } })[open.id]?.();
  else if (picking) { picking = null; update(); }
  else if (phone.matches && mode !== 'home') setMode('home');
}

const OVERVIEW = [
  ['Correct', [['Q', 'A', 'Cyan + / −'], ['W', 'S', 'Magenta + / −'], ['E', 'D', 'Yellow + / −'], ['R', 'F', 'Density + / −'],
    ['T', 'G', 'Contrast + / −'], ['Y', 'H', 'Blacks + / −'], ['U', 'J', 'Whites + / −'], ['I', 'K', 'Saturation + / −'], ['Shift', 'Five steps at once']]],
  ['Frames', [['←', '→', 'Previous, next'], ['1–6', 'Frame of this strip'], ['Return', 'Accept, next frame'], ['Space', 'In or out of the queue'],
    ['X', 'Skip'], ['[', ']', 'Turn left, right'], ['⌘Return', 'Scan, or pause'], ['⌘E', 'Export'], ['⇧⌘E', 'Eject']]],
  ['Edit', [['↑', '↓', 'Pick a setting'], ['+', '−', 'Change it'], ['0', 'Set it to 0'], ['V', 'Same as previous frame'], ['⌘C', '⌘V', 'Copy, paste'],
    ['⌘Z', '⇧⌘Z', 'Undo, redo'], ['⌫', 'Reset the frame'], ['Z', '⇧Z', 'Zoom in, out'], ['L', 'Dial view'], ['Esc', 'Close']]],
];
let helpPage = 'keys';
function updateHelp() {
  setSeg($('helpTab'), helpPage);
  $('keyList').hidden = helpPage !== 'keys';
  $('dialHelp').hidden = helpPage !== 'dial';
  $('dialToggle').textContent = dialView ? 'Back to sliders' : 'Use Dial view';
  const d = S?.dial;
  $('dialPair').hidden = !d || d.connected;
  $('dialPair').disabled = !!d?.pairing;
  $('dialPair').textContent = d?.pairing ? 'Looking for the Dial…' : d?.paired ? 'Pair again' : 'Pair the Dial';
  $('dialText').textContent = d?.error && !d.pairing ? d.error
    : d?.connected ? 'Connected. The iPad doesn’t notice the Dial, so set Auto-Lock to Never while you scan: Settings › Display & Brightness.'
    : d?.paired ? 'Paired, but not connected. Turn the knob to wake it, and check that its switch is on the same channel.'
    : d ? 'Slide the switch under the Dial to a channel you don’t use yet, 1, 2 or 3, then pair.'
    : 'Dial view shows the settings without sliders. Without a Dial the keyboard stands in: ↑ ↓ pick a setting, + and − turn the knob, 0 presses it, and Z and Shift Z zoom.';
}

/** Dial view comes and goes with the Dial. You can still switch by hand in between. */
function updateDial() {
  const on = !!S.dial?.connected;
  if (on !== (localStorage.dial === '1')) {
    localStorage.dial = on ? '1' : '0';
    if (on !== dialView) setDialView(on);
    toast(on ? 'Ulanzi Dial connected. This is Dial view.' : 'Ulanzi Dial disconnected. Back to sliders.');
  }
  updateHelp();
}
function bindKeys() {
  $('keyList').innerHTML = OVERVIEW.map(([title, rows]) => `<div><span class="lb">${title}</span>` + rows.map(r =>
    `<div class="keyrow"><span>${r.slice(0, -1).map(k => `<span>${k}</span>`).join('')}</span><span>${r.at(-1)}</span></div>`).join('') + '</div>').join('');
  $('keysOpen').onclick = $('keysClose').onclick = () => run('help');
  $('helpTab').onclick = e => { const v = e.target.dataset.v; if (v) { helpPage = v; updateHelp(); } };
  $('dialToggle').onclick = $('dialCell').onclick = () => run('dialView');
  $('dialOpen').onclick = () => { $('more').hidden = true; run('help'); helpPage = 'dial'; updateHelp(); };
  $('keys').onclick = e => { if (e.target === $('keys')) run('help'); };
  document.addEventListener('keydown', onKey);
  $('dialPair').onclick = () => post('/api/dial/pair').catch(e => toast(e.message));
  // With two pages open, the Dial works on the one you touched last.
  document.addEventListener('pointerdown', () => { if (S?.dial && S.dial.page !== PAGE) post('/api/dial/here', { page: PAGE }).catch(() => {}); }, true);
}

function bind() {
  buildSettings();
  bindSettings();
  bindZoom();
  bindNetwork();
  bindKeys();
  $('skipWarmup').onclick = () => post('/api/warmup/skip');
  $('retry').onclick = () => post('/api/retry');
  $('reconnect').onclick = () => post(S.scanner.connection === 'failed' ? '/api/retry' : '/api/warmup/skip');
  $('rollName').onchange = () => post('/api/roll', { name: $('rollName').value });
  $('rollName').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('film').onclick = e => { const v = e.target.dataset.v; if (v) { S.roll.film = v; post('/api/roll', { film: v }); renderAll(); update(); } };
  $('undo').onclick = () => run('undo');
  $('redo').onclick = () => run('redo');
  $('moreOpen').onclick = () => { $('more').hidden = false; };
  $('libraryOpen').onclick = openLibrary;
  $('libBack').onclick = libraryBack;
  $('nasRetry').onclick = () => post('/api/nas/retry');
  let swipe = null;
  $('viewer').onpointerdown = e => { swipe = e.clientX; };
  $('viewer').onpointerup = e => {
    const dx = swipe == null ? 0 : e.clientX - swipe;
    swipe = null;
    if (Math.abs(dx) > 40) openViewer(lib.at + (dx < 0 ? 1 : -1));
    else $('viewer').hidden = true;
  };
  $('moreClose').onclick = () => { $('more').hidden = true; };
  $('more').onclick = e => { if (e.target === $('more') || e.target.closest('.menu button')) $('more').hidden = e.target.closest('#dialOpen') ? true : e.target === $('more') || $('more').hidden; };
  $('mainBtn').onclick = () => run('main');
  $('secondBtn').onclick = () => run('second');
  for (const b of document.querySelectorAll('[data-mode]')) b.onclick = () => setMode(b.dataset.mode);
  for (const b of document.querySelectorAll('[data-press]')) b.onclick = () => press(b.dataset.press);
  $('sheetClose').onclick = () => setMode('home');
  $('adjustCancel').onclick = cancelAdjust;
  $('adjustDone').onclick = () => setMode('home');
  $('updateChip').onclick = $('updateBtn').onclick = startUpdate;
  $('newRoll').onclick = () => {
    const scanned = allFrames().filter(isScanned);
    if (scanned.length) {
      const open = scanned.filter(f => f.phase !== 'exported').length;
      const warn = open ? `\n\n${open} ${open === 1 ? 'scan has' : 'scans have'} not been exported yet and will be lost.` : '';
      if (!confirm(`Start a new roll? The scans of this roll are deleted from the stick.${warn}`)) return;
    }
    $('more').hidden = true;
    post('/api/roll/new').then(() => { cache.clear(); local.clear(); history.clear(); selected = null; selection.clear(); });
  };
  $('dpi').onclick = e => { const v = e.target.dataset.v; if (v) post('/api/roll', { settings: { dpi: +v } }); };
  $('ae').onclick = e => { const v = e.target.dataset.v; if (v) post('/api/roll', { settings: { autoExposure: v === '1' } }); };
  $('af').onclick = e => { const v = e.target.dataset.v; if (v) post('/api/roll', { settings: { autofocus: v === '1' } }); };
  $('ms').onclick = e => { const v = e.target.dataset.v; if (v) post('/api/roll', { settings: { multiSample: v === '1' } }); };
  $('skipToggle').onclick = () => {
    const sel = selectedFrames().filter(f => !isScanned(f));
    post('/api/skip', { frames: sel.map(f => f.number), skipped: !sel.every(f => f.skipped) });
  };
  $('eject').onclick = () => post('/api/eject');
  $('shutDown').onclick = () => {
    if (!confirm('Turn the stick off? Wait for its light to go out before you unplug it.')) return;
    post('/api/shutdown').then(() => toast('The stick is turning off.'));
  };
  $('selectMode').onclick = () => {
    selectMode = !selectMode;
    if (!selectMode) selection = new Set(selected != null ? [selected] : []);
    update();
  };
  $('strip').onclick = e => { const t = e.target.closest('.thumb'); if (t) select(+t.dataset.n); };
  $('negative').onclick = () => { showNegative = !showNegative; update(); };
  $('rotate').onclick = () => rotateBy(270);
  $('resetEdit').onclick = () => {
    for (const f of editTargets()) if (isCorrected(editOf(f))) applyEdit(f, { ...DEFAULT_EDIT });
    update();
  };
  $('copyAll').onclick = () => {
    const src = frame(selected);
    if (!src) return;
    const e = editOf(src);
    for (const f of allFrames()) if (f !== src && cache.get(f.number)?.display) applyEdit(f, { ...e });
    toast('This edit now applies to every frame.');
  };
  $('pickBase').onclick = () => { picking = picking === 'base' ? null : 'base'; update(); };
  $('pickGrey').onclick = () => { picking = picking === 'grey' ? null : 'grey'; update(); };
  $('resetBase').onclick = () => post('/api/roll', { filmBase: null, baseSource: 'measured' }).then(renderAll);
  $('canvas').addEventListener('pointerdown', e => {
    if (!picking) return;
    const c = cache.get(selected), f = frame(selected);
    if (!c?.display) return;
    const rect = e.target.getBoundingClientRect();
    const x = Math.min(c.display.w - 1, Math.floor((e.clientX - rect.left) / rect.width * c.display.w));
    const y = Math.min(c.display.h - 1, Math.floor((e.clientY - rect.top) / rect.height * c.display.h));
    const D = conv.sampleDensity(c.display, x, y, Math.max(2, Math.floor(Math.min(c.display.w, c.display.h) / 200)));
    if (picking === 'base') {
      S.roll.filmBase = D; S.roll.baseSource = 'picked';
      post('/api/roll', { filmBase: D, baseSource: 'picked' });
      renderAll();
    } else {
      // Balance this frame so the tapped spot comes out grey; only this frame changes.
      const n = conv.normalized(rollAnalysis(), D, S.roll.film === 'slide');
      const m = (n[0] + n[1] + n[2]) / 3;
      applyEdit(f, { wb: n.map(v => m - v), temp: 0, tint: 0 });
    }
    picking = null;
    update();
  });
  $('tabs').onclick = e => { const v = e.target.closest('button')?.dataset.v; if (v) setTab(v); };
  $('scope').onclick = e => { const v = e.target.dataset.v; if (v) { scope = v; update(); } };
  $('size').onclick = e => { const v = e.target.dataset.v; if (v != null) { exportSize = +v; update(); } };
  $('formats').onclick = e => {
    const v = e.target.dataset.v;
    if (!v) return;
    if (!formats.delete(v)) formats.add(v);
    if (!formats.size) formats.add(v);          // at least one
    update();
  };
  $('toPhotos').onclick = () => openPhoto(`/api/exports/${ready.id}/photo/${exportList()[0].number}`);
  $('photoClose').onclick = closePhoto;
}

bind();
connect();
