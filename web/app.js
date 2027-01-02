// ng-pc window: your Harmony remote art, with the 950's live screen in
// its LCD and a debug console beside it. Talks only to the local bridge
// (pc_control.py), which owns the SSH sessions to the remote.
import './vendor/harmony-remote-ng/harmony-remote-ng-card.js';
import { initGitHub, ghEvent } from './github.js';
import { initBackups, backupsEvent, refresh as refreshBackups, mapEvent, mapProgress } from './backups.js';
import { initSetup, setupTab } from './setup.js';

const TOKEN = new URLSearchParams(location.search).get('t') || '';
const W = 240, H = 320, FRAME_MS = 12, MAX_SEGMENTS = 24, MAX_MS = 10000;
const $ = (id) => document.getElementById(id);
const AUTO_SWIPE_POINTER = 7101;
const autoSwipePresets = {
  'round-trip': {pace:740, directions:['left','left','left','left','left','right','right','right','right','right']},
  rapid: {pace:240, directions:['left','left','right','right','left','left','right','right']},
  vertical: {pace:620, directions:['up','down','up','down','up','down']},
};
let autoSwipeRun = null;

const ui = {
  settings: { body: 'gloss', buttons: 'shaded', moving: '2fps', idle: '2s', github: '1m', predict: 'line', trail: 'on' },
  keepAwake: false, inputOn: false,
  status: 'connecting', state: null, frameSeq: 0, screenOn: true,
  link: [], cpu: [], lastFrame: null, destinations: [],
  pred: null,   // the screen shown is a guess: { id, kind: 'map'|'wait'|'drag', label, t0, seq0 }
  mapCounts: null,
};

// ------------------------------------------------------------------ bridge calls
async function post(path, body, contentType = 'application/json') {
  const r = await fetch(path, {
    method: 'POST', headers: { 'Content-Type': contentType, 'X-PCC-Token': TOKEN },
    body: contentType === 'application/json' ? JSON.stringify(body || {}) : body,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

async function get(path) {
  const r = await fetch(`${path}${path.includes('?') ? '&' : '?'}t=${encodeURIComponent(TOKEN)}`);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

// Saved pages use their own cursor. Live frame events keep the return picture fresh.
let offlineIdle;
let saved = false, savedKey = '', savedPixels = null, modeRevision = 0;
let savedBeforeRemap = false, hadCacheBeforeRemap = false;
let remapLoopComplete = false, pendingMapEnd = null;
let browseQueue = Promise.resolve();
let activeQueue = Promise.resolve(), activePreview = null, activeNumber = 0, connectionRevision = 0;
const previewSession = Math.random().toString(36).slice(2);
let lcd = null, neighborPage = null, savedFollowing = false, savedTouched = false;
let swipeHistory = [], verifiedRight = new Map(), settingsParents = new Map();
const swipeCache = new Map();
let swipeMapTheme = null;
let swipeMapRevision = 0;
let swipeTiming = null;
// A preview contains names only. Paint locally and keep it separate from live frames.
let commandList = null, listFrame = 0, wheelSettle = 0;
const rowPitch = 53, listTop = 38, listBottom = 306;

function updateShotButtons() {
  const hasFrame = !ui.mapCounts?.running && !!(saved ? savedPixels : ui.lastFrame);
  $('b-shot').disabled = !hasFrame;
  $('b-copy').disabled = !hasFrame || !screenCanvas;
  updateAutoSwipeControls();
}

function stopListMotion() {
  if (listFrame) cancelAnimationFrame(listFrame);
  clearTimeout(wheelSettle);
  listFrame = wheelSettle = 0;
}

function paintOffset(offset) {
  commandList.offset = offset;
  savedPixels = commandPicture(commandList);
  if (screenCanvas) drawFrame(savedPixels);
}

function settleList(speed = 0) {
  stopListMotion();
  const { offset, limit } = commandList;
  const target = Math.max(0, Math.min(limit, Math.round((offset + speed * 325) / rowPitch) * rowPitch));
  const distance = target - offset;
  if (!distance) return;
  const duration = speed ? Math.max(150, Math.min(1000, 3 * Math.abs(distance / speed))) : 150;
  const start = performance.now();
  function tick(now) {
    if (!saved || !commandList) return;
    const progress = Math.min(1, Math.max(0, (now - start) / duration));
    paintOffset(offset + distance * (1 - (1 - progress) ** 3));
    if (progress < 1) listFrame = requestAnimationFrame(tick);
  }
  listFrame = requestAnimationFrame(tick);
}

// FAA1 stores 95 proportional glyphs followed by their 8-bit coverage masks.
function lcdFont(encoded, colour) {
  const bytes = Uint8Array.from(atob(encoded), ch => ch.charCodeAt(0));
  if (bytes.length < 675 || String.fromCharCode(...bytes.slice(0, 4)) !== 'FAA1') return null;
  const glyphs = [];
  for (let i = 10; i < 675; i += 7) {
    const [width, height, x, y, advance, lo, hi] = bytes.slice(i, i + 7);
    let at = 675 + lo + 256 * hi;
    if (at + width * height > bytes.length) return null;
    const tile = document.createElement('canvas');
    tile.width = width; tile.height = height;
    if (width && height) {
      const ctx = tile.getContext('2d');
      const mask = ctx.createImageData(width, height);
      for (let p = 0; p < mask.data.length; p += 4) {
        mask.data.set(colour, p);
        mask.data[p + 3] = bytes[at++];
      }
      ctx.putImageData(mask, 0, 0);
    }
    glyphs.push({ tile, x: x << 24 >> 24, y: y << 24 >> 24, advance });
  }
  return { glyphs, height: bytes[4] };
}

async function prepareCommands(page) {
  const art = page.art;
  page.iconImages = new Map();
  await Promise.all(Object.entries(page.icons || {}).map(async ([label, png]) => {
    const icon = new Image();
    icon.src = 'data:image/png;base64,' + png;
    try {
      await icon.decode();
      page.iconImages.set(label, icon);
    } catch { /* Use the full label width if the local PNG is unavailable. */ }
  }));
  if (!art?.body) return;
  page.body = lcdFont(art.body, [245,245,255]);
  page.heading = lcdFont(art.heading, [255,255,255]);
  const wall = new Image();
  wall.src = 'data:image/png;base64,' + art.wall;
  try { await wall.decode(); page.wall = wall; } catch { /* solid background */ }
  if (art.frame) {
    const frame = document.createElement('canvas');
    frame.width = W; frame.height = H;
    const bytes = Uint8Array.from(atob(art.frame), ch => ch.charCodeAt(0));
    frame.getContext('2d').putImageData(toRgba(new Uint16Array(bytes.buffer)), 0, 0);
    page.frame = frame;
  }
}

function lcdText(g, font, text, x, centre, maxWidth) {
  const chars = Array.from(text, ch => font?.glyphs[ch.charCodeAt(0) - 32]);
  if (!font || !chars.every(Boolean)) {
    g.fillText(text, x, centre, maxWidth);
    return;
  }
  let width = chars.reduce((sum, ch) => sum + ch.advance, 0);
  if (width > maxWidth) {
    const dot = font.glyphs[14];
    while (chars.length && width + 3 * dot.advance > maxWidth) width -= chars.pop().advance;
    chars.push(dot, dot, dot);
    width += 3 * dot.advance;
  }
  if (g.textAlign === 'center') x -= Math.floor(width / 2);
  const top = Math.floor(centre - font.height / 2);
  for (const ch of chars) {
    if (ch.tile.width && ch.tile.height) g.drawImage(ch.tile, x + ch.x, top + ch.y);
    x += ch.advance;
  }
}

function commandPicture({ name, labels, offset, limit, wall, frame, body, heading, iconImages }) {
  const c = document.createElement('canvas');
  c.width = W; c.height = H;
  const g = c.getContext('2d');
  g.fillStyle = '#080c18';
  g.fillRect(0, 0, W, H);
  if (wall) g.drawImage(wall, 0, 0, W, H);
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  g.fillStyle = '#fff';
  g.font = 'bold 17px Segoe UI';
  if (frame) {
    g.drawImage(frame, 0, 0, W, listTop, 0, 0, W, listTop);
    g.drawImage(frame, 0, listBottom, W, 14, 0, listBottom, W, 14);
  } else {
    g.fillStyle = '#10142b';
    g.fillRect(0, 0, W, 36);
    g.fillStyle = '#fff';
    lcdText(g, heading, name, 120, 15, 216);
    g.fillStyle = '#51e6ff';
    g.fillRect(111, 27, 18, 4);
    g.beginPath(); g.moveTo(111, 318); g.lineTo(120, 309); g.lineTo(129, 318);
    g.strokeStyle = '#51e6ff'; g.lineWidth = 2; g.stroke();
  }
  g.save();
  g.beginPath();
  g.rect(0, listTop, W, listBottom - listTop);
  g.clip();
  g.textAlign = 'left';
  g.font = '18px Segoe UI';
  labels.forEach((label, i) => {
    const y = listTop + rowPitch * i - Math.round(offset);
    if (y + 47 <= listTop || y >= listBottom) return;
    g.fillStyle = '#101831';
    g.fillRect(8, y, 220, 47);
    g.fillStyle = '#393459';
    g.fillRect(12, y + 48, 212, 1);
    // The saved first five rows include the handset's own icons and lettering.
    if (frame && i < 5) {
      g.drawImage(frame, 8, listTop + i * rowPitch, 220, 47, 8, y, 220, 47);
    } else {
      g.fillStyle = '#f5f5ff';
      const icon = iconImages?.get(label);
      if (icon) g.drawImage(icon, 16, y + 12, 22, 22);
      const textX = icon ? 44 : 18;
      lcdText(g, body, label, textX, y + 23.5, 220 - textX);
    }
  });
  g.restore();
  if (!labels.length) g.fillText('No screen buttons', 120, 150);
  if (limit) {
    const height = listBottom - listTop;
    const thumb = Math.round(height * height / (height + limit));
    const top = listTop + Math.round((height - thumb) * Math.max(0, Math.min(1, offset / limit)));
    g.fillStyle = '#8586b5';
    g.fillRect(237, listTop, 2, height);
    g.fillStyle = '#c6cce8';
    g.fillRect(237, top, 2, thumb);
  }
  const data = g.getImageData(0, 0, W, H).data;
  const pixels = new Uint16Array(W * H);
  for (let i = 0, j = 0; i < pixels.length; i++, j += 4) {
    pixels[i] = ((data[j] >> 3) << 11) | ((data[j + 1] >> 2) << 5) | (data[j + 2] >> 3);
  }
  return pixels;
}

function browseSaved(action) {
  const revision = modeRevision;
  const live = action && savedFollowing ? lcd : null;
  if (action) {
    savedTouched = true;
    savedFollowing = false;
  }
  browseQueue = browseQueue.then(async () => {
    if (!saved || revision !== modeRevision) return;
    // A previous frame may have scheduled an idle tick while this input was queued.
    clearTimeout(offlineIdle);
    if (action && !savedKey && action.kind !== 'go') {
      throw Error('No cached screen here. Choose a mapped destination.');
    }
    const response = await fetch('/api/map/browse', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PCC-Token': TOKEN },
      body: JSON.stringify({ src: live?.page || savedKey, action, live_content: live?.content }),
    });
    if (!response.ok) {
      if (response.status !== 404) throw Error((await response.json()).error || 'Preview unavailable');
      if (!action && saved && revision === modeRevision) {
        changeView(false);
        $('pred-text').textContent = 'Safe · Watch live · Use Remap to cache screens';
        return;
      }
      if (action?.kind === 'path') throw Error('No further cached page in this direction');
      if (action?.kind === 'tap' && savedKey.includes('|activities/')) {
        throw Error('This activity’s command page isn’t cached');
      }
      throw Error(action ? 'This move hasn’t been mapped yet' : 'No cache yet. Use Remap or a local 950 backup.');
    }
    const preview = response.headers.get('Content-Type')?.startsWith('application/json')
      ? await response.json() : null;
    if (preview) await prepareCommands(preview);
    const pixels = preview ? commandPicture(preview) : new Uint16Array(await response.arrayBuffer());
    if (!saved || revision !== modeRevision || (!action && savedFollowing)) return;
    savedKey = decodeURIComponent(response.headers.get('X-Page'));
    stopListMotion();
    commandList = preview;
    savedPixels = pixels;
    if (screenCanvas) drawFrame(pixels);
    const grid = savedKey.match(/\/grid(\d+)\//);
    const offset = savedKey.match(/\/list(\d+)/)?.[1];
    const label = decodeURIComponent(response.headers.get('X-Label'));
    clearTimeout(offlineIdle);
    if (savedKey.includes('|sim/')) {
      $('pred-text').textContent = 'Cached · ' + label + (ui.mapCounts?.offline?.stale ? ' · needs refresh' : '');
      if (response.headers.get('X-Idle') === '1') offlineIdle = setTimeout(() => {
        if (saved && revision === modeRevision) browseSaved({kind:'idle'});
      },180);
      return;
    }
    if (preview) {
      $('pred-text').textContent = 'Cached · ' + label;
      return;
    }
    $('pred-text').textContent = 'Cached · ' + label + (grid ? ' · Page ' + (Number(grid[1]) + 1) : '') + (Number(offset) ? ' · ' + offset + ' px' : '');
  }).catch((e) => {
    if (saved && revision === modeRevision) {
      if (live && (lcd?.page !== live.page || lcd?.content !== live.content)) {
        savedFollowing = !!lcd?.page;
        followSavedLCD();
      }
      $('pred-text').textContent = 'Cached · ' + e.message;
      log('error', 'Navigate cached UI · ' + e.message);
    }
  });
}

function followSavedLCD() {
  if (!saved || !savedFollowing || !lcd?.page || lcd.seq !== ui.frameSeq || !ui.lastFrame) return false;
  savedKey = lcd.page;
  savedPixels = ui.lastFrame;
  commandList = null;
  $('pred-text').textContent = 'Safe · ' + (ui.activity?.name || 'Following handset');
  if (screenCanvas) drawFrame(savedPixels);
  updateShotButtons();
  return true;
}

function showActivity(activity) {
  ui.activity = activity;
  if (ui.state) ui.state = {...ui.state, lcd_activity: activity};
  if (savedFollowing) followSavedLCD();
  if (ui.state) showState(ui.state);
}

function hasCache(map) {
  return !!(map?.offline?.ready || map?.theme_pages || (!map?.theme && map?.pages));
}

function changeView(local) {
  stopAutoSwipe();
  const mapping = !!ui.mapCounts?.running;
  clearTimeout(offlineIdle);
  clearTimeout(wheelTimer);
  wheelPending = wheelTimer = wheelNext = 0;
  modeRevision++;
  finishSwipeTiming('view changed');
  activePreview = null;
  swipeHistory = [];
  verifiedRight.clear();
  settingsParents.clear();
  swipeCache.clear();
  swipeMapTheme = null;
  neighborPage = null;
  saved = local && !mapping;
  savedTouched = false;
  savedFollowing = saved && !!lcd?.page;
  savedKey = '';
  stopListMotion();
  commandList = null;
  savedPixels = null;
  clearTimeout(startPred.safety);
  ui.pred = null;
  dragImg = null;
  clearTrail();
  kbDown.clear();
  $('saved-view').hidden = ui.inputOn || ui.inputReady === false || mapping;
  $('pred-line').classList.toggle('local', !ui.inputOn);
  $('pred-line').classList.toggle('saved', saved);
  $('b-wake').disabled = mapping || !ui.inputOn;
  $('sw-awake').disabled = mapping || !ui.inputOn;

  updateShotButtons();
  $('b-refresh').disabled = mapping || saved;
  $('b-go').disabled = mapping || (!ui.inputOn && !saved);
  const frameTitle = $('m-frame').previousElementSibling;
  if (frameTitle) frameTitle.textContent = saved ? 'Last live frame' : 'Last frame';
  $('saved-view').textContent = saved ? 'Watch live' : 'Navigate cached UI';
  if (!saved && ui.mapCounts && !hasCache(ui.mapCounts)) $('saved-view').textContent = 'Try local backup';
  $('saved-view').title = saved ? 'Watch the live LCD in Safe mode' : 'Explore cached screens or load a local 950 backup in Safe mode';
  $('pred-text').textContent = mapping ? 'Mapping in progress' : saved ? 'Cached · Loading…' : ui.inputOn ? 'Live' : 'Safe · Watch live';
  if (!saved && !ui.inputOn && !hasCache(ui.mapCounts) && !ui.mapCounts?.running) {
    $('pred-remap').hidden = false;
  }
  showPredMark();
  setScreenOn(ui.screenOn);
  if (screenCanvas) {
    screenCanvas.getContext('2d').clearRect(0, 0, W, H);
    if (!saved && ui.lastFrame) drawFrame(ui.lastFrame);
  }
  if (ui.state) showState(ui.state);
  else if (!saved) $('view-now').textContent = '';
  if (saved) {
    if (!followSavedLCD() && !savedFollowing) browseSaved(null);
  } else {
    if (badge) badge.textContent = '';
    frameAge();
    primeSwipePages();
  }
}

function updateMap(st, snapshot = false) {
  const prior = ui.mapCounts;
  if (!snapshot && st.input_epoch < (pendingMapEnd?.input_epoch ?? prior?.input_epoch)) return;
  if (!st.running && prior?.running && !remapLoopComplete) {
    pendingMapEnd = st;
    return;
  }
  pendingMapEnd = null;
  const started = st.running && !prior?.running;
  if (started) {
    remapLoopComplete = false;
    savedBeforeRemap = saved;
    hadCacheBeforeRemap = hasCache(prior);
  }
  ui.mapCounts = st;
  ui.inputEpoch = Math.max(ui.inputEpoch ?? 0, st.input_epoch);
  mapEvent(st);
  $('sw-input').disabled = ui.switching || !ui.inputReady || st.running;
  if (started || (prior?.running && !st.running)) {
    changeView(!ui.inputOn && hasCache(st) && (savedBeforeRemap || !hadCacheBeforeRemap));
  } else if (!st.running && !ui.inputOn && ui.inputReady && hasCache(prior) !== hasCache(st)) {
    changeView(hasCache(st));
  }
  if (st.offline?.stale && saved) $('pred-text').textContent = 'Cached · ' + st.offline.stale;
}

function completeRemapLoop() {
  remapLoopComplete = true;
  if (pendingMapEnd) updateMap(pendingMapEnd, true);
}

function act(action, contact = null) {
  if (ui.mapCounts?.running) return;
  if (!ui.inputOn) {
    clearTimeout(offlineIdle);
    if (saved && savedKey.includes('|sim/')) { browseSaved(action); return; }
    if (saved && commandList && action.kind === 'key' && [103, 108].includes(action.code)) {
      stopListMotion();
      paintOffset(Math.max(0, Math.min(commandList.limit, commandList.offset + (action.code === 108 ? rowPitch : -rowPitch))));
      return;
    }
    if (saved && commandList && action.kind === 'tap' && action.y < listBottom) {
      $('pred-text').textContent = 'Cached · Commands are inactive';
      return;
    }
    if (saved && action.kind !== 'wake') browseSaved(action);
    return;
  }
  const revision = modeRevision;
  const connection = connectionRevision;
  const request = { ...action, _epoch: ui.inputEpoch, preview_id: previewSession + '-' + ++activeNumber };
  if (contact && ui.status === 'online') {
    finishSwipeTiming('superseded');
    const first = action.points[0], last = action.points.at(-1);
    const dx = last[0] - first[0], dy = last[1] - first[1];
    const direction = Math.abs(dx) > Math.abs(dy) ? (dx < 0 ? 'left' : 'right') : (dy < 0 ? 'up' : 'down');
    const timing = swipeTiming = { ...contact, id: request.preview_id, kind: action.fling ? 'fling' : 'drag',
      source: lcd?.page, direction, previewUpdates: 0 };
    timing.timeout = setTimeout(() => {
      if (swipeTiming === timing) finishSwipeTiming('timed out');
    }, 12000);
  } else {
    finishSwipeTiming('superseded');
  }
  if (ui.status === 'online' && action.kind !== 'wake') previewAction(request);
  activeQueue = activeQueue.then(async () => {
    if (connection !== connectionRevision || revision !== modeRevision || !ui.inputOn || ui.mapCounts?.running) return;
    try {
      await post('/api/act', request);
    } catch (e) {
      if (swipeTiming?.id === request.preview_id) finishSwipeTiming('dispatch failed');
      if (revision === modeRevision && activePreview?.id === request.preview_id) finishActive({cancelled: true});
      log('warn', e.message);
    }
  });
}

function setSetting(key, value) {
  post('/api/settings', { [key]: value }).catch((e) => log('error', e.message));
}

// ------------------------------------------------------------------ the remote card
// Card controls -> 950 key codes (same names as 950ui.py).
const KEYMAP = {
  ev0: ['Power', 116], ev1: ['Menu', 139], ev2: ['Rewind', 168], ev3: ['Play', 207], ev4: ['Pause', 119],
  ev5: ['Fast forward', 159], ev6: ['Record', 167], ev7: ['Stop', 128],
  ev8: ['Volume +', 115], ev9: ['Volume −', 114], ev10: ['Channel +', 402], ev11: ['Channel −', 403],
  ev13: ['Activities', 364], ev14: ['Devices', 102], ev15: ['Mute', 113], 'back-b': ['Exit', 174],
  'dvr-b': ['DVR', 389], 'guide-b': ['Guide', 395], 'info-b': ['Info', 358],
  'red-b': ['Red', 398], 'green-b': ['Green', 399], 'yellow-b': ['Yellow', 400], 'blue-b': ['Blue', 401],
  'light-front-btn': ['Light 1', 148], 'light-back-btn': ['Light 2', 149], 'blind-btn': ['Plug 1', 202],
  plug: ['Plug 2', 203], ev28: ['Rocker up', 78], ev29: ['Rocker down', 74],
};
const NOT_ON_950 = /^ev(1[6-9]|2[0-7])$/; // the number pad: the 950 has none

let card = null, screenCanvas = null, trailCanvas = null, overlay = null, badge = null, mark = null;

function keyIdOf(el) {
  if (!el) return null;
  if (el.dataset && el.dataset.evId) return el.dataset.evId;
  if (el.id && KEYMAP[el.id]) return el.id;
  if (el.classList && el.classList.contains('rb-placeholder') && el.innerHTML.includes('plug')) return 'plug';
  return null;
}

async function waitFor(fn, ms) {
  const end = performance.now() + ms;
  for (;;) {
    const v = fn();
    if (v) return v;
    if (performance.now() > end) return null;
    await new Promise((r) => requestAnimationFrame(r));
  }
}

let glossCss = null;
async function buildCard() {
  const host = $('remote');
  host.dataset.body = ui.settings.body;
  const c = document.createElement('harmony-remote-ng-card');
  c.setConfig({ demo: true, demo_activity: 'SHIELD TV', button_style: ui.settings.buttons });
  host.replaceChildren(c);
  card = c;
  const root = await waitFor(() => c.shadowRoot && c.shadowRoot.querySelector('.rm .screen') && c.shadowRoot, 4000);
  if (!root || card !== c) return;

  // Body: the card always carries the Gloss shell CSS after a marker; Flat drops it.
  for (const el of root.querySelectorAll('style')) {
    const i = el.textContent.indexOf('/* Gloss shell');
    if (i >= 0) {
      glossCss = glossCss || el.textContent;
      if (ui.settings.body === 'flat') el.textContent = el.textContent.slice(0, i);
    }
  }
  const wordmark = root.querySelector('.remote-wordmark');
  if (wordmark) {
    const logo = new Image();
    logo.alt = 'ng·pc';
    logo.src = 'ng-pc.png';
    logo.height = 18;
    logo.style.verticalAlign = 'middle';
    wordmark.replaceChildren(logo);
  }
  const st = document.createElement('style');
  st.textContent = `
    .rm-wrap { min-height: 0 !important; background: transparent !important; }
    .rm { --remote-scale: 1 !important; }
    .remote-wordmark { text-align: right; padding-right: 6px; }
    :host { background: transparent !important; }
    .screen { padding: 0 !important; background: #000 !important; border-color: #000 !important; overflow: hidden; }
    .pc950 { position: relative; width: 100%; aspect-ratio: 3 / 4; touch-action: none; cursor: crosshair; user-select: none; }
    .pc950 canvas { position: absolute; inset: 0; width: 100%; height: 100%; }
    .pc950 .off { position: absolute; inset: 0; display: none; align-items: center; justify-content: center; text-align: center;
                  background: #000; color: #8a8f9c; font: 600 11px/1.4 "Segoe UI", sans-serif; padding: 20px; }
    .pc950.is-off .off { display: flex; }
    .pc950.mapping { cursor: default; }
    .pc950.mapping .off { display: none; }
    .map-loader { position: absolute; inset: 0; z-index: 1; display: flex; flex-direction: column;
                  align-items: center; justify-content: center; gap: 15px; overflow: hidden;
                  background: #0d0d0d;
                  color: #e8f5f6; font: 600 12px/1.4 "Segoe UI", sans-serif; }
    .map-loader[hidden] { display: none; }
    .map-wordmark { --map-unit: calc(1em / 64); display: flex; align-items: center; justify-content: center;
                    color: #fff; letter-spacing: -.03125em;
                    font: 900 40px/1.15 "Arial Black", "Arial Bold", Gadget, sans-serif; }
    .map-ng { transform-origin: right center; animation: map-struggle-left 4.4s ease-in-out infinite; }
    .map-pc { transform-origin: left center; animation: map-struggle-right 4.4s ease-in-out infinite; }
    .map-dot { flex: none; width: .375em; height: .375em; margin-inline: .15625em; border-radius: 50%;
               background: radial-gradient(circle at 35% 35%, #ffd25a, #f59b1a);
               transform: translateY(.0625em); transform-origin: bottom center;
               animation: map-ball-bounce 4.4s infinite; }
    @keyframes map-struggle-left {
      0%, 4%   { transform: translateX(0) scale(1, 1); }

      /* Push 1 */
      10%      { transform: translateX(calc(var(--map-unit) * 6)) scale(0.95, 1.04); }
      15%      { transform: translateX(calc(var(--map-unit) * 4)) scale(0.97, 1.02); }

      /* Push 2 */
      21%      { transform: translateX(calc(var(--map-unit) * 11)) scale(0.89, 1.09); }
      25%      { transform: translateX(calc(var(--map-unit) * 9)) scale(0.91, 1.07); }

      /* Max Strain before slip */
      31%      { transform: translateX(calc(var(--map-unit) * 14)) scale(0.83, 1.15); }
      33%      { transform: translateX(calc(var(--map-unit) * 15)) scale(0.80, 1.18); }

      /* Ball pops out -> Letters slam together! */
      35.5%    { transform: translateX(calc(var(--map-unit) * 23)) scale(0.75, 1.24); }

      /* Elastic rebound back to rest before ball returns */
      41%      { transform: translateX(calc(var(--map-unit) * -7)) scale(1.06, 0.95); }
      46%      { transform: translateX(calc(var(--map-unit) * 2)) scale(0.99, 1.01); }
      50%, 100%{ transform: translateX(0) scale(1, 1); }
    }
    @keyframes map-struggle-right {
      0%, 4%   { transform: translateX(0) scale(1, 1); }

      10%      { transform: translateX(calc(var(--map-unit) * -6)) scale(0.95, 1.04); }
      15%      { transform: translateX(calc(var(--map-unit) * -4)) scale(0.97, 1.02); }

      21%      { transform: translateX(calc(var(--map-unit) * -11)) scale(0.89, 1.09); }
      25%      { transform: translateX(calc(var(--map-unit) * -9)) scale(0.91, 1.07); }

      31%      { transform: translateX(calc(var(--map-unit) * -14)) scale(0.83, 1.15); }
      33%      { transform: translateX(calc(var(--map-unit) * -15)) scale(0.80, 1.18); }

      /* Slam together! */
      35.5%    { transform: translateX(calc(var(--map-unit) * -23)) scale(0.75, 1.24); }

      /* Elastic rebound back to rest */
      41%      { transform: translateX(calc(var(--map-unit) * 7)) scale(1.06, 0.95); }
      46%      { transform: translateX(calc(var(--map-unit) * -2)) scale(0.99, 1.01); }
      50%, 100%{ transform: translateX(0) scale(1, 1); }
    }
    @keyframes map-ball-bounce {
      /* Resting & getting pinched */
      0%, 4%   { transform: translateY(calc(var(--map-unit) * 4)) scale(1, 1); border-radius: 50%; animation-timing-function: ease-in-out; }
      10%      { transform: translateY(calc(var(--map-unit) * 6)) scale(0.84, 1.18); border-radius: 50%; animation-timing-function: ease-in-out; }
      15%      { transform: translateY(calc(var(--map-unit) * 5)) scale(0.89, 1.12); border-radius: 50%; animation-timing-function: ease-in-out; }
      21%      { transform: translateY(calc(var(--map-unit) * 8)) scale(0.68, 1.36); border-radius: 50%; animation-timing-function: ease-in-out; }
      25%      { transform: translateY(calc(var(--map-unit) * 7)) scale(0.73, 1.30); border-radius: 50%; animation-timing-function: ease-in-out; }
      33%      {
        transform: translateY(calc(var(--map-unit) * 10)) scale(0.55, 1.50);
        border-radius: 50%;
        /* True quadratic deceleration (no awkward hang at top) */
        animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1);
      }

      /* Peak 0: Continuous smooth turnaround */
      42.5%    {
        transform: translateY(calc(var(--map-unit) * -155)) scale(1, 1);
        border-radius: 50%;
        /* True quadratic acceleration downward */
        animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0);
      }

      /* Impact 1 */
      51.5%    { transform: translateY(calc(var(--map-unit) * 4)) scale(0.98, 1.02); border-radius: 50%; animation-timing-function: linear; }
      52.4%    {
        transform: translateY(calc(var(--map-unit) * 4)) scale(1.14, 0.86);
        border-radius: 50% 50% 41% 41% / 54% 54% 46% 46%;
        animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1);
      }

      /* Peak 1 (-88px) */
      59.2%    { transform: translateY(calc(var(--map-unit) * -88)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 2 */
      65.6%    { transform: translateY(calc(var(--map-unit) * 4)) scale(0.99, 1.01); border-radius: 50%; animation-timing-function: linear; }
      66.3%    {
        transform: translateY(calc(var(--map-unit) * 4)) scale(1.09, 0.91);
        border-radius: 50% 50% 44% 44% / 52% 52% 48% 48%;
        animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1);
      }

      /* Peak 2 (-48px) */
      71.3%    { transform: translateY(calc(var(--map-unit) * -48)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 3 */
      76%      { transform: translateY(calc(var(--map-unit) * 4)) scale(1, 1); border-radius: 50%; animation-timing-function: linear; }
      76.5%    {
        transform: translateY(calc(var(--map-unit) * 4)) scale(1.05, 0.95);
        border-radius: 50% 50% 47% 47% / 51% 51% 49% 49%;
        animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1);
      }

      /* Peak 3 (-24px) */
      80%      { transform: translateY(calc(var(--map-unit) * -24)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 4 */
      83.4%    { transform: translateY(calc(var(--map-unit) * 4)) scale(1.03, 0.97); border-radius: 50%; animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1); }

      /* Peak 4 (-11px) */
      85.8%    { transform: translateY(calc(var(--map-unit) * -11)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 5 */
      88.1%    { transform: translateY(calc(var(--map-unit) * 4)) scale(1.015, 0.985); border-radius: 50%; animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1); }

      /* Peak 5 (-5px) */
      89.7%    { transform: translateY(calc(var(--map-unit) * -5)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 6 */
      91.2%    { transform: translateY(calc(var(--map-unit) * 4)) scale(1.01, 0.99); border-radius: 50%; animation-timing-function: cubic-bezier(0.33, 1, 0.68, 1); }

      /* Peak 6 (-2px) */
      92.2%    { transform: translateY(calc(var(--map-unit) * -2)) scale(1, 1); border-radius: 50%; animation-timing-function: cubic-bezier(0.32, 0, 0.67, 0); }

      /* Impact 7 & rapid final micro-tap (-0.8px) */
      93.2%    { transform: translateY(calc(var(--map-unit) * 4)) scale(1, 1); border-radius: 50%; animation-timing-function: ease-out; }
      93.8%    { transform: translateY(calc(var(--map-unit) * 3.2)) scale(1, 1); border-radius: 50%; animation-timing-function: ease-in; }

      /* Complete stop */
      94.4%, 100% { transform: translateY(calc(var(--map-unit) * 4)) scale(1, 1); border-radius: 50%; }
    }
    .pc950 .badge { position: absolute; left: 3px; bottom: 3px; padding: 1px 4px; border-radius: 3px; font: 8px/1.3 Consolas, monospace;
                    background: #000a; color: #9fe8b8; pointer-events: none; opacity: .85; }
    .pc950 .badge.stale { color: #ffd27a; }
    .pc950.saved .badge { background: #ffca75; color: #191d25; font: 700 11px/1.4 'Segoe UI', sans-serif; }
    .pc950.saved .mark { box-shadow: inset 0 0 0 2px #ffca75; }
    .nope { cursor: not-allowed !important; }
    /* The card greys out what its demo can't use (home-control placeholders, DVR); here they all work. */
    .rb-placeholder, .rb:disabled { opacity: 1 !important; cursor: pointer !important; }
    #dvr-b { color: inherit !important; opacity: 1 !important; }
    .pressed950 { filter: brightness(1.6) !important; }
    .pc950 .mark { position: absolute; inset: 0; pointer-events: none; }
    .pc950.glow.pred-map .mark { box-shadow: inset 0 0 0 2px #f0a020, inset 0 0 12px #f0a020aa; }
    .pc950.glow.pred-wait .mark { box-shadow: inset 0 0 0 2px #cfd3db, inset 0 0 10px #cfd3db88; }
    .pc950.pred-wait canvas.scr { filter: saturate(.55) brightness(.8); }
  `;
  root.append(st);

  // The LCD becomes the 950's screen.
  const scr = root.querySelector('.screen');
  const wrap = document.createElement('div');
  wrap.className = 'pc950';
  screenCanvas = document.createElement('canvas');
  screenCanvas.width = W; screenCanvas.height = H;
  screenCanvas.className = 'scr';
  trailCanvas = document.createElement('canvas');
  trailCanvas.width = W; trailCanvas.height = H;
  overlay = document.createElement('div');
  overlay.className = 'off';
  overlay.textContent = 'Click here to wake screen';
  badge = document.createElement('div');
  badge.className = 'badge';
  mark = document.createElement('div');
  mark.className = 'mark';
  const loader = document.createElement('div');
  loader.className = 'map-loader';
  loader.hidden = true;
  loader.innerHTML = `<div class="map-wordmark" aria-hidden="true">
    <span class="map-ng">ng</span><span class="map-dot"></span><span class="map-pc">pc</span>
  </div><span>Mapping in progress</span>`;
  loader.querySelector('.map-dot').addEventListener('animationiteration', () => {
    if (card === c && !loader.hidden) completeRemapLoop();
  });
  wrap.append(screenCanvas, trailCanvas, mark, overlay, badge, loader);
  // Hide the card's own LCD contents rather than removing them: its clock
  // and pager timers keep writing to them.
  for (const ch of scr.children) ch.style.display = 'none';
  scr.append(wrap);
  new MutationObserver(() => { if (!scr.contains(wrap)) scr.append(wrap); }).observe(scr, { childList: true });
  if (saved && savedPixels) drawFrame(savedPixels);
  else if (!saved && ui.lastFrame) drawFrame(ui.lastFrame);
  setScreenOn(ui.screenOn);
  showPredMark();
  attachTouch(root, wrap);
  attachKeys(root);
  markKeys();
  fitCard();
  fitWindow();
}

// The remote is drawn with its LCD at the 950's real 240×320 when the window is tall enough,
// and shrinks to fit when it isn't.
function fitCard() {
  if (!card) return;
  const base = ui.settings.body === 'flat' ? 1.24 : 1.36;
  card.style.zoom = base;
  const natural = card.getBoundingClientRect().height / base;
  if (!natural) return;
  const z = Math.min(base, (innerHeight - 20) / natural);
  card.style.zoom = z.toFixed(4);
  $('remote').style.width = `${Math.ceil(card.getBoundingClientRect().width) + 4}px`;
}
addEventListener('resize', () => { clearTimeout(fitCard.t); fitCard.t = setTimeout(fitCard, 80); });

// Edge reopens an app window where it was last time, at its old size, whatever size the
// bridge asks for. So once loaded, the window checks the screen it is on (in that screen's
// own scaling) and shrinks and moves itself to fit inside the usable area.
function fitWindow() {
  if (document.body.matches('.gh-docked, .window-wide')) return;
  const m = 8;
  const aw = screen.availWidth - 2 * m, ah = screen.availHeight - 2 * m;
  const left = (screen.availLeft || 0) + m, top = (screen.availTop || 0) + m;
  // On opening, the window is as wide as the remote plus the console (whose width is capped),
  // so there's no empty strip on the right. Later you can resize it as you like.
  let want = outerWidth;
  const r = $('remote').getBoundingClientRect(), con = document.querySelector('.console');
  if (performance.now() < 4000 && r.width && con) {
    const maxCon = parseFloat(getComputedStyle(con).maxWidth) || 640;
    want = Math.ceil(r.right + 14 + maxCon + 14) + (outerWidth - innerWidth);
  }
  const w = Math.min(want, aw), h = Math.min(outerHeight, ah);
  if (w !== outerWidth || h < outerHeight) resizeTo(w, h);
  const x = Math.min(Math.max(screenX, left), left + aw - w), y = Math.min(Math.max(screenY, top), top + ah - h);
  if (x !== screenX || y !== screenY) moveTo(x, y);
}
fitWindow();
setTimeout(fitWindow, 600);   // again once Edge has finished restoring its placement

function markKeys() {
  if (!card || !card.shadowRoot) return;
  const rm = card.shadowRoot.querySelector('.rm');
  if (!rm) return;
  for (const el of rm.querySelectorAll('[data-ev-id], button')) {
    if (el.closest('.screen')) continue;
    const id = keyIdOf(el);
    if (id && NOT_ON_950.test(id)) { el.classList.add('nope'); el.title = 'Not on the 950'; continue; }
    const k = id && KEYMAP[id];
    if (!k) continue;
    el.title = k[0];
  }
}

function dpadKey(el, ev) {
  // The diamond is one hit circle: the angle picks the direction, the centre is OK.
  const ok = card.shadowRoot.querySelector('circle.okc');
  const r = el.getBoundingClientRect();
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  const dx = ev.clientX - cx, dy = ev.clientY - cy;
  const okR = ok ? ok.getBoundingClientRect().width / 2 : r.width * 0.23;
  if (Math.hypot(dx, dy) <= okR) return ['OK', 352];
  if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? ['Right', 106] : ['Left', 105];
  return dy > 0 ? ['Down', 108] : ['Up', 103];
}

function attachKeys(root) {
  let pressed = null;
  const down = (ev) => {
    if (ev.button !== 0 || ev.composedPath().some((n) => n.classList && n.classList.contains('pc950'))) return;
    const path = ev.composedPath();
    let el = null, id = null;
    for (const n of path) { id = keyIdOf(n); if (id || n === root) { el = n; break; } }
    const isDiamond = path.some((n) => n.dataset && n.dataset.evId === 'ev12') || path.some((n) => n.classList && n.classList.contains('okc'));
    // Swallow every press on the card: its own demo handlers must not run.
    ev.preventDefault(); ev.stopPropagation();
    if (ui.mapCounts?.running) return;
    let key = null;
    if (isDiamond) {
      const hit = root.querySelector('[data-ev-id="ev12"]');
      key = dpadKey(hit, ev); el = hit;
    } else if (id && NOT_ON_950.test(id)) { log('warn', 'The 950 has no number pad'); return; }
    else if (id) key = KEYMAP[id];
    if (!key) return;
    pressed = { key, el, t: performance.now(), revision: modeRevision };
    el.classList.add('pressed950');
  };
  const up = (ev) => {
    ev.stopPropagation();
    if (!pressed) return;
    const { key, el, t, revision } = pressed;
    pressed = null;
    el.classList.remove('pressed950');
    const ms = Math.max(60, Math.min(MAX_MS, Math.round(performance.now() - t)));
    if (revision === modeRevision) sendKey(key, ms);
  };
  root.addEventListener('pointerdown', down, true);
  root.addEventListener('pointerup', up, true);
  root.addEventListener('pointercancel', () => { if (pressed) pressed.el.classList.remove('pressed950'); pressed = null; }, true);
  for (const type of ['click', 'mousedown', 'mouseup', 'touchstart', 'touchend', 'dblclick', 'contextmenu']) {
    root.addEventListener(type, (ev) => {
      if (!ev.composedPath().some((n) => n.classList && n.classList.contains('pc950')) || type === 'contextmenu') {
        ev.stopPropagation(); ev.preventDefault();
      }
    }, true);
  }
}

function sendKey([label, code], ms) {
  act({ kind: 'key', code, ms, label });
}

// ------------------------------------------------------------------ the screen: touch input
function toScreen(ev) {
  const r = screenCanvas.getBoundingClientRect();
  const x = Math.round(((ev.clientX - r.left) / r.width) * W - 0.5);
  const y = Math.round(((ev.clientY - r.top) / r.height) * H - 0.5);
  return [Math.max(0, Math.min(W - 1, x)), Math.max(0, Math.min(H - 1, y))];
}

// Listeners sit on the card's shadow root in the capture phase, so they run
// before (and instead of) the card's own handlers.
function attachTouch(root, el) {
  let pts = null, revision = 0, startOffset = 0, scrolling = false, source = null;
  let lastDrag = null, dragGap = 0, wakeOnly = false;
  let pointerId = null;
  const inside = (ev) => ev.composedPath().includes(el);
  root.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 || !inside(ev) || ui.mapCounts?.running || (!ui.inputOn && !saved)) return;
    if (autoSwipeRun && ev.pointerId !== AUTO_SWIPE_POINTER) stopAutoSwipe();
    pointerId = ev.pointerId;
    ev.preventDefault(); ev.stopPropagation();
    try { el.setPointerCapture(ev.pointerId); } catch { /* synthetic pointer */ }
    const [x, y] = toScreen(ev);
    revision = modeRevision;
    lastDrag = null;
    dragGap = 0;
    source = savedFollowing ? lcd : null;
    pts = [[x, y, performance.now()]];
    scrolling = false;
    wakeOnly = ui.inputOn && !ui.screenOn && ev.pointerId !== AUTO_SWIPE_POINTER;
    if (wakeOnly) return;
    if (saved && commandList) {
      stopListMotion();
      startOffset = commandList.offset;
      clearTrail();
      return;
    }
    clearTrail(); drawTrail(pts);
    if (activePreview) {
      activePreview.interrupted = true;
      const pixels = hasVerifiedSource() ? ui.lastFrame : activePreview.pixels;
      if (pixels) drawFrame(pixels);
    }
    dragStart();
  }, true);
  root.addEventListener('pointermove', (ev) => {
    if (!pts || ev.pointerId !== pointerId || revision !== modeRevision) return;
    ev.stopPropagation();
    if (wakeOnly) return;
    const co = ev.getCoalescedEvents ? ev.getCoalescedEvents() : [];
    for (const e of co.length ? co : [ev]) {
      const [x, y] = toScreen(e);
      const last = pts[pts.length - 1];
      if (x !== last[0] || y !== last[1]) pts.push([x, y, e.timeStamp || performance.now()]);
    }
    if (saved && commandList) {
      const last = pts[pts.length - 1];
      const dy = last[1] - pts[0][1];
      if (Math.abs(dy) >= 8 && Math.abs(dy) > Math.abs(last[0] - pts[0][0])) scrolling = true;
      if (scrolling && commandList.limit) {
        const raw = startOffset - dy;
        const bound = Math.max(0, Math.min(commandList.limit, raw));
        paintOffset(bound + (raw - bound) / 3);
      }
      return;
    }
    drawTrail(pts);
    if (dragMove(pts)) {
      const now = performance.now();
      if (lastDrag !== null) dragGap = Math.max(dragGap, now - lastDrag);
      lastDrag = now;
    }
  }, true);
  const finish = (ev, cancelled) => {
    if (!pts || ev.pointerId !== pointerId) return;
    ev.stopPropagation();
    const tUp = performance.now();
    const p = pts; pts = null;
    if (revision !== modeRevision) return;
    if (wakeOnly) {
      if (!cancelled) act({kind:'wake'});
      return;
    }
    if (source && (source.page !== lcd?.page || source.content !== lcd?.content)) return;
    // A fast swipe can reach its endpoint between the last move and release.
    if (!cancelled) {
      const [x, y] = toScreen(ev);
      const last = p[p.length - 1];
      if (x !== last[0] || y !== last[1]) p.push([x, y, tUp]);
    }
    if (saved && commandList && (scrolling || cancelled)) {
      const last = p[p.length - 1];
      const first = p.find(point => point[2] >= tUp - 60);
      const elapsed = first && last[2] - first[2];
      settleList(!cancelled && elapsed >= 8 ? (first[1] - last[1]) / elapsed : 0);
      return;
    }
    if (cancelled) {
      clearTrail();
      dragEnd();
      reconcileActive();
      paintActiveFrame();
      return;
    }
    sendContact(p, tUp, dragGap, ev.pointerId === AUTO_SWIPE_POINTER ? autoSwipeRun?.id : null);
    if (ui.inputOn) dragEnd();
    setTimeout(clearTrail, 450);
  };
  root.addEventListener('pointerup', (ev) => finish(ev, false), true);
  root.addEventListener('pointercancel', (ev) => finish(ev, true), true);
}

function autoSwipeAvailable() {
  if (!screenCanvas || ui.mapCounts?.running || $('tab-remote').hidden || document.hidden) return false;
  if (!ui.inputOn) return saved && !!savedPixels && !savedKey.endsWith('/gestures');
  return ui.status === 'online' && (!ui.screenOn ||
    ['activities','favorites','activity_commands','numpad','devices','settings'].includes(ui.state?.view));
}

function updateAutoSwipeControls() {
  $('auto-swipe-open').disabled = !!autoSwipeRun || !autoSwipeAvailable();
  $('auto-swipe-stop').hidden = !autoSwipeRun;
  $('auto-swipe-start').disabled = $('auto-swipe-open').disabled;
}

function stopAutoSwipe(reason) {
  const run = autoSwipeRun;
  if (!run) return;
  if (run.cancelContact) run.cancelContact();
  autoSwipeRun = null;
  clearTimeout(run.timer);
  run.resume?.();
  $('auto-swipe-status').textContent = reason || `Stopped after ${run.sent} of ${run.total} swipes`;
  updateAutoSwipeControls();
}

function autoSwipeDelay(run, ms) {
  return new Promise(resolve => {
    run.resume = resolve;
    run.timer = setTimeout(resolve, ms);
  });
}

async function runAutoSwipe(name) {
  const preset = autoSwipePresets[name];
  if (!preset || autoSwipeRun || !autoSwipeAvailable()) return;
  const run = autoSwipeRun = {id:Math.random().toString(36).slice(2), sent:0, total:preset.directions.length};
  $('auto-swipe-menu').hidePopover();
  updateAutoSwipeControls();
  for (const direction of preset.directions) {
    if (autoSwipeRun !== run || !autoSwipeAvailable()) break;
    const canvas = screenCanvas;
    const right = direction === 'right', down = direction === 'down';
    const horizontal = right || direction === 'left';
    const low = 0.17, high = 0.83;
    const start = horizontal ? [right ? low : high, 0.54] : [0.5, down ? low : high];
    const end = horizontal ? [right ? high : low, 0.54] : [0.5, down ? high : low];
    const emit = (type, progress, buttons) => {
      const {left, top, width, height} = canvas.getBoundingClientRect();
      canvas.dispatchEvent(new PointerEvent(type, {
        pointerId:AUTO_SWIPE_POINTER, pointerType:'mouse', button:0, buttons, bubbles:true, composed:true,
        clientX:left + width * (start[0] + (end[0] - start[0]) * progress),
        clientY:top + height * (start[1] + (end[1] - start[1]) * progress),
      }));
    };
    run.cancelContact = () => emit('pointercancel', 0, 0);
    emit('pointerdown', 0, 1);
    for (const progress of [1/3, 2/3, 1]) {
      await autoSwipeDelay(run, 30);
      if (autoSwipeRun !== run || !autoSwipeAvailable() || canvas !== screenCanvas) break;
      emit('pointermove', progress, 1);
    }
    if (autoSwipeRun !== run || !autoSwipeAvailable() || canvas !== screenCanvas) break;
    emit('pointerup', 1, 0);
    run.cancelContact = null;
    run.sent++;
    $('auto-swipe-status').textContent = `Swipe ${run.sent} of ${run.total}`;
    if (run.sent < run.total) await autoSwipeDelay(run, preset.pace - 90);
  }
  if (autoSwipeRun !== run) return;
  if (run.sent !== run.total) { stopAutoSwipe(); return; }
  autoSwipeRun = null;
  $('auto-swipe-status').textContent = `Sent ${run.sent} swipes`;
  updateAutoSwipeControls();
}

// Listen before the shadow card. A sibling overlay may be hit instead of the canvas.
// Only live input needs to pace gestures for the remote.
let wheelTimer = 0, wheelNext = 0, wheelPending = 0;
function canScrollLCD() {
  if (ui.mapCounts?.running) return false;
  if (!ui.inputOn) return saved;
  return ui.screenOn && !['gestures', 'numpad'].includes(ui.state?.view);
}

function wheelGesture(amount, minimum) {
  // Start inside the list and hold the endpoint to avoid a fling.
  // These durations are simulated gesture data, not wall-clock waits.
  const dy = Math.sign(amount) * Math.min(150, Math.max(minimum, Math.round(Math.abs(amount))));
  const y = 160 + Math.round(dy / 2);
  act({ kind: 'path', points: [[120, y], [120, y - dy, 100], [120, y - dy, 75]] });
}

function scrollLCD(ev) {
  if (!screenCanvas || ev.ctrlKey || ev.metaKey || !ev.deltaY) return;
  const box = screenCanvas.getBoundingClientRect();
  if (ev.clientX < box.left || ev.clientX >= box.right ||
      ev.clientY < box.top || ev.clientY >= box.bottom) return;
  // A covering dialog or a different tab owns its own wheel events.
  if (!ev.composedPath().includes($('remote'))) return;
  if (autoSwipeRun) stopAutoSwipe();
  ev.preventDefault();
  ev.stopPropagation();
  if (!canScrollLCD()) return;
  const scale = ev.deltaMode === 1 ? 40 : ev.deltaMode === 2 ? H : 1;
  const delta = ev.deltaY * scale;
  if (saved && commandList) {
    stopListMotion();
    paintOffset(Math.max(0, Math.min(commandList.limit, commandList.offset + delta)));
    wheelSettle = setTimeout(() => settleList(), 100);
    return;
  }
  if (saved) {
    // The offline LCD needs a full row of travel to register a scroll.
    wheelGesture(delta, 40);
    return;
  }
  if (Math.sign(delta) !== Math.sign(wheelPending)) wheelPending = 0;
  wheelPending += delta;
  if (wheelTimer) return;
  const revision = modeRevision;
  const flush = () => {
    wheelTimer = 0;
    const amount = wheelPending;
    wheelPending = 0;
    if (!amount || revision !== modeRevision || document.hidden) return;
    if (!canScrollLCD()) return;
    wheelGesture(amount, 108);
    wheelNext = performance.now() + 340;
  };
  wheelTimer = setTimeout(flush, Math.max(24, wheelNext - performance.now()));
}
window.addEventListener('wheel', scrollLCD, { passive: false, capture: true });

// Turn a mouse contact into one complete gesture for the helper: a tap (with
// its real duration, so a long press stays a long press) or a path of at most
// 24 timed segments that keeps the drag's speed, including the final 60 ms
// the remote uses for fling velocity, and any pause before you let go.
function sendContact(pts, tUp, dragGap = 0, autoRun = null) {
  const [sx, sy, t0] = pts[0];
  const dur = Math.round(tUp - t0);
  let far = 0;
  for (const [x, y] of pts) far = Math.max(far, Math.hypot(x - sx, y - sy));
  if (far < 5) {
    act({ kind: 'tap', x: sx, y: sy, ms: Math.max(20, Math.min(MAX_MS, dur)) });
    return 'tap';
  }
  const seq = pts.slice();
  if (tUp - seq[seq.length - 1][2] > 24) { // held still before lifting
    const l = seq[seq.length - 1];
    seq.push([l[0], l[1], tUp]);
  }
  if (seq[1] && seq[1][2] - t0 > 60) { // held still before moving
    seq.splice(1, 0, [sx, sy, seq[1][2] - 12]);
  }
  const compact = shouldShortenSwipe(pts, dur);
  const keep = simplify(seq, compact ? 8 : MAX_SEGMENTS);
  const points = [[keep[0][0], keep[0][1]]];
  let prevT = t0 + FRAME_MS, total = FRAME_MS;
  for (let i = 1; i < keep.length; i++) {
    let ms = Math.max(0, Math.round(keep[i][2] - prevT));
    if (total + ms > MAX_MS) ms = Math.max(0, MAX_MS - total);
    total += ms;
    prevT = keep[i][2];
    points.push([keep[i][0], keep[i][1], ms]);
  }
  const a = keep[keep.length - 2], b = keep[keep.length - 1];
  const fast = Math.hypot(b[0] - a[0], b[1] - a[1]) / Math.max(1, b[2] - a[2]) > 0.5;
  if (compact) {
    // The contact already happened in the window. Replaying all of its
    // elapsed time after release makes a slow page swipe happen twice.
    const tail = fast ? 0 : 60;
    const scale = (180 - FRAME_MS - tail) / (total - FRAME_MS);
    for (const point of points.slice(1)) point[2] = Math.max(1, Math.round(point[2] * scale));
    if (tail) points.push([b[0], b[1], tail]);
  }
  act({ kind: 'path', points, fling: fast, auto_run:autoRun || undefined }, {
    release: tUp, dragGap, contact_ms: dur,
    autoRun,
    replay_ms: FRAME_MS + points.slice(1).reduce((sum, point) => sum + point[2], 0),
    speedX: (b[0] - a[0]) / Math.max(1, b[2] - a[2]),
    speedY: (b[1] - a[1]) / Math.max(1, b[2] - a[2]),
  });
  return 'path';
}

function shouldShortenSwipe(points, duration) {
  if (!ui.inputOn || duration <= 240 || duration > MAX_MS ||
      !['activities', 'activity_commands', 'favorites', 'numpad', 'devices'].includes(ui.state?.view)) return false;
  const [sx, sy, start] = points[0], [x, y] = points.at(-1);
  const dx = x - sx;
  if (Math.abs(dx) < 40 || Math.abs(dx) <= 2 * Math.abs(y - sy)) return false;
  const firstMove = points.find(([px, py]) => Math.hypot(px - sx, py - sy) >= 6);
  if (firstMove[2] - start >= 350) return false; // a hold before movement may open a different UI
  const direction = Math.sign(dx);
  let furthest = 0;
  for (const [px, py] of points) {
    const travel = direction * (px - sx);
    if (travel < furthest - 16 || Math.abs(py - sy) > Math.abs(dx) / 2) return false;
    furthest = Math.max(furthest, travel);
  }
  return true;
}

// Douglas-Peucker on (x, y, time) with the end kept dense: the last ~72 ms of
// samples stay (12 ms apart at most), so the release speed is exact.
function simplify(pts, maxSegs) {
  const tEnd = pts[pts.length - 1][2];
  const must = new Set([0, pts.length - 1]);
  let lastKept = Infinity;
  for (let i = pts.length - 2; i > 0 && tEnd - pts[i][2] <= 72; i--) {
    if (lastKept - pts[i][2] >= 12 && must.size < Math.floor(maxSegs / 3)) { must.add(i); lastKept = pts[i][2]; }
  }
  const TS = 0.25; // 1 ms counts as 0.25 px
  const dist = (p, a, b) => {
    const ax = a[0], ay = a[1], at = a[2] * TS, bx = b[0] - ax, by = b[1] - ay, bt = b[2] * TS - at;
    const px = p[0] - ax, py = p[1] - ay, pt = p[2] * TS - at;
    const len = bx * bx + by * by + bt * bt || 1;
    const k = Math.max(0, Math.min(1, (px * bx + py * by + pt * bt) / len));
    return Math.hypot(px - k * bx, py - k * by, pt - k * bt);
  };
  for (let eps = 0.75; ; eps *= 1.5) {
    const keep = new Set(must);
    const sorted = [...must].sort((a, b) => a - b);
    for (let s = 0; s < sorted.length - 1; s++) {
      const stack = [[sorted[s], sorted[s + 1]]];
      while (stack.length) {
        const [i, j] = stack.pop();
        let best = -1, bi = -1;
        for (let k = i + 1; k < j; k++) { const d = dist(pts[k], pts[i], pts[j]); if (d > best) { best = d; bi = k; } }
        if (best > eps) { keep.add(bi); stack.push([i, bi], [bi, j]); }
      }
    }
    if (keep.size - 1 <= maxSegs || eps > 1e5) {
      let out = [...keep].sort((a, b) => a - b).map((i) => pts[i]);
      while (out.length - 1 > maxSegs) out.splice(1, 1);
      return out;
    }
  }
}

function drawTrail(pts) {
  const g = trailCanvas.getContext('2d');
  g.clearRect(0, 0, W, H);
  if (ui.settings.trail === 'off') return;
  g.lineWidth = 3; g.lineCap = 'round'; g.lineJoin = 'round';
  g.strokeStyle = 'rgba(226,58,58,.85)';
  g.beginPath();
  pts.forEach(([x, y], i) => (i ? g.lineTo(x + 0.5, y + 0.5) : g.moveTo(x + 0.5, y + 0.5)));
  g.stroke();
  const [x, y] = pts[pts.length - 1];
  g.fillStyle = 'rgba(226,58,58,.5)';
  g.beginPath(); g.arc(x + 0.5, y + 0.5, 9, 0, 7); g.fill();
}
function clearTrail() { if (trailCanvas) trailCanvas.getContext('2d').clearRect(0, 0, W, H); }

// ------------------------------------------------------------------ the screen: frames
let frameFetching = false, frameWanted = 0, deferredFrame = 0;
function requestFrame(seq, headerOnly) {
  clearTimeout(deferredFrame);
  if (headerOnly) deferredFrame = setTimeout(() => fetchFrame(seq), 300);
  else fetchFrame(seq);
}

async function fetchFrame(seq) {
  frameWanted = Math.max(frameWanted, seq);
  if (frameFetching) return;
  frameFetching = true;
  try {
    while (frameWanted > ui.frameSeq) {
      const want = frameWanted;
      const r = await fetch(`/frame?t=${encodeURIComponent(TOKEN)}&seq=${want}`, { cache: 'no-store' });
      if (!r.ok) break;
      const got = Number(r.headers.get('X-Frame-Seq'));
      const through = Number(r.headers.get('X-Frame-Through'));
      const buf = await r.arrayBuffer();
      if (got < want || buf.byteLength !== W * H * 2) break;
      if (got > ui.frameSeq) {
        ui.frameSeq = got;
        ui.frameThrough = through;
        ui.lastFrame = new Uint16Array(buf);
        updateAutoSwipeControls();
        if (!saved && !activePreview && !dragImg) {
          drawFrame(ui.lastFrame);
          markVerifiedCanvas();
        }
        reconcileActive();
        paintActiveFrame();
        completeSwipeTiming();
        if (!activePreview && ui.pred && got >= frameWanted && got > ui.pred.seq0) endPred(null);
        followSavedLCD();
      }
      if (got >= frameWanted) break;
    }
  } catch { /* The next check or reconnect can retry. */ }
  finally { frameFetching = false; }
}

const rgba = new ImageData(W, H);
function toRgba(px) {
  const d = rgba.data;
  for (let i = 0, o = 0; i < px.length; i++, o += 4) {
    const v = px[i];
    const r = v >> 11, g = (v >> 5) & 63, b = v & 31;
    d[o] = (r << 3) | (r >> 2); d[o + 1] = (g << 2) | (g >> 4); d[o + 2] = (b << 3) | (b >> 2); d[o + 3] = 255;
  }
  return rgba;
}
function drawFrame(px) {
  updateShotButtons();
  if (!screenCanvas) return;
  const d = rgba.data;
  for (let i = 0, o = 0; i < px.length; i++, o += 4) {
    const v = px[i];
    const r = v >> 11, g = (v >> 5) & 63, b = v & 31;
    d[o] = (r << 3) | (r >> 2); d[o + 1] = (g << 2) | (g >> 4); d[o + 2] = (b << 3) | (b >> 2); d[o + 3] = 255;
  }
  screenCanvas.getContext('2d').putImageData(rgba, 0, 0);
}

// ------------------------------------------------------------------ the screen: predicted pictures
// Preview locally while the bridge runs the gesture. A settled, verified
// watcher sample at or after the gesture's receipt restores the real LCD.
const HEADER = 36;   // rows a drag leaves in place (status bar and page title)
let dragImg = null, dragAxis = null, dragPeek = { left: null, right: null };

function predictOn() { return ui.inputOn && !ui.mapCounts?.running && ui.settings.predict !== 'off'; }

function markSwipePreview(id, kind, destination) {
  const timing = swipeTiming;
  if (!timing || timing.id !== id) return;
  if (kind) timing.previewKind = kind;
  if (destination) timing.expected = destination;
  timing.previewUpdates++;
  const now = performance.now();
  timing.firstPreview ??= now;
  timing.previewGap = Math.max(timing.previewGap || 0, now - (timing.lastPreview ?? now));
  timing.lastPreview = now;
}

function markVerifiedCanvas() {
  const timing = swipeTiming;
  if (!timing?.gesture) return;
  const through = lcd?.seq === ui.frameSeq ? Math.max(ui.frameThrough || 0, lcd.through) : ui.frameThrough;
  if (!(through >= timing.gesture)) return;
  timing.firstVerified ??= performance.now();
}

function completeSwipeTiming() {
  const timing = swipeTiming;
  if (!timing?.gesture || !lcd || lcd.through < timing.gesture) return;
  if (lcd.on && (lcd.seq !== ui.frameSeq || dragImg)) return;
  if (lcd.on) markVerifiedCanvas();
  finishSwipeTiming(lcd.on ? 'settled' : 'screen off');
}

function finishSwipeTiming(outcome) {
  const timing = swipeTiming;
  if (!timing) return;
  swipeTiming = null;
  clearTimeout(timing.timeout);
  const ms = value => value == null ? '—' : Math.round(value) + ' ms';
  const sinceRelease = time => time == null ? null : time - timing.release;
  const hold = timing.lastPreview == null || timing.firstVerified == null
    ? null : timing.firstVerified - timing.lastPreview;
  const text = [
    `LCD ${timing.gesture ? '#' + timing.gesture : timing.id} ${timing.kind} · ${outcome}`,
    `release → canvas: preview ${ms(sinceRelease(timing.firstPreview))}, verified ${ms(sinceRelease(timing.firstVerified))}`,
    `last preview → verified ${ms(hold)}`,
    `largest update gap: drag ${ms(timing.dragGap || null)}, preview ${ms(timing.previewGap || null)}`,
    `release → receipt ${ms(sinceRelease(timing.receiptAt))}, end ${ms(performance.now() - timing.release)}`,
  ].join(' · ');
  const final = outcome === 'settled' ? lcd?.page : null;
  const rounded = value => value == null ? null : Math.round(value);
  const lcd_timing = {
    n: timing.gesture ?? null, preview_id: timing.id, gesture: timing.kind, direction: timing.direction, outcome,
    source: timing.source ?? null, expected: timing.expected ?? null, actual: final ?? null,
    matched: timing.expected && final ? timing.expected === final : null,
    preview: timing.previewKind ?? null, preview_updates: timing.previewUpdates,
    contact_ms: timing.contact_ms ?? null, replay_ms: timing.replay_ms ?? null,
    release_to_preview_ms: rounded(sinceRelease(timing.firstPreview)),
    release_to_receipt_ms: rounded(sinceRelease(timing.receiptAt)),
    release_to_verified_ms: rounded(sinceRelease(timing.firstVerified)),
    last_preview_to_verified_ms: rounded(hold),
    drag_gap_ms: rounded(timing.dragGap), preview_gap_ms: rounded(timing.previewGap),
    elapsed_ms: rounded(performance.now() - timing.release),
    auto_run: timing.autoRun ?? null,
  };
  post('/api/note', {level:'info', text, lcd_timing}).catch(() => {});
}

function showLCD(next) {
  if (lcd?.revision >= next.revision) return;
  const headerOnly = lcd?.content && next.content === lcd.content && next.page === lcd.page && next.through === lcd.through;
  lcd = next;
  const disputed = activePreview?.dependencies?.find(p => p.receipt === next.through && next.page && p.target !== next.page);
  if (disputed) {
    discardSwipeEdge(disputed);
    activePreview.target = null;
    activePreview.pixels = null;
    activePreview.live = true;
    if (!dragImg && next.seq === ui.frameSeq && ui.lastFrame) drawFrame(ui.lastFrame);
  }
  if (!activePreview && !sameSwipePage(swipeHistory.at(-1)?.to, next)) swipeHistory = [];
  if (saved && !savedTouched && next.page) savedFollowing = true;
  if (next.seq > ui.frameSeq) requestFrame(next.seq, headerOnly);
  reconcileActive();
  completeSwipeTiming();
  followSavedLCD();
  primeSwipePages();
}

function primeSwipePages() {
  const page = lcd?.page;
  if (!predictOn() || !page || page === neighborPage) return;
  neighborPage = page;
  warmSwipePages(page, settingsScope(page) ? 3 : 6);
  const theme = page.split('|', 1)[0];
  if (typeof DecompressionStream !== 'function' || swipeMapTheme === theme) return;
  swipeMapTheme = theme;
  const revision = modeRevision;
  const request = ++swipeMapRevision;
  get('/api/map/swipes').then(async ({edges, frames}) => {
    const pictures = new Map();
    await Promise.all(Object.entries(frames).map(async ([key, frame]) => {
      const compressed = Uint8Array.from(atob(frame), c => c.charCodeAt(0));
      const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('deflate'));
      const buf = await new Response(stream).arrayBuffer();
      if (buf.byteLength === W * H * 2) pictures.set(key, new Uint16Array(buf));
    }));
    if (modeRevision !== revision || swipeMapRevision !== request) return;
    for (const [from, direction, target] of edges) {
      const pixels = pictures.get(target);
      if (!pixels) continue;
      if (!swipeCache.has(from)) swipeCache.set(from, {depth:0, targets:{}});
      swipeCache.get(from).targets[direction] ??= {page:target, pixels};
    }
  }).catch(() => {
    if (modeRevision === revision && swipeMapRevision === request) swipeMapTheme = null;
  });
}

function warmSwipePages(page, depth) {
  if (!page || depth <= 0) return;
  const existing = swipeCache.get(page);
  if (existing) {
    if (existing.depth < depth) {
      existing.depth = depth;
      for (const target of Object.values(existing.targets)) warmSwipePages(target.page, depth - 1);
    }
    return existing;
  }
  if (swipeCache.size >= 120) swipeCache.delete(swipeCache.keys().next().value);
  const pages = {depth, targets:{}, loading:{}};
  swipeCache.set(page, pages);
  const directions = verticalPageSwipes(page) ? ['left', 'right', 'up', 'down'] : ['left', 'right'];
  for (const direction of directions) {
    pages.loading[direction] = fetch(`/peek?t=${encodeURIComponent(TOKEN)}&dir=${direction}&chain=1&page=${encodeURIComponent(page)}`, {cache:'no-store'})
      .then(async r => {
        if (!r.ok) return;
        const buf = await r.arrayBuffer();
        const key = r.headers.get('X-Page');
        if (buf.byteLength !== W * H * 2 || !key || swipeCache.get(page) !== pages) return;
        const target = decodeURIComponent(key);
        pages.targets[direction] = {page:target, pixels:new Uint16Array(buf)};
        warmSwipePages(target, pages.depth - 1);
      }).catch(() => {});
  }
  return pages;
}

function settingsScope(page) {
  return page?.match(/^[^|]+\|settings\/[^/]+/)?.[0];
}

function verticalPageSwipes(page) {
  return !!(settingsScope(page) || page?.match(/\|activities\/grid\d+\/list0$/));
}

function rememberSettingsParent(from, to) {
  const origin = settingsScope(from.page), child = settingsScope(to.page);
  if (!origin || !child || origin === child) return;
  const childName = child.split('/').at(-1);
  const parent = {
    factory_reset:'system', reboot:'system', ir_learn:'system', suspend:'power',
    theme_schedule:'display', theme_picker:'theme_schedule', theme_times:'theme_schedule',
    preferences:'categories', display:'categories', controls:'categories',
    power:'categories', system:'categories', update:'categories',
  }[childName];
  if (parent && origin === child.replace(/[^/]+$/, parent)) settingsParents.set(child, from);
}

function sameSwipePage(a, b) {
  return !!(a && b?.page && a.page === b.page && a.content === b.content);
}

function swipePageId(page) {
  return JSON.stringify([page.page, page.content]);
}

function backSwipe() {
  const edge = swipeHistory.at(-1);
  return sameSwipePage(edge?.to, lcd) ? edge : null;
}

function hasVerifiedSource(preview = activePreview) {
  return !!(lcd?.page && lcd.seq === ui.frameSeq &&
    (!preview || preview.receipt && lcd.through >= preview.receipt));
}

function swipeDestination(direction, preview = activePreview) {
  const page = !hasVerifiedSource(preview) && preview?.target ? preview.target : lcd?.page;
  if (!page) return null;
  if (page !== lcd?.page) return swipeCache.get(page)?.targets[direction];
  if (direction === 'right') {
    return verifiedRight.get(swipePageId(lcd)) || settingsParents.get(settingsScope(lcd.page)) ||
      backSwipe()?.from || swipeCache.get(lcd.page)?.targets.right;
  }
  return swipeCache.get(lcd.page)?.targets[direction];
}

function previewAction(action) {
  const previous = activePreview;
  const verifiedSource = hasVerifiedSource();
  activePreview = null;
  if (!predictOn() || !screenCanvas || !ui.screenOn) return;
  const p = activePreview = {id: action.preview_id};
  startPred({id: p.id, kind:'wait', label:'handset'});
  const sourcePage = (!verifiedSource && previous?.target) || lcd?.page;
  const settings = settingsScope(sourcePage);
  const origin = verifiedSource
    ? {page:lcd.page, content:lcd.content, pixels:ui.lastFrame} : null;
  if (settings && origin && (action.kind === 'tap' && action.ms < 450 ||
      action.kind === 'key' && action.code === 352)) p.settingsOrigin = origin;
  if (action.kind === 'tap' && trailCanvas) drawRing(action.x, action.y);
  if (action.kind !== 'path' || !ui.lastFrame) return;
  const first = action.points[0], last = action.points.at(-1);
  const dx = last[0] - first[0], dy = last[1] - first[1];
  const sideways = Math.abs(dx) >= 40 && Math.abs(dx) > 2 * Math.abs(dy);
  const vertical = verticalPageSwipes(sourcePage) && Math.abs(dy) >= 40 && Math.abs(dy) > 2 * Math.abs(dx);
  const dir = sideways ? (dx < 0 ? 'left' : 'right') : vertical ? (dy < 0 ? 'up' : 'down') : null;
  if (dir && swipeTiming?.id === p.id) {
    const distance = sideways ? dx : dy;
    const velocity = sideways ? swipeTiming.speedX : swipeTiming.speedY;
    p.motion = {axis:sideways ? 'x' : 'y', distance, speed:(velocity || 0) * Math.sign(distance)};
  }
  const destination = dir ? swipeDestination(dir, previous) : null;
  if (sideways && origin) {
    p.origin = origin;
    p.reverse = dir === 'right' ? backSwipe() : null;
  }
  p.back = sideways && dir === 'right';
  p.sourcePage = sourcePage;
  p.direction = dir;
  if (swipeTiming?.id === p.id) swipeTiming.source = sourcePage;
  p.sourcePixels = (!verifiedSource && previous?.pixels) || ui.lastFrame;
  if (!verifiedSource && previous) p.dependencies = [...(previous.dependencies || []), previous];
  if (destination) {
    showSwipeDestination(p, destination);
  } else {
    if (!dragImg) dragStart();
    const image = dragImg;
    const axis = dragAxis || (Math.abs(dx) > Math.abs(dy) ? 'x' : 'y');
    const offset = axis === 'x' ? dx / 3 : verticalPageSwipes(sourcePage) ? dy / 3 : dy;
    dragEnd();
    startPred({id:p.id, kind:'drag'});
    if (image) settleDrag(p, image, axis, offset);
    if (dir && p.sourcePage) {
      const pages = warmSwipePages(p.sourcePage, 2);
      pages?.loading?.[dir]?.then(() => {
        const target = pages.targets[dir];
        if (target && activePreview === p && !p.live && !p.interrupted && !p.pixels) showSwipeDestination(p, target);
      });
    }
  }
}

function showSwipeDestination(preview, destination) {
  preview.target = destination.page;
  warmSwipePages(preview.target, 2);
  const staysOnPage = destination.page === preview.sourcePage;
  preview.pixels = (staysOnPage ? preview.sourcePixels : destination.pixels).slice();
  copySwipeStatus(preview.pixels);
  startPred({id:preview.id, kind:'map', label:staysOnPage ? 'current page' : 'adjacent page',
    previewDone: !preview.motion || staysOnPage});
  if (preview.motion && !staysOnPage) {
    slideToPreview(preview, preview.motion.axis, preview.motion.distance, destination.page);
  } else {
    drawFrame(preview.pixels);
    markSwipePreview(preview.id, staysOnPage ? 'page boundary' : 'map', destination.page);
  }
}

function slideToPreview(preview, axis, displacement, page) {
  const source = dragCanvas(preview.sourcePixels || ui.lastFrame);
  const target = dragCanvas(preview.pixels);
  const span = axis === 'x' ? W : H - HEADER;
  const distance = Math.min(span, Math.abs(displacement));
  const start = performance.now();
  const speed = Math.max(0.95, Math.min(3, preview.motion?.speed || 0));
  const duration = Math.max(28, Math.min(190, (span - distance) / speed));
  function tick(now) {
    if (activePreview !== preview || preview.live || preview.interrupted) return;
    const progress = Math.min(1, Math.max(0, (now - start) / duration));
    const offset = (distance + (span - distance) * progress) * Math.sign(displacement);
    if (progress === 1) {
      drawFrame(preview.pixels);
      if (ui.pred?.id === preview.id) {
        ui.pred.previewDone = true;
        tickPred();
      }
    } else paintDrag(source, axis, offset, target);
    markSwipePreview(preview.id, 'slide', page);
    if (progress < 1) requestAnimationFrame(tick);
  }
  tick(start);
}

function settleDrag(preview, image, axis, offset) {
  const start = performance.now();
  // Return the source page promptly when no destination can be drawn yet.
  const duration = 150;
  paintDrag(image, axis, offset);
  markSwipePreview(preview.id, 'motion');
  function tick(now) {
    if (activePreview !== preview || preview.live || preview.interrupted || preview.pixels || dragImg) return;
    const remaining = 1 - Math.min(1, Math.max(0, (now - start) / duration));
    paintDrag(image, axis, offset * remaining * (0.65 + 0.35 * remaining));
    markSwipePreview(preview.id);
    if (remaining) requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}

function paintActiveFrame() {
  const p = activePreview;
  if (!p?.receipt || !(ui.frameThrough >= p.receipt) || !ui.lastFrame || dragImg || p.target) return;
  p.live = true;
  drawFrame(ui.lastFrame);
  markVerifiedCanvas();
}

function finishActive(info) {
  activePreview = null;
  dragImg = null;
  if (!saved && ui.lastFrame) drawFrame(ui.lastFrame);
  endPred(info);
}

function reconcileActive() {
  const p = activePreview;
  if (!p?.receipt || !lcd || lcd.through < p.receipt) return;
  if (lcd.on && (!lcd.seq || lcd.seq !== ui.frameSeq)) return;
  if (!p.reconciled) {
    p.reconciled = true;
    rememberVerifiedSwipe(p);
  }
  if (p.interrupted && dragImg) return;
  finishActive({label: lcd.on ? null : 'screen off'});
}

function rememberVerifiedSwipe(p) {
  if (p.target && p.target !== lcd.page && lcd.through === p.receipt) {
    discardSwipeEdge(p);
  }
  if (p.settingsOrigin && lcd.through === p.receipt) rememberSettingsParent(p.settingsOrigin, lcd);
  if (p.origin && lcd.through === p.receipt && lcd.page && lcd.page !== p.origin.page) {
    const to = {page:lcd.page, content:lcd.content, pixels:ui.lastFrame};
    if (p.back) {
      const source = swipePageId(p.origin);
      verifiedRight.delete(source);
      verifiedRight.set(source, to);
      if (verifiedRight.size > 12) verifiedRight.delete(verifiedRight.keys().next().value);
      if (p.reverse && sameSwipePage(p.reverse.from, to)) swipeHistory.pop();
      else swipeHistory = [];
    } else {
      if (!sameSwipePage(swipeHistory.at(-1)?.to, p.origin)) swipeHistory = [];
      swipeHistory.push({from:p.origin, to:{page:to.page, content:to.content}});
      if (swipeHistory.length > 12) swipeHistory.shift();
    }
  } else if (!(p.origin && sameSwipePage(p.origin, lcd))) {
    swipeHistory = [];
  }
}

function discardSwipeEdge(preview) {
  const cached = swipeCache.get(preview.sourcePage);
  if (cached?.targets[preview.direction]?.page === preview.target) {
    delete cached.targets[preview.direction];
    swipeMapRevision++;
  }
}

function activeReceipt(row) {
  if (autoSwipeRun && row.auto_run === autoSwipeRun.id && !row.accepted) {
    stopAutoSwipe(row.detail || 'Auto swipe stopped after an input was refused.');
  }
  const dependency = activePreview?.dependencies?.find(p => p.id === row.preview_id);
  if (dependency) {
    dependency.receipt = row.n;
    if (!row.accepted) finishActive({cancelled:true});
  }
  if (swipeTiming && row.preview_id === swipeTiming.id) {
    swipeTiming.gesture = row.n;
    swipeTiming.receiptAt = performance.now();
    if (!row.accepted) finishSwipeTiming(row.status || 'refused');
  }
  if (activePreview && activePreview.id === row.preview_id) {
    if (!row.accepted) finishActive({cancelled:true});
    else {
      activePreview.receipt = row.n;
      reconcileActive();
      paintActiveFrame();
    }
  }
  completeSwipeTiming();
}

function startPred(p) {
  ui.pred = { ...p, t0: performance.now(), seq0: ui.frameSeq };
  showPredMark();
  clearTimeout(startPred.safety);
  const id = ui.pred.id;
  startPred.safety = setTimeout(() => {
    if (ui.pred?.id !== id) return;
    if (activePreview?.id === id && activePreview.pixels) return;
    activePreview = null;
    if (ui.lastFrame) drawFrame(ui.lastFrame);
    endPred(null, true);
  }, 12000);
}

function endPred(info, gaveUp) {
  const p = ui.pred;
  if (!p) return;
  clearTimeout(startPred.safety);
  ui.pred = null;
  clearTrail();
  showPredMark();
  const ms = Math.round(performance.now() - p.t0);
  let text;
  if (gaveUp) text = 'no new picture arrived';
  else if (info && info.cancelled) text = 'the action didn\'t run';
  else {
    const what = p.kind === 'map' ? 'confirmed' : p.kind === 'drag' ? 'drag preview ended' : 'arrived';
    text = `${what}${info && info.label ? ' · ' + info.label : ''} · ${ms} ms in window` + (info && info.matched === false ? ' (a different page than predicted)' : '');
  }
  $('pred-text').textContent = 'Live · ' + text;
}

function showPredMark() {
  const p = ui.pred;
  const line = $('pred-line');
  line.classList.remove('wait', 'map');
  if (p) line.classList.add(p.kind === 'wait' ? 'wait' : 'map');
  const wrap = screenCanvas && screenCanvas.parentElement;
  if (wrap) {
    wrap.classList.toggle('pred-map', !!p && p.kind !== 'wait');
    wrap.classList.toggle('pred-wait', !!p && p.kind === 'wait');
    wrap.classList.toggle('glow', ui.settings.predict === 'glow');
  }
  if (p) tickPred();
  if (ui.mapCounts && ui.mapCounts.reasons) mapEvent(ui.mapCounts);
}

function tickPred() {
  const p = ui.pred;
  if (!p) return;
  const ms = Math.round(performance.now() - p.t0);
  $('pred-text').textContent = p.kind === 'map' ? `Preview · ${p.label}${p.previewDone ? '' : ` · ${ms} ms`}`
    : p.kind === 'drag' ? `predicted (drag) · ${ms} ms`
    : `waiting · ${p.label} · ${ms} ms`;
}
setInterval(tickPred, 100);

async function onPredict(p) {
  if (!predictOn() || !screenCanvas) return;
  const local = activePreview;
  if (p.preview_id) {
    if (!local || local.id !== p.preview_id || local.back || local.live || local.pixels || p.kind !== 'map') return;
  } else {
    if (local) return;
    startPred(p);
  }
  if (p.kind === 'wait') {
    if (p.at) drawRing(p.at[0], p.at[1]);
    return;
  }
  try {
    const r = await fetch(`/predicted?t=${encodeURIComponent(TOKEN)}&id=${p.id}`, { cache: 'no-store' });
    if (!r.ok) return;
    const buf = await r.arrayBuffer();
    if (buf.byteLength !== W * H * 2) return;
    if (p.preview_id && activePreview === local && ui.pred?.id === local.id && !local.live && !dragImg) {
      local.target = p.page;
      local.pixels = new Uint16Array(buf);
      if (local.motion) {
        if (ui.lastFrame) copySwipeStatus(local.pixels);
        slideToPreview(local, local.motion.axis, local.motion.distance, p.page);
      }
      else {
        drawFrame(local.pixels);
        markSwipePreview(local.id, 'mapped', p.page);
      }
      startPred({id:local.id, kind:'map', label:p.label});
    } else if (!p.preview_id && ui.pred?.id === p.id) drawFrame(new Uint16Array(buf));
  } catch { /* the real picture is on its way anyway */ }
}

function onPredictEnd(info) {
  if (!ui.inputOn || activePreview) return;
  // id 0: the bridge's answer to an action the window guessed itself (a drag).
  if (!ui.pred || !(ui.pred.id === info.id || (info.id === 0 && ui.pred.kind === 'drag'))) return;
  // An unchanged picture needs no extra timer. A pending download ends
  // the preview when its pixels actually arrive.
  if (!info.cancelled && frameWanted > ui.frameSeq) return;
  if (ui.lastFrame) drawFrame(ui.lastFrame);
  endPred(info);
}

function drawRing(x, y) {
  const g = trailCanvas.getContext('2d');
  g.clearRect(0, 0, W, H);
  g.lineWidth = 2.5; g.strokeStyle = 'rgba(255,255,255,.9)';
  g.beginPath(); g.arc(x + 0.5, y + 0.5, 15, 0, 7); g.stroke();
  g.lineWidth = 5; g.strokeStyle = 'rgba(255,255,255,.25)';
  g.beginPath(); g.arc(x + 0.5, y + 0.5, 19, 0, 7); g.stroke();
}

function dragCanvas(pixels) {
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  canvas.getContext('2d').putImageData(toRgba(pixels), 0, 0);
  return canvas;
}

function dragStart() {
  dragImg = null; dragAxis = null;
  if (!predictOn() || !ui.lastFrame || !ui.screenOn) return;
  const source = hasVerifiedSource();
  dragImg = dragCanvas((!source && activePreview?.pixels) || ui.lastFrame);
  // Known destinations can slide in beside the page during the gesture.
  dragPeek = {};
  const page = source ? lcd?.page : activePreview?.target || lcd?.page;
  const directions = verticalPageSwipes(page) ? ['left', 'right', 'up', 'down'] : ['left', 'right'];
  for (const dir of directions) {
    const pixels = swipeDestination(dir)?.pixels;
    if (!pixels) continue;
    dragPeek[dir] = dragCanvas(pixels);
  }
}

function dragMove(pts) {
  if (!dragImg || pts.length < 2) return;
  const [sx, sy] = pts[0], [x, y] = pts[pts.length - 1];
  const dx = x - sx, dy = y - sy;
  if (!dragAxis) { if (Math.hypot(dx, dy) < 5) return; dragAxis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y'; }
  const vertical = dragAxis === 'y';
  const next = vertical ? (dy < 0 ? dragPeek.up : dragPeek.down) : (dx < 0 ? dragPeek.left : dragPeek.right);
  const page = hasVerifiedSource() ? lcd?.page : activePreview?.target || lcd?.page;
  const offset = vertical ? (next || !verticalPageSwipes(page) ? dy : dy / 3) : next ? dx : dx / 3;
  paintDrag(dragImg, dragAxis, offset, next);
  return true;
}

function paintDrag(image, axis, offset, next) {
  const g = screenCanvas.getContext('2d');
  if (axis === 'x' && next) {
    // Only the page bodies slide. A single, complete header prevents a
    // clipped clock or title from wrapping around at the join.
    const distance = Math.min(W, Math.round(Math.abs(offset)));
    const rest = W - distance;
    const incoming = distance >= rest;
    g.drawImage(incoming ? next : image, 0, 0, W, HEADER, 0, 0, W, HEADER);
    if (rest) g.drawImage(image, offset < 0 ? distance : 0, HEADER, rest, H - HEADER,
                          offset < 0 ? 0 : distance, HEADER, rest, H - HEADER);
    if (distance) g.drawImage(next, offset < 0 ? 0 : rest, HEADER, distance, H - HEADER,
                              offset < 0 ? rest : 0, HEADER, distance, H - HEADER);
    if (incoming) g.drawImage(image, 160, 0, W - 160, 30, 160, 0, W - 160, 30);
    return;
  }
  g.drawImage(image, 0, 0);
  if (!offset) return;
  g.save();
  g.beginPath(); g.rect(0, HEADER, W, H - HEADER); g.clip();
  g.fillStyle = '#000'; g.fillRect(0, HEADER, W, H - HEADER);
  if (axis === 'y') {
    const height = H - HEADER;
    offset = Math.max(-height, Math.min(height, Math.round(offset)));
    g.drawImage(image, 0, HEADER, W, height, 0, HEADER + offset, W, height);
    if (next) g.drawImage(next, 0, HEADER, W, height, 0, HEADER + offset + (offset < 0 ? height : -height), W, height);
  }
  else {
    g.drawImage(image, 0, HEADER, W, H - HEADER, offset, HEADER, W, H - HEADER);
  }
  g.restore();
}

function copySwipeStatus(pixels) {
  for (let y = 0; y < 30; y++) {
    const start = y * W + 160;
    pixels.set(ui.lastFrame.subarray(start, (y + 1) * W), start);
  }
}

function dragEnd() {
  const moved = !!dragImg && !!dragAxis;
  dragImg = null; dragAxis = null; dragPeek = { left: null, right: null };
  if (moved && !activePreview && ui.lastFrame) drawFrame(ui.lastFrame);
}

// The 950's USB interrupt rate, measured on the remote, and the apps on this PC that can cause a
// high one: they make Windows poll the remote's USB adapter for statistics. The banner shows only
// when the rate is really high, so a harmless build of an app (the patched TrafficMonitor) doesn't warn.
const IRQ_HIGH = 300;
function showLoad() {
  const irq = ui.irq, apps = ui.loadApps || [];
  const u = $('m-usb');
  u.textContent = irq == null ? '' : `USB ${irq}/s`;
  u.classList.toggle('hot', irq != null && irq > IRQ_HIGH);
  const b = $('load-banner');
  b.hidden = !(ui.irqHigh && irq != null && irq > IRQ_HIGH);   // two high readings in a row, none during our own traffic
  if (b.hidden) return;
  $('load-title').textContent = `The 950 is busy with USB: ${irq} interrupts a second (normal is under 100).`;
  $('load-why').textContent = apps.length
    ? `${apps.join(' and ')} ${apps.length > 1 ? 'are' : 'is'} open on this PC. While ${apps.length > 1 ? 'they run' : 'it runs'}, Windows asks the remote's USB adapter for its statistics hundreds of times a second, so the remote lags and these timings are slower. Close ${apps.includes('Task Manager') ? 'Task Manager' : apps[0]} while you use PC Control.`
    : "Something on this PC is asking the remote's USB adapter for its statistics (a network monitor or Task Manager's Performance tab, for example), so the remote lags and these timings are slower.";
}

function setScreenOn(on) {
  ui.screenOn = on;
  updateAutoSwipeControls();
  const mapping = !!ui.mapCounts?.running;
  if (overlay) {
    overlay.textContent = ui.inputOn ? 'Screen off. Click to wake.' : 'Safe · Live screen off.';
  }
  const wrap = screenCanvas && screenCanvas.parentElement;
  if (wrap) {
    wrap.classList.toggle('is-off', !on && !saved);
    wrap.classList.toggle('saved', saved);
    wrap.classList.toggle('mapping', mapping);
    const loader = wrap.querySelector('.map-loader');
    if (loader) loader.hidden = !mapping;
  }
  if (mapping) {
    $('m-screen').textContent = 'Mapping';
    $('m-screen').className = 'dimc';
    return;
  }
  if (badge && saved) badge.textContent = 'CACHED';
  if (saved) {
    $('m-screen').textContent = 'Cached';
    $('m-screen').className = 'dimc';
    return;
  }
  $('m-screen').textContent = ui.status !== 'online' ? '–' : on ? 'Live' : 'off';
  $('m-screen').className = on ? 'okc' : 'dimc';
}

// ------------------------------------------------------------------ console
function spark(id, values, max) {
  const n = values.length;
  if (!n) return;
  const top = max || Math.max(...values, 1);
  $(id).setAttribute('points', values.map((v, i) => `${(i * 100) / Math.max(1, n - 1)},${(21 - (Math.min(v, top) / top) * 19).toFixed(1)}`).join(' '));
}

function log(level, text, t) {
  const el = $('log');
  const line = document.createElement('div');
  line.className = { error: 'redc', warn: 'ambc', ui: 'cyan', info: '' }[level] || '';
  line.textContent = `${t || new Date().toTimeString().slice(0, 8)} ${text}`;
  const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 4;
  el.append(line);
  while (el.childElementCount > 400) el.firstChild.remove();
  if (stick) el.scrollTop = el.scrollHeight;
}

function addGesture(row) {
  const tb = $('gestures');
  const tr = document.createElement('tr');
  const ok = ['verified', 'jumped', 'woke', 'state'].includes(row.status);
  const cls = ok ? 'okc' : row.status === 'refused' || row.status === 'woke' ? 'ambc' : 'redc';
  let receipt = row.status;
  if (row.status === 'verified') {
    receipt = 'ok' + (row.frames > 1 ? `, ${row.frames} frames` : '') + (row.settled ? ', settled' : ', moving');
    if (row.mismatch) receipt += ', MISMATCH';
  }
  if (row.detail) receipt += `: ${row.detail}`;
  const view = row.view ? row.view + (row.view === 'settings' && row.settings_page ? `/${row.settings_page}` : '') : '–';
  for (const [v, c] of [[row.n, ''], [row.what, ''], [row.where, ''], [row.ms ?? '–', ''], [row.ack_ms != null ? row.ack_ms : '–', ''], [view, ''], [receipt, cls + ' why']]) {
    const td = document.createElement('td');
    td.textContent = v; if (c) td.className = c;
    tr.append(td);
  }
  tb.prepend(tr);
  while (tb.childElementCount > 200) tb.lastChild.remove();
}

function showStatus(status, detail) {
  const lost = status !== 'online' && ui.status === 'online';
  if (lost) {
    finishSwipeTiming('disconnected');
    connectionRevision++;
    if (activePreview) finishActive({cancelled:true});
    lcd = null;
    clearTimeout(deferredFrame);
    ui.activity = null;
    neighborPage = null;
  }
  ui.status = status;
  const b = $('banner');
  const titles = { online: 'Connected', connecting: 'Connecting…', offline: 'Not connected', helper: 'View only: input helper missing',
    viewonly: 'View only', hostkey: "Remote's key changed", nolzop: 'Screen mirror unavailable', fbformat: 'Unexpected screen format' };
  $('banner-title').textContent = titles[status] || status;
  $('banner-detail').textContent = detail || '';
  b.className = 'banner ' + (status === 'online' ? 'online' : ['connecting', 'viewonly', 'helper', 'hostkey'].includes(status) ? 'warn' : 'bad');
  if (lost && ui.inputOn) changeView(false);
  setScreenOn(ui.screenOn);
}

// Go-to destinations this remote's firmware refused as destination_unsupported (a screen the build
// doesn't have, like the colour list, wallpaper and theme schedule pages): greyed out, remembered
// for that remote_ui build. A destination_unavailable refusal only means "not now", so it stays enabled.
const NO_SCREEN = "Not in this remote's firmware (handset-only screen)";
const unsupportedKey = () => `go-unsupported:${ui.uiMd5 || ''}`;
function unsupportedSet() { try { return new Set(JSON.parse(localStorage.getItem(unsupportedKey()) || '[]')); } catch { return new Set(); } }
function markGo() {
  const never = unsupportedSet();
  for (const o of $('go').options) {
    const off = never.has(o.value);
    o.disabled = off;
    o.title = off ? NO_SCREEN : '';
    o.textContent = o.dataset.label + (off ? ' (not in this firmware)' : '');
  }
  if ($('go').selectedOptions[0]?.disabled) $('go').value = [...$('go').options].find((o) => !o.disabled)?.value || '';
}
function goReceipt(row) {
  if (row.what !== 'go') return;
  const dest = String(row.where).split(' ')[0];
  if (row.unsupported || /destination_unsupported/.test(row.detail || '')) {
    const s = unsupportedSet(); s.add(dest);
    localStorage.setItem(unsupportedKey(), JSON.stringify([...s]));
    markGo();
    $('go-hint').textContent = `${dest.replace(/-/g, ' ')}: ${NO_SCREEN.toLowerCase()}`;
  } else if (/destination_unavailable/.test(row.detail || '')) {
    $('go-hint').textContent = dest === 'device' ? 'No device with that number on this remote' : 'Not available right now: start an activity first';
  } else if (/modal_active/.test(row.detail || '')) {
    $('go-hint').textContent = 'Not now: close the menu or message on the remote first';
  } else if (/not_ready|destination_changed|not_acquired/.test(row.detail || '')) {
    $('go-hint').textContent = 'Not now: the remote was busy or moving. Try again';
  } else if (['jumped', 'verified'].includes(row.status)) {
    $('go-hint').textContent = '';
  }
}

function showHello(h) {
  if (h && h.ui_md5 && h.ui_md5 !== ui.uiMd5) { ui.uiMd5 = h.ui_md5; if ($('go').options.length) markGo(); }
  if (h && h.ui_pid) $('banner-detail').textContent = `remote_ui PID ${h.ui_pid} · helper ${h.version || 'missing'}${h.helper && h.helper !== 'simulated' ? ' ' + h.helper.slice(0, 8) : ''}${h.helper === 'simulated' ? ' (simulated 950)' : ''}`;
}

function showState(st) {
  ui.state = st;
  if ('lcd_activity' in st) ui.activity = st.lcd_activity;
  setScreenOn(!!st.screen_on);
  if (saved) {
    $('m-screen-sub').textContent = 'Safe · Cached';
    $('view-now').textContent = ui.activity ? `Handset activity · ${ui.activity.name}` : '';
    return;
  }
  $('m-screen-sub').textContent = !st.screen_on ? 'screen blanked' : st.busy ? 'busy' : st.settled ? 'settled' : 'moving';
  let where = st.view || '';
  if (st.view === 'settings') where += ` › ${st.settings_page}`;
  if (st.menu) where += ' › menu';
  $('view-now').textContent = where ? `Current screen · ${where.replace(/[-_]/g, ' ').replace(/^./, (c) => c.toUpperCase())}` : '';
  if (ui.activity) $('view-now').textContent += ` · ${ui.activity.name}`;
}

function pressed(id, on) { $(id).setAttribute('aria-pressed', on ? 'true' : 'false'); }

function applySettings(s) {
  if (s.settings) {
    const bodyChanged = s.settings.body !== ui.settings.body || s.settings.buttons !== ui.settings.buttons;
    ui.settings = { ...ui.settings, ...s.settings };
    if (ui.settings.predict === 'off' && activePreview) finishActive({cancelled:true});
    showShotSettings();
    for (const seg of document.querySelectorAll('.seg[data-setting]')) {
      for (const b of seg.querySelectorAll('button')) pressed(b.id || (b.id = `seg-${seg.dataset.setting}-${b.dataset.v}`), ui.settings[seg.dataset.setting] === b.dataset.v);
    }
    if (bodyChanged || !card) buildCard();
    showPredMark();
  }
  if (s.input_epoch < ui.inputEpoch) return;
  if ('keep_awake' in s) { ui.keepAwake = s.keep_awake; pressed('sw-awake', ui.keepAwake); }
  if ('input_on' in s) {
    const changed = !ui.inputReady || ui.inputOn !== s.input_on || ui.inputEpoch !== s.input_epoch;
    ui.inputEpoch = s.input_epoch;
    ui.inputReady = true;
    ui.inputOn = s.input_on;
    pressed('sw-input', ui.inputOn);
    $('input-mode').textContent = ui.inputOn ? 'Active' : 'Safe';
    $('sw-input').disabled = ui.switching || !!ui.mapCounts?.running;
    if (changed) changeView(!ui.inputOn && hasCache(ui.mapCounts));
    else primeSwipePages();
  }
}

function frameAge() {
  if (!ui.frameMeta) return;
  const age = (Date.now() / 1000 - ui.frameMeta.at);
  const m = ui.frameMeta;
  $('m-frame').textContent = `${(m.bytes / 1024).toFixed(0)} KB · ${m.fetch_ms} ms`;
  $('m-frame-sub').textContent = `${age < 10 ? age.toFixed(1) : Math.round(age)} s ago · ${m.verified ? 'hash checked' : 'changed while read'}`;
  if (!saved && badge) {
    badge.textContent = `#${m.seq} ${m.verified ? '✓' : '~'} ${age < 10 ? age.toFixed(1) : Math.round(age)}s`;
    badge.classList.toggle('stale', !m.verified);
  }
}
setInterval(frameAge, 500);

// ------------------------------------------------------------------ events from the bridge
function connectEvents() {
  const es = new EventSource(`/events?t=${encodeURIComponent(TOKEN)}`);
  es.addEventListener('error', () => showStatus('connecting', 'Reconnecting to the local bridge…'));
  es.addEventListener('snapshot', (e) => {
    const s = JSON.parse(e.data);
    ui.defaultShotsDir = s.default_shots_dir;
    ui.destinations = s.destinations;
    const sel = $('go');
    if (!sel.options.length) {
      for (const d of s.destinations) {
        const o = new Option(d.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase()), d);
        o.dataset.label = o.textContent;
        sel.add(o);
      }
      sel.value = 'graphic-themes';
      if (s.hello?.ui_md5) ui.uiMd5 = s.hello.ui_md5;
      markGo();
    }
    showStatus(s.status, '');
    if (s.lcd) showLCD(s.lcd);
    ui.inputEpoch = s.input_epoch;
    applySettings({ settings: s.settings, keep_awake: s.keep_awake, input_on: s.input_on, input_epoch: s.input_epoch });
    if (s.map) updateMap(s.map, true);
    showPredMark();
    ui.loadApps = s.pc_load || []; ui.irq = s.irq_s; ui.irqHigh = s.irq_high; showLoad();
    refreshBackups();
    showHello(s.hello);
    if (s.state) showState(s.state);
    showActivity(s.activity);
    if (s.frame) { ui.frameMeta = s.frame; fetchFrame(s.frame.seq); }
    fetch(`/api/gh?t=${encodeURIComponent(TOKEN)}`).then((r) => r.json()).then((v) => ghEvent('view', v)).catch(() => {});
  });
  es.addEventListener('status', (e) => {
    const s = JSON.parse(e.data);
    // The initial backup list often arrives before USB. The bridge also allows view-only backups.
    if (s.status !== ui.status) refreshBackups();
    showStatus(s.status, s.detail);
    if (s.status === 'online') showHello(s.hello);
  });
  es.addEventListener('state', (e) => showState(JSON.parse(e.data)));
  es.addEventListener('screen', (e) => setScreenOn(JSON.parse(e.data).on));
  es.addEventListener('frame', (e) => {
    const m = JSON.parse(e.data);
    if (m.seq < ui.frameMeta?.seq) return;
    const headerOnly = ui.frameMeta?.content && m.content === ui.frameMeta.content;
    ui.frameMeta = m;
    frameAge();
    requestFrame(m.seq, headerOnly);
  });
  es.addEventListener('lcd', (e) => showLCD(JSON.parse(e.data)));
  es.addEventListener('activity', (e) => showActivity(JSON.parse(e.data)));
  es.addEventListener('receipt', (e) => { const r = JSON.parse(e.data); activeReceipt(r); addGesture(r); goReceipt(r); });
  es.addEventListener('predict', (e) => onPredict(JSON.parse(e.data)));
  es.addEventListener('predict_end', (e) => onPredictEnd(JSON.parse(e.data)));
  es.addEventListener('map', (e) => updateMap(JSON.parse(e.data)));
  es.addEventListener('map_progress', (e) => {
    const p = JSON.parse(e.data);
    mapProgress(p);
  });
  es.addEventListener('backups', (e) => backupsEvent(JSON.parse(e.data)));
  es.addEventListener('pc_load', (e) => { ui.loadApps = JSON.parse(e.data).apps; showLoad(); });
  es.addEventListener('usb', (e) => { const d = JSON.parse(e.data); ui.irq = d.irq_s; ui.irqHigh = d.high; ui.loadApps = d.apps; showLoad(); });
  es.addEventListener('log', (e) => { const l = JSON.parse(e.data); log(l.level, l.text, l.t); });
  es.addEventListener('settings', (e) => applySettings(JSON.parse(e.data)));
  es.addEventListener('link', (e) => {
    const v = JSON.parse(e.data).rtt;
    ui.link.push(v); if (ui.link.length > 40) ui.link.shift();
    $('m-link').textContent = `${Math.round(v)} ms`; spark('s-link', ui.link);
  });
  es.addEventListener('cpu', (e) => {
    const v = JSON.parse(e.data).pct;
    ui.cpu.push(v); if (ui.cpu.length > 40) ui.cpu.shift();
    $('m-cpu').textContent = `${v} %`; spark('s-cpu', ui.cpu, 100);
  });
  es.addEventListener('gh', (e) => ghEvent('view', JSON.parse(e.data)));
  es.addEventListener('gh_busy', (e) => ghEvent('busy', JSON.parse(e.data)));
  es.addEventListener('gh_new', (e) => ghEvent('new', JSON.parse(e.data)));
  es.onerror = () => { showStatus('offline', 'The bridge (pc_control.py) is not answering.'); };
}

// ------------------------------------------------------------------ controls
const viewSwitch = document.createElement('button');
viewSwitch.id = 'saved-view';
viewSwitch.className = 'btn';
viewSwitch.hidden = true;
viewSwitch.onclick = () => { if (!ui.inputOn && ui.inputReady && !ui.mapCounts?.running) changeView(!saved); };
$('pred-line').append(viewSwitch);
$('pred-text').setAttribute('role', 'status');
$('sw-input').onclick = async () => {
  const button = $('sw-input');
  if (button.disabled) return;
  button.disabled = true;
  const enable = !ui.inputOn;
  ui.switching = true;
  ui.inputReady = false;
  ui.inputOn = false;
  changeView(false);
  $('pred-text').textContent = enable ? 'Switching to Active…' : 'Switching to Safe…';
  try {
    const result = await post('/api/settings', { input_on: enable });
    applySettings(result);
  } catch (e) {
    log('error', e.message);
    try {
      applySettings(await get('/api/snapshot'));
    } catch {
      ui.inputOn = false;
      $('input-mode').textContent = 'Unknown';
      changeView(false);
      $('pred-text').textContent = 'Input change unconfirmed. Watch only.';
    }
  } finally {
    ui.switching = false;
    button.disabled = !!ui.mapCounts?.running;
  }
};
$('sw-awake').onclick = () => setSetting('keep_awake', !ui.keepAwake);
$('b-wake').onclick = () => act({ kind: 'wake' });
$('auto-swipe-start').onclick = () => runAutoSwipe($('auto-swipe-preset').value);
$('auto-swipe-stop').onclick = () => stopAutoSwipe();
$('b-reconnect').onclick = () => post('/api/reconnect').catch((e) => log('error', e.message));
// Help on hover and keyboard focus. Screen readers use the same text.
const controls = $('tab-remote');
// Keep each preference group independent of the outer panel and of the setting values.
for (const group of document.querySelectorAll('#remote-options details')) {
  group.open = localStorage.getItem(group.id) === 'open';
  group.addEventListener('toggle', () => localStorage.setItem(group.id, group.open ? 'open' : 'closed'));
}

const controlTip = document.createElement('div');
controlTip.className = 'control-tip';
controlTip.setAttribute('role', 'tooltip');
controlTip.hidden = true;
document.body.append(controlTip);
let tipTimer;
function hideControlTip() {
  clearTimeout(tipTimer);
  controlTip.hidden = true;
}
function showControlTip(e) {
  const el = e.target.closest('[aria-description]');
  if (!el || el.contains(e.relatedTarget)) return;
  hideControlTip();
  if (e.type === 'focusin' && !el.matches(':focus-visible')) return;
  tipTimer = setTimeout(() => {
    if (!el.getClientRects().length) return;
    controlTip.textContent = el.getAttribute('aria-description');
    controlTip.hidden = false;
    const rect = el.getBoundingClientRect();
    const x = Math.min(rect.left, innerWidth - controlTip.offsetWidth - 8);
    const below = rect.bottom + 6;
    const y = below + controlTip.offsetHeight < innerHeight - 6 ? below : rect.top - controlTip.offsetHeight - 6;
    controlTip.style.left = Math.max(8, x) + 'px';
    controlTip.style.top = Math.max(6, y) + 'px';
  }, e.type === 'focusin' ? 0 : 400);
}
controls.addEventListener('pointerover', showControlTip);
controls.addEventListener('focusin', showControlTip);
controls.addEventListener('pointerout', (e) => {
  if (!e.target.closest('[aria-description]')?.contains(e.relatedTarget)) hideControlTip();
});
controls.addEventListener('focusout', hideControlTip);
document.addEventListener('pointerdown', hideControlTip);
document.addEventListener('scroll', hideControlTip, true);
window.addEventListener('blur', hideControlTip);
window.addEventListener('resize', hideControlTip);

// Hub-wide settings. Reading is explicit, and only Apply can request a change.
const hubServices = {
  ir: { label: 'IR', tip: 'This stops IR on the remote, Hub and wired blasters. It also affects other paired screen remotes. Check again after restarting.' },
  rf: { label: 'RF', tip: 'Paired remotes will disconnect. Set IR first. RF is needed to confirm the infrared setting on the remote.' },
  bt: { label: 'Bluetooth', tip: 'Bluetooth devices will disconnect. They may take a few seconds to reconnect when you switch it back on.' },
};
const serviceNote = $('service-note');
const serviceConfirm = $('service-confirm');
let serviceState = null;
let pendingService = null;
let readingServices = false;

function renderServices() {
  $('read-services').disabled = readingServices || !!pendingService;
  $('read-services').textContent = readingServices ? 'Checking…' : serviceState ? 'Refresh' : 'Check Hub';
  for (const [id, info] of Object.entries(hubServices)) {
    const btn = $('svc-' + id);
    const current = serviceState?.[id];
    const known = typeof current === 'boolean';
    btn.setAttribute('aria-disabled', String(!known || readingServices || !!pendingService));
    if (known) btn.setAttribute('aria-pressed', String(current));
    else btn.removeAttribute('aria-pressed');
    const unknown = id === 'ir' && serviceState?.ir_note ? 'Unconfirmed' : serviceState ? 'Unavailable' : '—';
    btn.querySelector('span').textContent = known ? (current ? 'On' : 'Off') : unknown;
    let help = 'Click Check Hub to read the current setting.';
    if (known) help = current ? info.tip : 'Enable ' + info.label + ' on this Hub for everyone.';
    else if (serviceState) help = 'This Hub does not report ' + info.label + ' status.';
    if (id === 'ir' && !known) {
      help = serviceState?.ir_note || 'Independent IR requires compatible firmware on the remote and Hub. Check Hub to detect it.';
    }
    btn.setAttribute('aria-description', help);
  }
}

async function readServices(change = {}) {
  readingServices = true;
  serviceConfirm.hidden = true;
  pendingService = null;
  serviceNote.textContent = '';
  serviceNote.classList.remove('error');
  renderServices();
  try {
    serviceState = await post('/api/hub/services', change);
    if (change.service) serviceNote.textContent = hubServices[change.service].label + (change.enabled ? ' enabled.' : ' disabled.');
  } catch (err) {
    serviceState = null;
    serviceNote.textContent = err.message;
    serviceNote.classList.add('error');
  } finally {
    readingServices = false;
    renderServices();
  }
}

$('read-services').onclick = () => readServices();
renderServices();
for (const [service, info] of Object.entries(hubServices)) {
  const btn = $('svc-' + service);
  btn.onclick = () => {
    if (btn.getAttribute('aria-disabled') === 'true') return;
    const enabled = !serviceState[service];
    pendingService = { address: serviceState.address, service, enabled };
    const action = (enabled ? 'Enable ' : 'Disable ') + info.label;
    $('service-question').textContent = action + ' on ' + serviceState.address + '? ' +
      (enabled ? 'This affects everyone using this Hub.' : info.tip);
    $('service-apply').textContent = action;
    serviceNote.textContent = '';
    serviceConfirm.hidden = false;
    renderServices();
    $('service-cancel').focus();
  };
}
$('service-cancel').onclick = () => {
  const target = pendingService.service;
  pendingService = null;
  serviceConfirm.hidden = true;
  renderServices();
  $('svc-' + target).focus();
};
$('service-apply').onclick = () => { if (pendingService) readServices(pendingService); };

$('go').onchange = () => {
  $('go-hint').textContent = '';
  $('go-index').hidden = $('go').value !== 'device';
};
$('b-go').onclick = () => {
  const dest = $('go').value;
  $('jump-menu').hidePopover();
  act(dest === 'device' ? { kind: 'go', dest, index: Number($('go-index').value) || 0 } : { kind: 'go', dest });
};
for (const seg of document.querySelectorAll('.seg[data-setting]')) {
  seg.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setSetting(seg.dataset.setting, b.dataset.v); });
}
// Save the selected LCD source. Copy stays at the remote's native resolution.
const shotMenu = $('shot-menu');
const shotHost = window.chrome?.webview;
let canBrowseShots = false;

function showShotSettings() {
  const scale = ui.settings.shot_scale || '1';
  const folder = ui.settings.shots_dir || ui.defaultShotsDir || 'shots';
  for (const button of shotMenu.querySelectorAll('[data-scale]')) {
    button.setAttribute('aria-pressed', button.dataset.scale === scale);
  }
  $('shot-folder').textContent = `Save to: ${folder}`;
  $('b-shot').title = `Save PNG at ${scale}× to ${folder}`;
}

function placeShotMenu() {
  if (!shotMenu.matches(':popover-open')) return;
  const r = $('b-shot').getBoundingClientRect();
  const { offsetWidth: w, offsetHeight: h } = shotMenu;
  shotMenu.style.left = `${Math.max(4, Math.min(r.left, innerWidth - w - 4))}px`;
  const top = r.bottom + h + 8 <= innerHeight ? r.bottom + 4 : r.top - h - 4;
  shotMenu.style.top = `${Math.max(4, top)}px`;
}

shotMenu.ontoggle = () => {
  if (!shotMenu.matches(':popover-open')) return;
  placeShotMenu();
  shotMenu.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
};
addEventListener('resize', placeShotMenu);
document.addEventListener('scroll', placeShotMenu, true);

async function changeShotSetting(setting) {
  shotMenu.hidePopover();
  $('shot-options').focus();
  try {
    await post('/api/settings', setting);
    Object.assign(ui.settings, setting);
    showShotSettings();
  } catch (err) { log('warn', err.message); }
}

for (const button of shotMenu.querySelectorAll('[data-scale]')) {
  button.onclick = () => changeShotSetting({ shot_scale: button.dataset.scale });
}
shotHost?.addEventListener('message', ({ data }) => {
  if (data.type === 'host') canBrowseShots = !!data.pickShotsFolder;
  if (data.type === 'shotsFolder' && data.folder) changeShotSetting({ shots_dir: data.folder });
  if (data.type === 'shotsFolderError') log('warn', data.message);
});
$('shot-browse').onclick = () => {
  const folder = ui.settings.shots_dir || '';
  shotMenu.hidePopover();
  if (canBrowseShots) {
    shotHost.postMessage({ type: 'pickShotsFolder', folder: folder || ui.defaultShotsDir });
  } else {
    const path = prompt('Full screenshot folder path (leave blank for the default)', folder);
    if (path !== null) changeShotSetting({ shots_dir: path.trim().replace(/^"|"$/g, '') });
  }
};
$('shot-open').onclick = () => {
  shotMenu.hidePopover();
  post('/api/shot/open').catch((err) => log('warn', err.message));
};
$('b-shot').onclick = async () => {
  try {
    const result = saved
      ? await post('/api/shot', savedPixels, 'application/octet-stream')
      : await post('/api/shot');
    log('info', `saved ${result.path}`);
  } catch (err) { log('warn', err.message); }
};
$('b-copy').onclick = () => {
  if (!screenCanvas) return;
  const png = new Promise((resolve, reject) => {
    screenCanvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Could not encode the LCD')));
  });
  navigator.clipboard.write([new ClipboardItem({ 'image/png': png })])
    .then(() => log('info', 'screenshot copied (240×320)')).catch((e) => log('warn', `copy failed: ${e.message}`));
};
$('b-refresh').onclick = () => post('/api/refresh').catch((e) => log('warn', e.message));
$('b-clear').onclick = () => { $('log').replaceChildren(); };
$('b-uilog').onclick = async () => {
  try {
    const r = await fetch(`/api/log?t=${encodeURIComponent(TOKEN)}&n=40`);
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    log('info', '── remote_ui log (last 40 lines) ──');
    for (const l of d.lines) log('ui', l, ' ');
  } catch (e) { log('warn', e.message); }
};

// ------------------------------------------------------------------ collapsible panels
// Every panel's heading opens and closes it, like the Screen settings section; the window remembers.
function makeCollapsible() {
  const closed = new Set(JSON.parse(localStorage.getItem('closed-panels') || '[]'));
  const save = () => localStorage.setItem('closed-panels', JSON.stringify([...closed]));
  for (const panel of document.querySelectorAll('.tab-body .panel')) {
    const h = panel.querySelector(':scope > h3');
    if (!h) continue;
    const key = h.dataset.key || h.firstChild.textContent || '';
    const name = (panel.closest('.tab-body').id + ':' + key.trim()).toLowerCase();
    h.classList.add('toggle');
    h.setAttribute('role', 'button');
    h.setAttribute('aria-expanded', closed.has(name) ? 'false' : 'true');
    panel.classList.toggle('closed', closed.has(name));
    h.addEventListener('click', (e) => {
      if (e.target.closest('button, a, input, select')) return;   // links in the heading still work
      const shut = panel.classList.toggle('closed');
      h.setAttribute('aria-expanded', shut ? 'false' : 'true');
      if (shut) closed.add(name); else closed.delete(name);
      save();
    });
  }
  // the Screen settings section (a <details>) is remembered the same way
  const map = $('map-sec');
  if (localStorage.getItem('map-open') === '1') map.open = true;
  map.addEventListener('toggle', () => localStorage.setItem('map-open', map.open ? '1' : '0'));
}
makeCollapsible();

function reorderSections(stack) {
  const key = 'remote-section-order';
  const sections = [...stack.children];
  let order;
  try { order = JSON.parse(localStorage.getItem(key)); } catch {}
  if (Array.isArray(order)) {
    const byId = new Map(sections.map(section => [section.id, section]));
    for (const id of order) {
      const section = byId.get(id);
      if (!section) continue;
      stack.append(section);
      byId.delete(id);
    }
    stack.append(...byId.values());
  }
  const save = () => localStorage.setItem(key, JSON.stringify([...stack.children].map(section => section.id)));
  let dragged, marker;

  function clearMarker() {
    marker?.classList.remove('drop-before', 'drop-after');
    marker = null;
  }

  function finishDrag() {
    clearMarker();
    dragged?.classList.remove('section-dragging');
    dragged = null;
  }

  function insertionPoint(y) {
    return [...stack.children].find(section => {
      if (section === dragged) return false;
      const { top, height } = section.getBoundingClientRect();
      return y < top + height / 2;
    }) || null;
  }

  for (const section of sections) {
    const heading = section.querySelector('h3, summary');
    const handle = document.createElement('button');
    handle.type = 'button';
    handle.className = 'section-handle';
    handle.draggable = true;
    handle.title = 'Drag to reorder, or use Up and Down';
    handle.setAttribute('aria-label', 'Move ' + heading.firstChild.textContent.trim());
    handle.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown');
    heading.append(handle);
    handle.addEventListener('click', e => e.preventDefault());
    handle.addEventListener('dragstart', e => {
      dragged = section;
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', section.id);
      section.classList.add('section-dragging');
    });
    handle.addEventListener('dragend', finishDrag);
    handle.addEventListener('keydown', e => {
      if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
      e.preventDefault();
      e.stopPropagation();
      const up = e.key === 'ArrowUp';
      const neighbor = up ? section.previousElementSibling : section.nextElementSibling;
      if (!neighbor) return;
      stack.insertBefore(section, up ? neighbor : neighbor.nextElementSibling);
      handle.focus();
      save();
    });
  }
  stack.addEventListener('dragover', e => {
    if (!dragged) return;
    e.preventDefault();
    clearMarker();
    const before = insertionPoint(e.clientY);
    if (before === dragged.nextElementSibling) {
      e.dataTransfer.dropEffect = 'none';
      return;
    }
    e.dataTransfer.dropEffect = 'move';
    marker = before || stack.lastElementChild;
    marker.classList.add(before ? 'drop-before' : 'drop-after');
  });
  stack.addEventListener('dragleave', e => {
    if (!stack.contains(e.relatedTarget)) clearMarker();
  });
  stack.addEventListener('drop', e => {
    if (!dragged) return;
    e.preventDefault();
    const before = insertionPoint(e.clientY);
    if (before !== dragged.nextElementSibling) {
      stack.insertBefore(dragged, before);
      save();
    }
    finishDrag();
  });
}
reorderSections($('remote-sections'));

// Pane height is independent of row count. The log fills spare space until resized.
function resizeHistory(box, label, container = box) {
  const grip = document.createElement('div');
  grip.className = 'resize-grip';
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'horizontal');
  grip.setAttribute('aria-label', 'Resize ' + label);
  grip.setAttribute('aria-controls', box.id);
  grip.setAttribute('aria-valuemin', '88');
  grip.setAttribute('aria-valuemax', '1200');
  grip.title = 'Drag or use Up and Down to resize. Double-click or press Home to reset.';
  grip.tabIndex = 0;
  container.append(grip);
  const key = 'height:' + box.id;
  function size(px) {
    const value = Math.min(1200, Math.max(88, Math.round(px)));
    box.style.setProperty('--panel-height', value + 'px');
    box.classList.add('custom');
    grip.setAttribute('aria-valuenow', value);
  }
  function save() {
    localStorage.setItem(key, String(box.offsetHeight));
  }
  function reset() {
    box.classList.remove('custom');
    box.style.removeProperty('--panel-height');
    localStorage.removeItem(key);
  }
  const saved = Number(localStorage.getItem(key));
  if (saved) size(saved);
  new ResizeObserver(() => {
    if (box.offsetHeight) grip.setAttribute('aria-valuenow', box.offsetHeight);
  }).observe(box);
  let start;
  grip.addEventListener('pointerdown', (e) => {
    if (!e.isPrimary || e.button !== 0) return;
    grip.setPointerCapture(e.pointerId);
    start = { y: e.clientY, height: box.offsetHeight };
  });
  grip.addEventListener('pointermove', (e) => {
    if (start && grip.hasPointerCapture(e.pointerId)) size(start.height + e.clientY - start.y);
  });
  grip.addEventListener('lostpointercapture', () => {
    if (start && box.classList.contains('custom')) save();
    start = null;
  });
  grip.addEventListener('dblclick', reset);
  grip.addEventListener('keydown', (e) => {
    if (e.key === 'Home') reset();
    else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      size(box.offsetHeight + (e.key === 'ArrowDown' ? 16 : -16));
      save();
    } else return;
    e.preventDefault();
    e.stopPropagation();   // Keep arrow presses out of the 950 keyboard handler.
  });
}
resizeHistory($('gesture-panel'), 'Gesture log');
resizeHistory($('log-panel'), 'System log');
const mapPanel = $('map-sec');
const pageList = mapPanel.querySelector('.sec-body');
pageList.id = 'map-table';
resizeHistory(pageList, 'cached pages', mapPanel);


// ------------------------------------------------------------------ tabs
function selectTab(name) {
  if (name !== 'remote') stopAutoSwipe();
  $('jump-menu').hidePopover();
  shotMenu.hidePopover();
  if ($('controls-keys').matches(':popover-open')) $('controls-keys').hidePopover();
  hideControlTip();
  if (pendingService) {
    pendingService = null;
    serviceConfirm.hidden = true;
    renderServices();
  }
  document.body.dataset.tab = name;
  for (const b of document.querySelectorAll('.tabs [data-tab]')) b.setAttribute('aria-selected', b.dataset.tab === name ? 'true' : 'false');
  $('tab-remote').hidden = name !== 'remote';
  updateAutoSwipeControls();
  $('tab-github').hidden = name !== 'github';
  $('tab-backups').hidden = name !== 'backups';
  $('tab-setup').hidden = name !== 'setup';
  setupTab(name === 'setup');
  localStorage.setItem('tab', name);
}
document.querySelector('.tabs').addEventListener('click', (e) => { const b = e.target.closest('[data-tab]'); if (b) selectTab(b.dataset.tab); });
// A fault in a side tab must never stop the remote from loading.
for (const [name, init] of [['GitHub', () => initGitHub({ post, log, selectTab })],
  ['Backups', () => initBackups({ post, log, selectTab, token: TOKEN })],
  ['Setup', () => initSetup({ post, get, log, selectTab })]]) {
  try { init(); } catch (e) { log('error', `${name} tab: ${e.message}`); console.error(e); }
}
selectTab(['github', 'backups', 'setup'].includes(localStorage.getItem('tab')) ? localStorage.getItem('tab') : 'remote');


// Keyboard: the remote's keys while the window has focus and the Remote tab is showing.
const KB = { a: ['Activities', 364], d: ['Devices', 102], ArrowUp: ['Up', 103], ArrowDown: ['Down', 108],
  ArrowLeft: ['Left', 105], ArrowRight: ['Right', 106], Enter: ['OK', 352], Escape: ['Exit', 174], m: ['Menu', 139] };
const kbDown = new Map();
addEventListener('keydown', (e) => {
  if ($('controls-keys').matches(':popover-open') || $('jump-menu').matches(':popover-open')) return;
  if (e.key === 'Escape' && !controlTip.hidden && !pendingService) {
    hideControlTip();
    e.preventDefault();
    return;
  }
  if (e.key === 'Escape' && pendingService && document.body.dataset.tab === 'remote') {
    hideControlTip();
    $('service-cancel').click();
    e.preventDefault();
    return;
  }
  if (e.target.closest?.('.resize-grip, .section-handle, #saved-view')) return;
  if (pendingService || (e.key === 'Enter' && e.target.closest?.('#tab-remote button, #tab-remote summary'))) return;
  if (e.target.closest && e.target.closest('select, input, textarea') || e.ctrlKey || e.altKey || e.metaKey) return;
  if (document.body.dataset.tab !== 'remote') return;
  if (ui.mapCounts?.running) return;
  if (shotMenu.matches(':popover-open') || (e.key === 'Enter' && e.target.closest?.('.shot-split'))) return;
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (k === 'w' && !e.repeat) { act({ kind: 'wake' }); return; }
  if (!KB[k]) return;
  e.preventDefault();
  if (!e.repeat && !kbDown.has(k)) kbDown.set(k, performance.now());
  if (saved && k.startsWith('Arrow') && kbDown.has(k)) sendKey(KB[k], 60);
});
addEventListener('keyup', (e) => {
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (!kbDown.has(k)) return;
  const ms = Math.max(60, Math.min(MAX_MS, Math.round(performance.now() - kbDown.get(k))));
  kbDown.delete(k);
  if (saved && k.startsWith('Arrow')) return;
  sendKey(KB[k], ms);
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) stopAutoSwipe();
  updateAutoSwipeControls();
  setSetting('visible', !document.hidden);
});

connectEvents();
