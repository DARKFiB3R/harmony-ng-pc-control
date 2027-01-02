// Backups tab, the compact Backups panel, the screen map panel, the remap banner and Map the UI progress.
// The bridge does the work; this only shows it and sends what you click.

const $ = (id) => document.getElementById(id);
let api = null;
let lastMap = null, lastBackups = null, notifiedFor = '';

export function initBackups(opts) {
  api = opts;   // { post, log, selectTab, token }
  const run = (source, nameId) => api.post('/api/backups/run', { source, name: nameId ? $(nameId).value : '' })
    .then(() => { if (nameId) $(nameId).value = ''; }).catch((e) => api.log('warn', e.message));
  $('bk-hub-run').onclick = () => run('hub', 'bk-hub-name');
  $('bk-950-run').onclick = () => run('950', 'bk-950-name');
  $('bk-hub-open').onclick = () => api.post('/api/backups/open', { source: 'hub' }).catch((e) => api.log('warn', e.message));
  $('bk-950-open').onclick = () => api.post('/api/backups/open', { source: '950' }).catch((e) => api.log('warn', e.message));
  $('bk-mini-open').onclick = $('bk-950-open').onclick;
  $('bk-hub-addr-save').onclick = () => api.post('/api/settings', { hub_address: $('bk-hub-addr').value })
    .then(() => api.log('info', 'Hub address saved')).catch((e) => api.log('warn', e.message));
  $('bk-hub-token-save').onclick = () => {
    const token = $('bk-hub-token').value;
    $('bk-hub-token').value = '';
    api.post('/api/backups/token', { token }).catch((e) => api.log('warn', e.message));
  };
  $('bk-root-save').onclick = () => api.post('/api/settings', { backup_root: $('bk-root-in').value })
    .then(() => api.log('info', 'backup folder saved')).catch((e) => api.log('warn', e.message));
  $('bk-hub-app').onclick = () => {
    const a = (lastBackups && lastBackups.hub.address) || $('bk-hub-addr').value.trim();
    if (!a) { api.log('warn', 'save the Hub address first'); return; }
    api.post('/api/backups/open-hub').catch((e) => api.log('warn', e.message));
  };
  $('bk-token-help').addEventListener('toggle', () => { $('bk-token-help').dataset.touched = '1'; }, { once: false });
  $('bk-hub-token-forget').onclick = () => api.post('/api/backups/token', { forget: true }).catch((e) => api.log('warn', e.message));
  for (const id of ['bk-hub-list', 'bk-950-list']) {
    $(id).addEventListener('click', (e) => {
      const b = e.target.closest('button[data-del]');
      if (!b) return;
      if (!confirm(`Delete the backup ${b.dataset.del}? This removes the file.`)) return;
      api.post('/api/backups/delete', { source: b.dataset.src, id: b.dataset.del }).catch((err) => api.log('warn', err.message));
    });
  }
  // the screen map
  const mapRun = () => api.post('/api/map/run', {}).catch((e) => api.log('warn', e.message));
  $('map-run').onclick = () => mapRun();
  $('remap-now').onclick = () => mapRun();
  $('pred-remap').onclick = () => mapRun();
  $('map-stop').onclick = () => api.post('/api/map/stop').catch((e) => api.log('warn', e.message));
  $('remap-later').onclick = () => api.post('/api/map/later').catch((e) => api.log('warn', e.message));
  $('map-forget').onclick = () => {
    if (confirm('Forget every stored page and move? The map starts again from nothing.')) api.post('/api/map/forget').catch((e) => api.log('warn', e.message));
  };
  $('map-pages').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-key]');
    if (b) mapRun();
  });
  $('map-sec').addEventListener('toggle', () => { if ($('map-sec').open) loadPages(); });
}

let backupRevision = 0;
export function refresh() {
  if (!api) return;
  const revision = ++backupRevision;
  const q = `t=${encodeURIComponent(api.token)}`;
  fetch(`/api/backups?${q}`).then((r) => r.json()).then((v) => {
    // A slower pre-connect reply must not replace a newer status or backup event.
    if (revision === backupRevision) backupsEvent(v);
  }).catch((e) => api.log('warn', e.message));
}

function loadPages() {
  fetch(`/api/map?t=${encodeURIComponent(api.token)}`).then((r) => r.json()).then(drawPages).catch(() => {});
}

// ------------------------------------------------------------------ backups
const ago = (t) => {
  const s = Date.now() / 1000 - t;
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};
const when = (t) => new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const size = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

function row(cells) {
  const tr = document.createElement('tr');
  for (const c of cells) { const td = document.createElement('td'); if (c instanceof Node) td.append(c); else td.textContent = c; tr.append(td); }
  return tr;
}

function kindPill(m) {
  return el('span', m.kind === 'auto' ? 'pill' : 'pill man', m.kind === 'auto' ? 'auto' : (m.name || 'manual'));
}

function delBtn(source, m) {
  const b = el('button', 'link', 'delete');
  b.dataset.src = source; b.dataset.del = m.id;
  return b;
}

export function backupsEvent(v) {
  if (!v || !v.hub) return;
  backupRevision++;
  lastBackups = v;
  const hub = v.hub, rem = v['950'];
  if (document.activeElement !== $('bk-hub-addr')) $('bk-hub-addr').value = hub.address || '';
  const hubLast = hub.list[0];
  $('bk-hub-status').textContent = hub.busy ? 'backing up…'
    : hub.error ? `last try failed: ${hub.error}`
    : !hub.address || !hub.token_set ? `needs ${!hub.address ? 'the address' : ''}${!hub.address && !hub.token_set ? ' and ' : ''}${!hub.token_set ? 'an access token' : ''}`
    : hubLast ? `token set · last backup ${ago(hubLast.when)}` : 'token set · no backups yet';
  $('bk-hub-status').className = hub.error ? 'redc' : hub.busy ? 'ambc' : hubLast ? 'okc' : 'dimc';
  $('bk-token-help').open = !hub.token_set && !$('bk-token-help').dataset.touched;
  $('bk-hub-token').placeholder = hub.token_set ? 'saved (encrypted) · paste a new one to replace it' : "pat_… (an admin token from the Hub's web app)";
  $('bk-hub-run').disabled = !!hub.busy;
  const hl = $('bk-hub-list');
  hl.replaceChildren(...hub.list.map((m) => row([when(m.when), kindPill(m), size(m.bytes),
    m.changed == null ? '–' : m.changed.length ? m.changed.join(', ') : 'nothing', delBtn('hub', m)])));
  if (!hub.list.length) hl.append(row([el('span', 'dimc', 'no Hub backups yet'), '', '', '', '']));

  const remLast = rem.list[0];
  $('bk-950-status').textContent = rem.busy ? 'backing up…'
    : !rem.connected ? 'Remote disconnected'
    : rem.error ? `last try failed: ${rem.error}`
    : remLast ? `last backup ${ago(remLast.when)} · ${size(remLast.bytes)}${rem.changed ? ' · the remote changed since' : ''}`
    : 'no backups yet';
  $('bk-950-status').className = !rem.connected && !rem.busy ? 'dimc' : rem.error ? 'redc' : rem.busy || rem.changed ? 'ambc' : remLast ? 'okc' : 'dimc';
  $('bk-950-run').disabled = !!rem.busy || !rem.connected;
  const rl = $('bk-950-list');
  rl.replaceChildren(...rem.list.map((m) => row([when(m.when), kindPill(m), m.label || m.size, size(m.bytes), delBtn('950', m)])));
  if (!rem.list.length) rl.append(row([el('span', 'dimc', 'no 950 backups yet'), '', '', '', '']));
  $('bk-root').textContent = `Backups are saved in ${v.root} (hub\ and 950\ inside it). Leave the folder empty for the default.`;
  if (document.activeElement !== $('bk-root-in')) $('bk-root-in').value = v.root;
  $('bk-mini-root').textContent = v.root.replace(/^(.{3}).*(\\[^\\]+)$/, '$1…$2');

  // Summary and quick actions on the Backups tab.
  const mini = $('bk-mini');
  const sched = { daily: 'daily if changed', weekly: 'weekly if changed', off: 'automatic off', 'weekly+changes': 'weekly + after changes' };
  const autos = (list) => list.filter((m) => m.kind === 'auto').length;
  const line = (label, s, last, busy, err, n, keep, source, disabled) => {
    const b = el('button', 'btn', 'Back up now');
    b.disabled = !!busy || disabled;
    b.onclick = () => api.post('/api/backups/run', { source }).catch((e) => api.log('warn', e.message));
    return [el('b', '', label),
      el('span', disabled && !busy ? 'dimc' : err ? 'redc' : busy ? 'ambc' : last ? 'okc' : 'dimc',
        busy ? 'backing up…' : source === '950' && disabled ? 'Remote disconnected' : err ? 'last try failed' : last ? `${ago(last.when)} · ${sched[s] || s} · ${n} of ${keep}` : `none yet · ${sched[s] || s}`),
      b];
  };
  mini.replaceChildren(...line('Hub', hub.schedule, hubLast, hub.busy, hub.error, autos(hub.list), hub.keep, 'hub', !hub.address || !hub.token_set),
    ...line('950', rem.schedule, remLast, rem.busy, rem.error, autos(rem.list), rem.keep, '950', !rem.connected));
}

// ------------------------------------------------------------------ the screen map
export function mapEvent(st) {
  if (!st) return;
  lastMap = st;
  $('map-sum').textContent = `${st.theme_pages} page${st.theme_pages === 1 ? '' : 's'} for ${st.theme || 'this theme'} · ${st.moves} moves` +
    (st.stale ? ` · ${st.stale} may be out of date` : '');
  // Screen line: amber when out of date, with a Remap link
  const pm = $('pred-map');
  pm.textContent = `· map: ${st.theme_pages} page${st.theme_pages === 1 ? '' : 's'}` + (st.stale ? `, ${st.stale} may be out of date` : '');
  if (st.offline?.ready) {
    const p = st.offline;
    $('map-sum').textContent = pm.textContent = p.activities + ' activities · ' + p.devices + ' devices · ' + (p.theme || '950') + (p.stale ? ' · needs refresh' : ' · offline');
  }
  for (const id of ['map-run','remap-now','pred-remap']) $(id).disabled=!!st.running;
  const progress = $('map-line');
  if (st.running && progress.hidden) {
    $('map-text').textContent = 'Mapping in progress';
    $('map-bar').style.width = '0%';
  }
  progress.hidden = !st.running;
  pm.className = st.reasons.length ? 'ambc' : 'dimc';
  // Always reachable: "Remap" when something changed, "Map the UI" otherwise.
  $('pred-remap').hidden = !!st.running;
  $('pred-remap').textContent = 'Remap';
  // banner, unless put off with Later or mapping now
  const show = st.reasons.length && !st.later && !st.running;
  $('remap-banner').hidden = !show;
  $('remap-why').textContent = st.reasons.join(' ');
  // a Windows notification when the window is in the background (needs the GitHub tab's alert permission)
  const sig = st.reasons.join('|');
  if (show && sig !== notifiedFor && document.hidden && 'Notification' in window && Notification.permission === 'granted') {
    notifiedFor = sig;
    const n = new Notification('Remote pages may have changed', { body: st.reasons[0], tag: 'pcc-remap' });
    n.onclick = () => { window.focus(); n.close(); };
  }
  if ($('map-sec').open) loadPages();
}

export function mapProgress(p) {
  const line = $('map-line');
  if (!p.running) {
    line.hidden = true;
    if (p.offline) api.log(p.stopped ? 'warn' : 'info', p.message);
    else api.log('info', p.stopped ? `mapping stopped after ${p.i} of ${p.n} steps` : `mapping done: ${p.n} steps`);
    if ($('map-sec').open) loadPages();
    return;
  }
  line.hidden = false;
  $('map-text').textContent = p.label;
  $('map-bar').style.width = `${Math.round((100 * (p.i - 1)) / p.n)}%`;
  $('pred-remap').hidden = true;
  $('remap-banner').hidden = true;
}

function drawPages(st) {
  const tb = $('map-pages');
  if (st.offline?.ready) {
    tb.replaceChildren();
    tb.closest('table').hidden = true;
    return;
  }
  tb.closest('table').hidden = false;
  const pages = (st.pages_list || []).slice().sort((a, b) => a.label.localeCompare(b.label) ||
    a.key.localeCompare(b.key, undefined, { numeric: true }));
  tb.replaceChildren(...pages.map((p) => {
    const where = p.key.split('|')[1] || p.key;
    // Tell pages with the same name apart: which device or activity, and how far the list is scrolled.
    const bits = [];
    for (const part of where.split('/').slice(1)) {
      let m;
      if ((m = /^dev(\d+)$/.exec(part))) { if (!p.label.startsWith('Devices ›')) bits.push(`device ${Number(m[1]) + 1}`); }
      else if ((m = /^act(-?\d+)$/.exec(part)) && m[1] !== '-1') bits.push(`activity ${Number(m[1]) + 1}`);
      else if ((m = /^list(\d+)$/.exec(part)) && m[1] !== '0') bits.push(`scrolled ${m[1]} px`);
      else if ((m = /^menu(\d+)$/.exec(part))) bits.push('menu open');
      else if ((m = /^home(\d+)$/.exec(part))) bits.push(`home ${m[1]}`);
    }
    const label = el('span', '', p.label + (bits.length ? ` (${bits.join(', ')})` : ''));
    label.title = where;
    const age = el('span', p.stale ? 'ambc' : 'okc', p.stale ? `may be out of date (${p.stale})` : ago(p.seen));
    let act;
    if (p.route) { act = el('button', 'link', 'remap'); act.dataset.key = p.key; }
    else { act = el('span', 'dimc', 'no direct way'); act.title = 'Only pages a Go-to jump has reached can be remapped on their own; Remap checks all display files at once.'; }
    return row([label, age, act]);
  }));
  if (!pages.length) tb.append(row([el('span', 'dimc', 'nothing mapped for this theme yet'), '', '']));
}
