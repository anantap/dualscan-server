// Dual Scan on the iPad: watches the stick's state, edits on a copy of each frame,
// and asks the stick for full-size exports.
import * as conv from './converter.js';

const $ = id => document.getElementById(id);
const THUMB_EDGE = 360;
const SLIDERS = [
  ['exposure', 'Exposure', -100, 100, 0],
  ['contrast', 'Contrast', 0, 100, 30],
  ['black', 'Blacks', -50, 50, 0],
  ['white', 'Whites', -50, 50, 0],
  ['temp', 'Temperature', -100, 100, 0],
  ['tint', 'Tint', -100, 100, 0],
  ['saturation', 'Saturation', 0, 200, 100],
];
// Noritsu-style steps: whole numbers, as many as you like up to CMYD_MAX.
const CMYD = [['cyan', 'C', 'Cyan'], ['magenta', 'M', 'Magenta'], ['yellow', 'Y', 'Yellow'], ['density', 'D', 'Density']];
const CMYD_MAX = 30;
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
let exportSize = 0;

// ---------------------------------------------------------------- talking to the stick

async function post(path, body = {}) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  return r.ok ? r.json().catch(() => ({})) : Promise.reject(new Error((await r.json().catch(() => ({}))).error || r.statusText));
}

let events, heard = 0;
function connect() {
  events?.close();
  heard = Date.now();
  events = new EventSource('/api/events');
  events.onmessage = e => { heard = Date.now(); onState(JSON.parse(e.data)); };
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
  if (document.activeElement !== $('rollName')) $('rollName').value = r.name;
  setSeg($('film'), r.film);
  $('statusName').textContent = sc.name || 'No scanner';
  $('statusText').textContent = statusText();
  // Once there are pictures the connecting screen stays away, so its buttons live here.
  const failed = sc.connection === 'failed';
  $('reconnect').hidden = !failed && (sc.connection !== 'warming' || sc.simulated);
  $('reconnect').textContent = failed ? 'Try again' : 'Skip the extra warm-up';
  $('newRoll').disabled = S.queueRunning || S.previewRunning;
  $('shutDown').hidden = !S.canShutDown;
  $('shutDown').disabled = S.queueRunning;

  // Scan card
  const dpi = $('dpi');
  if (dpi.dataset.list !== String(sc.resolutions)) {
    dpi.innerHTML = sc.resolutions.map((v, i, a) => `<button data-v="${v}">${v}${i === a.length - 1 ? ' dpi' : ''}</button>`).join('');
    dpi.dataset.list = String(sc.resolutions);
  }
  setSeg(dpi, String(r.settings.dpi));
  $('ae').checked = r.settings.autoExposure;
  $('af').checked = r.settings.autofocus;
  $('ms').checked = r.settings.multiSample;

  const sel = selectedFrames().filter(f => S.frames.includes(f));
  const canQueue = sel.filter(f => f.phase === 'previewed' && !f.skipped), inQueue = sel.filter(f => f.phase === 'queued');
  const q = $('queueToggle');
  q.textContent = inQueue.length && !canQueue.length ? 'Remove from queue' : canQueue.length > 1 ? `Add ${canQueue.length} to queue` : 'Add to queue';
  q.disabled = !canQueue.length && !inQueue.length;
  const skippable = sel.filter(f => !isScanned(f));
  $('skipToggle').textContent = skippable.length && skippable.every(f => f.skipped) ? 'Unskip' : 'Skip';
  $('skipToggle').disabled = !skippable.length;
  const queued = S.frames.filter(f => f.phase === 'queued').length;
  const st = $('startQueue');
  st.textContent = S.queueRunning ? (S.pauseRequested ? 'Pausing…' : 'Pause after this frame') : queued ? `Scan ${queued} frame${queued > 1 ? 's' : ''}` : 'Scan';
  st.disabled = S.queueRunning ? S.pauseRequested : !queued;
  st.classList.toggle('primary', !S.queueRunning);

  // Edit card
  const targets = editTargets();
  $('editTarget').textContent = targets.length > 1 ? `${targets.length} frames` : selected != null ? `Frame ${String(selected).padStart(2, '0')}` : '';
  const f = frame(selected);
  if (f) {
    const e = editOf(f);
    for (const [k] of SLIDERS) {
      const input = document.querySelector(`#sliders input[data-k="${k}"]`);
      if (input && !input.matches(':active')) { input.value = e[k]; input.nextElementSibling.textContent = Math.round(e[k]); }
    }
  }
  updateCorrection(f);
  $('resetBase').hidden = r.baseSource === 'measured';
  $('pickBase').classList.toggle('on', picking === 'base');
  $('pickGrey').classList.toggle('on', picking === 'grey');
  $('canvasWrap').classList.toggle('picking', !!picking);
  $('pickHint').hidden = !picking;
  $('pickHint').textContent = picking === 'base' ? 'Tap bare, unexposed film' : 'Tap something that should be grey or white';

  // Export card
  const scans = selectedFrames().filter(isScanned);
  $('export').textContent = scans.length > 1 ? `Export ${scans.length} scans` : 'Export scan';
  $('export').disabled = !scans.length || exporting;
  if (!exporting) $('exportRoll').textContent = 'Export whole roll';
  $('exportRoll').disabled = !allFrames().some(isScanned) || exporting;
  setSeg($('size'), String(exportSize));

  // Stage
  $('stageLabel').textContent = f ? f.name : '';
  $('negative').classList.toggle('on', showNegative);
  $('rotate').disabled = !cache.get(selected)?.display;
  $('detail').textContent = f ? detail(f) : '';
  updatePill();
  updateStrip();
  $('eject').disabled = S.queueRunning || S.previewRunning || !sc.holderIn;
  $('selectMode').classList.toggle('on', selectMode);
  $('selectMode').textContent = selectMode ? 'Done' : 'Select';
  scheduleRender();
}

function statusText() {
  const free = S.diskFree != null ? S.diskFree / 1e9 : null;
  const text = statusWords();
  return free != null && free < 10 ? `${text} · ${free.toFixed(1)} GB free` : text;
}

function statusWords() {
  const sc = S.scanner;
  if (sc.connection === 'failed') return 'Scanner problem: ' + (sc.message || '');
  if (sc.connection !== 'ready') return 'Connecting…';
  if (S.previewRunning) return 'Reading the strip';
  if (S.queueRunning && S.active) return `Scanning frame ${String(S.active).padStart(2, '0')}`;
  if (!sc.holderIn) return 'Insert the next strip';
  return 'Ready';
}

function detail(f) {
  if (isScanned(f) && f.fullSize) return `${f.fullSize[0]} × ${f.fullSize[1]} · 16-bit` + (f.focus != null ? ` · focus ${f.focus}` : '');
  if (f.exposure) return `R ${f.exposure[0]} · G ${f.exposure[1]} · B ${f.exposure[2]}`;
  return '';
}

function updatePill() {
  const a = S.active != null ? frame(S.active) : null;
  let text = null, button = null;
  if (S.previewRunning && a) text = `Previewing frame ${a.position} of 6`;
  else if (S.queueRunning && a) {
    const done = S.frames.filter(isScanned).length, left = S.frames.filter(f => f.phase === 'queued').length;
    text = `Frame ${a.name} · ${done + 1} of ${done + left + 1}`;
    button = S.pauseRequested ? 'Pausing…' : 'Pause';
  }
  $('pill').hidden = !text;
  if (!text) return;
  $('pillText').textContent = text;
  $('pillBar').style.width = `${Math.round((a.progress || 0) * 100)}%`;
  $('pillButton').hidden = !button;
  $('pillButton').textContent = button || '';
}

function phaseDots(f) {
  const filled = { empty: 0, previewing: 0, previewed: 1, queued: 2, scanning: 2, scanned: 3, exported: 4 }[f.phase];
  const busy = f.phase === 'previewing' ? 0 : f.phase === 'scanning' ? 2 : -1;
  return `<span class="pd${f.skipped ? ' skip' : ''}">` + [0, 1, 2, 3].map(i => `<i class="${i === busy ? 'b' : i < filled ? 'f' : ''}"></i>`).join('') + '</span>';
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
        `<div class="thumb" data-n="${f.number}"><div class="pic"><canvas></canvas></div><div class="meta"><span>${f.name}</span><span class="dots-slot"></span></div></div>`).join('')).join('');
    strip.dataset.key = key;
    strip.scrollLeft = [...strip.querySelectorAll('.stripsep')].pop().offsetLeft - strip.offsetLeft;   // the strip in the scanner
    renderAll();
  }
  for (const f of allFrames()) {
    const el = strip.querySelector(`.thumb[data-n="${f.number}"]`);
    if (!el) continue;
    el.classList.toggle('sel', f.number === selected);
    el.classList.toggle('multi', f.number !== selected && selection.has(f.number));
    el.classList.toggle('skipped', f.skipped);
    el.classList.toggle('corrected', isCorrected(editOf(f)));
    const dots = phaseDots(f);
    const slot = el.querySelector('.dots-slot');
    if (slot.innerHTML !== dots) slot.innerHTML = dots;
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

/** One value up or down on the selected frames. */
function nudge(key, by) {
  const s = SLIDERS.find(x => x[0] === key);
  const [min, max] = s ? [s[2], s[3]] : [-CMYD_MAX, CMYD_MAX];
  for (const f of editTargets()) {
    const e = editOf(f), v = Math.max(min, Math.min(max, Math.round(e[key]) + by));
    if (v !== e[key]) applyEdit(f, { [key]: v }, 'key ' + key);
  }
  lightUp = key;
  update();
}

const isCorrected = e => Object.keys(DEFAULT_EDIT).some(k => String(e[k]) !== String(DEFAULT_EDIT[k]));
const signed = v => v > 0 ? `+${v}` : v < 0 ? `−${-v}` : '0';

let lightUp = null;                 // the value that just changed
const litTimers = new Map();
function buildCorrection() {
  const item = (k, label) => `<span data-k="${k}">${label}<b></b></span>`;
  $('correction').innerHTML = '<span class="group">' + CMYD.map(([k, s]) => item(k, s)).join('') + '</span><span class="group">' +
    item('contrast', 'Contrast ') + item('black', 'Blacks ') + item('white', 'Whites ') + item('saturation', 'Sat ') + '</span>';
  $('cmyd').innerHTML = CMYD.map(([k, , label]) =>
    `<div class="step4" data-k="${k}"><span>${label}</span><button class="chip small" data-by="-1" aria-label="${label} less">−</button><b></b><button class="chip small" data-by="1" aria-label="${label} more">+</button></div>`).join('');
  $('cmyd').onclick = e => { const by = e.target.dataset.by; if (by) nudge(e.target.parentElement.dataset.k, +by); };
}

function updateCorrection(f) {
  const e = f && cache.get(f.number)?.display ? editOf(f) : null;
  $('correction').hidden = !e;
  for (const b of $('cmyd').querySelectorAll('button')) b.disabled = !e;
  if (!e) return;
  for (const el of $('correction').querySelectorAll('[data-k]')) {
    const k = el.dataset.k;
    el.lastChild.textContent = signed(Math.round(e[k] - DEFAULT_EDIT[k]));
    if (k !== lightUp) continue;
    el.classList.add('lit');
    clearTimeout(litTimers.get(k));
    litTimers.set(k, setTimeout(() => el.classList.remove('lit'), 700));
  }
  lightUp = null;
  for (const el of $('cmyd').children) el.querySelector('b').textContent = signed(e[el.dataset.k]);
}

function buildSliders() {
  $('sliders').innerHTML = SLIDERS.map(([k, label, min, max, def]) =>
    `<label class="slider"><span>${label}</span><input type="range" data-k="${k}" min="${min}" max="${max}" step="1" value="${def}"><span>${def}</span></label>`).join('');
  for (const input of document.querySelectorAll('#sliders input')) {
    input.addEventListener('input', () => {
      const k = input.dataset.k, v = +input.value;
      input.nextElementSibling.textContent = v;
      // With several frames selected, the slider that moved goes to all of them.
      for (const f of editTargets()) applyEdit(f, { [k]: v }, 'slider ' + k);
      lightUp = k;
      updateCorrection(frame(selected));
    });
    // Double-tap the label to reset that slider.
    input.previousElementSibling.addEventListener('dblclick', () => {
      const def = SLIDERS.find(s => s[0] === input.dataset.k)[4];
      input.value = def;
      input.dispatchEvent(new Event('input'));
    });
  }
}

// ---------------------------------------------------------------- export

let exporting = false;
async function exportFrames(list) {
  const formats = [...document.querySelectorAll('#formats input:checked')].map(i => i.value);
  if (!formats.length) return toast('Choose at least one format.');
  // The conversion is shared by the roll, so it needs every scan to come out as it does on screen.
  if (allFrames().some(f => isScanned(f) && cache.get(f.number)?.version !== f.sourceVersion)) {
    return toast('The photos are still loading. Try again in a moment.');
  }
  exporting = true;
  update();
  try {
    // The stick renders with the edits it has; make sure the latest ones are there.
    for (const f of list) {
      clearTimeout(pendingPosts.get(f.number));
      const l = local.get(f.number);
      if (l) await post(`/api/frames/${f.number}/edit`, { edit: l.edit, rotation: l.rotation });
    }
    const e = await post('/api/exports', {
      frames: list.map(f => f.number), formats, analysis: rollAnalysis(), maxEdge: exportSize || null,
    });
    showSave(e, list);
  } catch (e) {
    toast('Export failed: ' + e.message);
  } finally {
    exporting = false;
    update();
  }
}

/** The export window: a plain link that Safari downloads to Files, and the photos to open one by one. */
function showSave(e, list) {
  $('saveTitle').textContent = list.length > 1 ? `${list.length} photos` : 'Photo ' + list[0].name;
  $('saveGo').href = e.url;
  $('saveGo').download = e.name;
  $('saveGo').textContent = e.count > 1 ? 'Download zip' : 'Download';
  $('saveText').textContent = e.count > 1 ? `${e.name}, ${e.count} files. Tap it in Files to unpack it.` : `${e.name} goes to Downloads in Files.`;
  const an = rollAnalysis();
  $('savePhotos').innerHTML = '';
  for (const f of list) {
    const b = document.createElement('button');
    b.setAttribute('aria-label', `Open photo ${f.name}`);
    const c = cache.get(f.number), canvas = document.createElement('canvas');
    if (c?.thumb) drawInto(canvas, c.thumb, f, an, false);
    b.append(canvas);
    b.onclick = () => openPhoto(`/api/exports/${e.id}/photo/${f.number}`);
    $('savePhotos').append(b);
  }
  $('save').hidden = false;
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
  b.className = 'chip small';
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
  update();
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
  next: () => step(1),
  previous: () => step(-1),
  accept: () => step(1),
  frame: n => goTo(S.frames[n - 1]?.number),
  queue: () => press('queueToggle'),
  skip: () => press('skipToggle'),
  scan: () => press('startQueue'),
  eject: () => press('eject'),
  export: () => press('export'),
  reset: () => press('resetEdit'),
  rotateLeft: () => press('rotate'),
  rotateRight: () => { if (!$('rotate').disabled) rotateBy(90); },
  copy: () => { const f = frame(selected); if (f) { copied = editOf(f); toast(`The correction of frame ${f.name} is copied.`); } },
  paste: () => pasteEdit(copied),
  takePrevious: () => { const list = allFrames(), f = list[list.findIndex(x => x.number === selected) - 1]; if (f) pasteEdit(editOf(f)); },
  undo: () => stepBack('undo', 'redo'),
  redo: () => stepBack('redo', 'undo'),
  help: () => { $('keys').hidden = !$('keys').hidden; },
  close: closeTop,
};
function run(action, ...args) { ACTIONS[action](...args); }

// Places on the keyboard (event.code), so other languages and Shift don't matter.
const KEYS = {
  ArrowRight: ['next'], ArrowLeft: ['previous'], Enter: ['accept'], Space: ['queue'], KeyX: ['skip'], KeyV: ['takePrevious'],
  BracketLeft: ['rotateLeft'], BracketRight: ['rotateRight'], Backspace: ['reset'], Escape: ['close'], 'Shift+Slash': ['help'],
  'Cmd+Enter': ['scan'], 'Cmd+KeyC': ['copy'], 'Cmd+KeyV': ['paste'], 'Cmd+KeyZ': ['undo'], 'Cmd+Shift+KeyZ': ['redo'],
  'Cmd+KeyE': ['export'], 'Cmd+Shift+KeyE': ['eject'],
};
for (let n = 1; n <= 6; n++) KEYS['Digit' + n] = ['frame', n];
// Top row up, the row below down; Shift is five steps at once.
for (const [up, down, key, by] of [['Q', 'A', 'cyan', 1], ['W', 'S', 'magenta', 1], ['E', 'D', 'yellow', 1], ['R', 'F', 'density', 1],
  ['T', 'G', 'contrast', 2], ['Y', 'H', 'black', 2], ['U', 'J', 'white', 2], ['I', 'K', 'saturation', 2]]) {
  KEYS['Key' + up] = ['nudge', key, by];
  KEYS['Key' + down] = ['nudge', key, -by];
  KEYS['Shift+Key' + up] = ['nudge', key, 5 * by];
  KEYS['Shift+Key' + down] = ['nudge', key, -5 * by];
}
const REPEATS = ['nudge', 'next', 'previous', 'undo', 'redo'];      // while held down

function onKey(e) {
  if (e.target.matches('input:not([type=range]):not([type=checkbox]), textarea') || e.isComposing) return;
  if (e.ctrlKey || e.altKey) return;
  const combo = (e.metaKey ? 'Cmd+' : '') + (e.shiftKey ? 'Shift+' : '') + e.code.replace('NumpadEnter', 'Enter');
  const found = e.key === '?' && !e.metaKey ? ['help'] : KEYS[combo];
  if (!found) return;
  const [action, ...args] = found;
  const open = document.querySelector('.sheet:not([hidden])');
  // Behind a dialog, and before there are pictures, only these work.
  if (open ? action !== 'close' && !(action === 'help' && open.id === 'keys') : $('work').hidden && action !== 'help') return;
  e.preventDefault();
  if (!e.repeat || REPEATS.includes(action)) run(action, ...args);
}

/** Escape: the dialog on top closes, or picking stops. */
function closeTop() {
  const open = [...document.querySelectorAll('.sheet:not([hidden])')].pop();
  if (open) ({ keys: () => run('help'), save: () => press('saveClose'), photo: closePhoto, network: () => press('netClose') })[open.id]?.();
  else if (picking) { picking = null; update(); }
}

const OVERVIEW = [
  ['Correct', [['Q', 'A', 'Cyan + / −'], ['W', 'S', 'Magenta + / −'], ['E', 'D', 'Yellow + / −'], ['R', 'F', 'Density + / −'],
    ['T', 'G', 'Contrast + / −'], ['Y', 'H', 'Blacks + / −'], ['U', 'J', 'Whites + / −'], ['I', 'K', 'Saturation + / −'], ['⇧', 'Five steps at once']]],
  ['Frames', [['←', '→', 'Previous, next'], ['1–6', 'Frame of this strip'], ['Return', 'Accept, next frame'], ['Space', 'In or out of the queue'],
    ['X', 'Skip'], ['[', ']', 'Rotate left, right'], ['⌘Return', 'Scan, or pause'], ['⌘E', 'Export'], ['⇧⌘E', 'Eject']]],
  ['Edit', [['V', 'Same as previous frame'], ['⌘C', '⌘V', 'Copy, paste'], ['⌘Z', '⇧⌘Z', 'Undo, redo'], ['⌫', 'Reset'], ['?', 'This overview'], ['Esc', 'Close']]],
];
function bindKeys() {
  $('keyList').innerHTML = OVERVIEW.map(([title, rows]) => `<div><div class="cardkey">${title}</div>` + rows.map(r =>
    `<div class="keyrow"><span>${r.slice(0, -1).map(k => `<kbd>${k}</kbd>`).join('')}</span><span>${r.at(-1)}</span></div>`).join('') + '</div>').join('');
  $('keysOpen').onclick = $('keysClose').onclick = () => run('help');
  $('keys').onclick = e => { if (e.target === $('keys')) run('help'); };
  document.addEventListener('keydown', onKey);
}

function bind() {
  buildSliders();
  buildCorrection();
  bindNetwork();
  bindKeys();
  $('skipWarmup').onclick = () => post('/api/warmup/skip');
  $('retry').onclick = () => post('/api/retry');
  $('reconnect').onclick = () => post(S.scanner.connection === 'failed' ? '/api/retry' : '/api/warmup/skip');
  $('rollName').onchange = () => post('/api/roll', { name: $('rollName').value });
  $('rollName').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('film').onclick = e => { const v = e.target.dataset.v; if (v) { S.roll.film = v; post('/api/roll', { film: v }); renderAll(); update(); } };
  $('updateChip').onclick = $('updateBtn').onclick = startUpdate;
  $('newRoll').onclick = () => {
    const scanned = allFrames().filter(isScanned);
    if (scanned.length) {
      const open = scanned.filter(f => f.phase !== 'exported').length;
      const warn = open ? `\n\n${open} ${open === 1 ? 'scan has' : 'scans have'} not been exported yet and will be lost.` : '';
      if (!confirm(`Start a new roll? The scans of this roll are deleted from the stick.${warn}`)) return;
    }
    post('/api/roll/new').then(() => { cache.clear(); local.clear(); history.clear(); selected = null; selection.clear(); });
  };
  $('dpi').onclick = e => { const v = e.target.dataset.v; if (v) post('/api/roll', { settings: { dpi: +v } }); };
  $('ae').onchange = () => post('/api/roll', { settings: { autoExposure: $('ae').checked } });
  $('af').onchange = () => post('/api/roll', { settings: { autofocus: $('af').checked } });
  $('ms').onchange = () => post('/api/roll', { settings: { multiSample: $('ms').checked } });
  $('queueToggle').onclick = () => {
    const sel = selectedFrames().filter(f => S.frames.includes(f));
    const add = sel.some(f => f.phase === 'previewed' && !f.skipped);
    post('/api/queue', { frames: sel.map(f => f.number), on: add });
  };
  $('skipToggle').onclick = () => {
    const sel = selectedFrames().filter(f => !isScanned(f));
    post('/api/skip', { frames: sel.map(f => f.number), skipped: !sel.every(f => f.skipped) });
  };
  $('startQueue').onclick = () => post(S.queueRunning ? '/api/queue/pause' : '/api/queue/start');
  $('pillButton').onclick = () => post('/api/queue/pause');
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
  $('size').onclick = e => { const v = e.target.dataset.v; if (v != null) { exportSize = +v; update(); } };
  $('export').onclick = () => exportFrames(selectedFrames().filter(isScanned));
  $('exportRoll').onclick = () => exportFrames(allFrames().filter(isScanned));
  $('saveClose').onclick = () => { $('save').hidden = true; };
  $('saveGo').onclick = () => { $('saveText').textContent = 'The stick renders while it downloads, so this can take a while. A frame\'s fourth dot fills in once it has been sent.'; };
  $('photoClose').onclick = closePhoto;
}

bind();
connect();
