// ng-pc's welcome setup: one step at a time, in order. Each step shows what was checked and
// found (green check and details) and waits for Next; it never moves on by itself. Steps that
// can wait have Later, which says where that setting lives. The bridge does every check
// (GET /api/setup, local and read-only); this only shows them and sends what you click.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
let api = null;          // { post, get, log, selectTab }
let view = null;         // the bridge's last answer
let at = 0;              // index of the step shown
let open = false;
let poll = null;
let hubs = null;         // Hubs found on the network: null = not looked yet, 'looking', or a list
let note = '';           // a one-off result line under the step (install result, errors)
let busy = false;
let drawn = '';          // what the shown step was drawn from: redraw only when it changes, so typing is never wiped

const ICON = {
  key: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3M15 8l2 2"/></svg>',
  usb: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="20" r="2"/><path d="M12 18V3M9 6l3-3 3 3M12 14l-5-3V8M12 12l5-3V7"/><rect x="15.5" y="5" width="3" height="2.5"/><circle cx="7" cy="7" r="1.2"/></svg>',
  check: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7"/></svg>',
  eye: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
};

const box = (kind, icon, html) => `<div class="su-box ${kind}"><i>${ICON[icon]}</i><div>${html}</div></div>`;
const okBox = (html) => box('ok', 'check', html);

export function initSetup(opts) {
  api = opts;
  $('su-next').onclick = next;
  $('su-back').onclick = () => { if (at > 0) { at--; note = ''; render(); } };
  $('su-later').onclick = later;
  $('su-close').onclick = close;
  $('su-resume').onclick = () => show(firstLeft());
  $('b-setup').onclick = () => show(0);
  $('su-body').addEventListener('click', onBodyClick);
  refresh().then(() => { if (view && !view.seen) show(0); });
  setInterval(() => { if (!open) refresh(); }, 15000);
}

async function refresh() {
  try { view = await api.get('/api/setup'); } catch (e) { return; }
  resumeLine();
  if (open) render(true);
}

function steps() { return view ? view.steps : []; }
// Waiting for USB is connection status. Only prompt for steps that need action.
function needsAction(step) { return step.state === 'missing'; }

function firstLeft() {
  const i = steps().findIndex(needsAction);
  return i < 0 ? steps().length - 1 : i;
}

function resumeLine() {
  if (!view) return;
  const n = steps().filter(needsAction).length;
  $('su-line').hidden = !view.seen || n === 0 || open;
  $('su-left').textContent = `${n} step${n === 1 ? '' : 's'} left`;
}

export function show(index) {
  at = Math.max(0, Math.min(index ?? 0, steps().length - 1));
  open = true; note = '';
  $('setup').hidden = false;
  document.body.classList.add('setup-open');   // the GitHub pane hides while setup covers the console
  window.dispatchEvent(new Event('resize'));
  clearInterval(poll);
  poll = setInterval(refresh, 1500);   // local checks only: the key file, the USB link, settings
  render();
}

function close() {
  open = false;
  $('setup').hidden = true;
  document.body.classList.remove('setup-open');
  window.dispatchEvent(new Event('resize'));
  clearInterval(poll);
  if (view && !view.seen) api.post('/api/setup', { op: 'seen' }).then((v) => { view = v; resumeLine(); }).catch(() => {});
  resumeLine();
}

async function later() {
  const s = steps()[at];
  try { view = await api.post('/api/setup', { op: 'later', step: s.id }); } catch (e) { api.log('warn', e.message); }
  at++; note = ''; render();
}

async function next() {
  const s = steps()[at];
  if (s.id === 'done') { await api.post('/api/setup', { op: 'seen' }).then((v) => { view = v; }).catch(() => {}); close(); return; }
  if (s.later && s.state === 'ok') api.post('/api/setup', { op: 'now', step: s.id }).catch(() => {});
  at++; note = ''; render();
}

// Next is offered once a step is done, or when it has nothing to do yet only because an
// earlier step was put off. Otherwise the way past a step is Later.
function canNext(s) {
  if (s.state === 'ok' || s.state === 'view_only') return true;
  if (s.id === 'helper' && s.state === 'waiting') return true;   // follows the remote step
  return false;
}

function render(onlyIfChanged) {
  const all = steps();
  if (!all.length) return;
  const s = all[at];
  const stamp = JSON.stringify([at, s, all.map((x) => x.state + (x.later ? '*' : '')), view.installing, busy, note, hubs]);
  if (onlyIfChanged && stamp === drawn) return;
  drawn = stamp;
  const real = all.filter((x) => x.id !== 'done');
  $('su-bar').innerHTML = real.map((x, i) => `<span class="${i === at ? 'now' : x.state === 'ok' || x.state === 'view_only' ? 'ok' : x.later ? 'later' : ''}"></span>`).join('');
  $('su-count').textContent = s.id === 'done' ? 'All steps' : `Step ${at + 1} of ${real.length}`;
  $('su-title').textContent = s.title;
  $('su-body').innerHTML = body(s) + (note ? `<p class="su-note">${note}</p>` : '');
  const last = s.id === 'done';
  $('su-back').hidden = at === 0;
  $('su-later').hidden = last || !s.can_later || s.state === 'ok' || s.state === 'view_only';
  $('su-next').hidden = !last && !canNext(s);
  $('su-next').textContent = last ? 'Finish' : s.state === 'view_only' ? 'Continue (view only)' : 'Next';
  $('su-where').textContent = last ? 'Setup is in Control panel › Setup' : s.state === 'ok' || s.state === 'view_only' ? '' : `Later: ${s.where}`;
  if (s.id === 'hub' && s.state !== 'ok' && hubs === null) findHubs();
}

function body(s) {
  switch (s.id) {
    case 'key':
      if (s.state === 'ok') return okBox(`${esc(s.detail)}<div class="su-dim">${esc(s.path)}</div>`);
      return box('amb', 'key', '<b>Harmony-NG key required for communication with your remote.</b>') +
        `<ol class="su-ol"><li>Install Harmony-NG on your Hub and remote first.</li>
          <li>Return to this screen: ng-pc will automatically register your key.</li></ol>
        <div class="btns"><button class="btn su-blue" data-op="open_guide">Open Harmony-NG's install guide</button>
          <button class="btn" data-op="key_file_show">I have a key file</button></div>
        <div class="row2 su-keyfile" hidden><input id="su-key-path" class="txt" placeholder="C:\\Users\\you\\.ssh\\harmony_owner_ed25519">
          <button class="btn" data-op="key_file">Use this key</button></div>
        ${s.detail ? `<p class="su-dim">${esc(s.detail)}</p>` : ''}
        <p class="su-dim">ng-pc looks for <code>harmony_owner_ed25519</code> in ${esc(s.folder || 'your .ssh folder')} and checks again every few seconds.</p>`;
    case 'remote':
      if (s.state === 'ok') return okBox(esc(s.detail));
      if (s.hostkey) return box('amb', 'key', "<b>This remote's key isn't the one recorded for it.</b>") +
        `<p>That's expected if you re-installed Harmony-NG on your remote, or plugged in a different remote.
          Only your remote answers here, over its own USB cable.</p>
        <div class="btns"><button class="btn primary" data-op="trust_key">Trust this remote's new key</button></div>`;
      return `<div class="su-plug"><i>${ICON.usb}</i><div><div>Connect your remote via USB</div>
          <div class="su-dim">Now or later. This step ticks itself when it connects.</div></div></div>
        <p class="su-dim">${s.link ? 'The USB link is up; connecting to the remote…'
          : "Nothing happens? Wake the remote's screen and check the cable carries data, not just charge."}</p>`;
    case 'helper':
      if (s.state === 'ok') return okBox(esc(s.detail));
      if (s.usb_client) return `<p>${esc(s.detail)}</p>
        <div class="btns"><button class="btn su-blue" data-op="open_guide">Open Harmony-NG's install guide</button></div>`;
      if (s.state === 'waiting') return `<p class="su-dim">${esc(s.detail)}</p>`;
      if (s.state === 'view_only') return box('amb', 'eye', '<b>View only on this remote.</b>') + `<p>${esc(s.detail)}</p>
        <p class="su-dim">Everything else in ng-pc works: the screen, Hub and remote backups, and GitHub.</p>`;
      return `<p>${esc(s.detail)}</p>
        <div class="btns"><button class="btn primary" data-op="install_helper" ${view.installing || busy ? 'disabled' : ''}>${view.installing || busy ? 'Installing…' : 'Install'}</button></div>
        <p class="su-dim">About 160 KB, checked on the remote before it's used. Nothing else on the remote changes.</p>`;
    case 'hub':
      if (s.state === 'ok') return okBox(esc(s.detail)) + '<p class="su-dim">To use another Hub: Backups tab › Hub › Address.</p>';
      return hubBody();
    case 'hub_backups':
      if (s.state === 'ok') return okBox(esc(s.detail));
      if (s.needs_hub) return '<p>Hub backups need your Hub first (the step before this one).</p>';
      return `<p>ng-pc can back up your Hub's settings every day, if they changed. It needs an administrator access token from the Hub's web app.</p>
        <ol class="su-ol"><li><button class="link" data-op="open_hub">Open the Hub's web app</button> and sign in as an administrator.</li>
          <li><b>Settings › Users and access › Access tokens › Make an access token</b>, role <b>Administrator</b>.</li>
          <li>Paste the token (it starts with <code>pat_</code>) here:</li></ol>
        <div class="row2"><input id="su-token" class="txt" type="password" placeholder="pat_…"><button class="btn primary" data-op="token">Save</button></div>
        <p class="su-dim">Stored encrypted for your Windows user, and never shown again.</p>`;
    case 'backups_folder':
      return okBox(`Backups go to <b>${esc(s.detail)}</b>${s.default ? ' (the default)' : ''}.`) +
        `<div class="row2"><input id="su-root" class="txt" placeholder="another folder"><button class="btn" data-op="root">Change</button></div>`;
    case 'github':
      if (s.state === 'ok') return okBox(esc(s.detail));
      return `<p>Sign in to GitHub once, on the GitHub page inside ng-pc, to see your pull requests and notifications. Your password and codes go straight to GitHub; ng-pc never sees them.</p>
        <div class="btns"><button class="btn primary" data-op="github">Sign in now</button></div>
        <p class="su-dim">Setup closes while you sign in. Come back with <b>Resume</b> at the top of the window.</p>`;
    case 'done':
      return '<ul class="su-sum">' + steps().filter((x) => x.id !== 'done').map((x) => {
        const good = x.state === 'ok' || x.state === 'view_only';
        return `<li class="${good ? 'okc' : 'ambc'}">${good ? '✓' : '○'} <span>${esc(x.title)}</span>
          <span class="su-dim">${x.state === 'view_only' ? 'view only' : good ? '' : esc(x.where)}</span></li>`;
      }).join('') + '</ul>';
  }
  return '';
}

function hubBody() {
  if (hubs === 'looking' || hubs === null) return '<p class="su-dim">Looking for Harmony-NG Hubs on your network…</p>';
  const list = hubs.map((h) => `<li><button class="btn" data-op="use_hub" data-url="${esc(h.url)}">Use this Hub</button>
      <b>${esc(h.name || 'Harmony Hub')}</b> <span class="su-dim">${esc(h.address)} · Harmony-NG ${esc(h.version || '?')}</span></li>`).join('');
  return (hubs.length ? `<p>Found on your network:</p><ul class="su-hubs">${list}</ul>`
    : '<p>No Harmony-NG Hub answered on this network.</p>') +
    `<div class="row2"><input id="su-hub" class="txt" placeholder="or type its address, e.g. 192.168.1.10"><button class="btn" data-op="hub_typed">Use</button>
      <button class="link" data-op="hub_search">Search again</button></div>`;
}

async function findHubs() {
  hubs = 'looking';
  try { hubs = (await api.get('/api/hubs')).hubs || []; } catch (e) { hubs = []; }
  if (open) render();
}

async function onBodyClick(e) {
  const b = e.target.closest('[data-op]');
  if (!b || busy) return;
  const op = b.dataset.op;
  const done = async (p) => { try { await p; note = ''; } catch (err) { note = `<span class="redc">${esc(err.message)}</span>`; } await refresh(); render(); };
  switch (op) {
    case 'open_guide': return api.post('/api/setup', { op: 'open_guide' }).catch((err) => api.log('warn', err.message));
    case 'key_file_show': document.querySelector('.su-keyfile').hidden = false; $('su-key-path').focus(); return;
    case 'key_file': return done(api.post('/api/setup', { op: 'key_file', path: $('su-key-path').value }));
    case 'trust_key': return done(api.post('/api/setup', { op: 'trust_key' }));
    case 'install_helper': {
      busy = true; render();
      try {
        const r = await api.post('/api/setup', { op: 'install_helper' });
        note = `<span class="okc">✓ ${esc(r.message)}</span>`;
      } catch (err) { note = `<span class="redc">${esc(err.message)}</span>`; }
      busy = false; await refresh(); render(); return;
    }
    case 'use_hub': return done(api.post('/api/settings', { hub_address: b.dataset.url }));
    case 'hub_typed': {
      let a = $('su-hub').value.trim();
      if (a && !/^https?:\/\//.test(a)) a = `http://${a}${/:\d+$/.test(a) ? '' : ':8089'}`;
      return done(api.post('/api/settings', { hub_address: a }));
    }
    case 'hub_search': hubs = null; return render();
    case 'open_hub': return api.post('/api/backups/open-hub').catch((err) => api.log('warn', err.message));
    case 'token': {
      const token = $('su-token').value; $('su-token').value = '';
      return done(api.post('/api/backups/token', { token }));
    }
    case 'root': return done(api.post('/api/settings', { backup_root: $('su-root').value }));
    case 'github': close(); api.selectTab('github'); $('gh-pane-home')?.click(); return;
  }
}
