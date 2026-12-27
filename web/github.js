// GitHub tab of the PC Control window. Read-only: everything comes from the
// bridge's watcher (github_watch.py), links open in the normal browser.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

let post = null, log = null;
let view = null, sub = 'you', timelineFilter = 'alerts', hideNoise = true;
const openSecs = new Set(['ov-mine', 'ov-all', 'you-prs', 'you-alerts', 'col-maintainer', 'col-author', 'col-hardware', 'col-ready', 'iss-No reply yet']);
const testDevice = {};

export function ago(t) {
  if (!t) return '–';
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} d`;
}
const hours = (h) => (h == null ? '–' : h < 48 ? `${h} h` : `${(h / 24).toFixed(1)} d`);
const clock = (t) => { const d = new Date(t * 1000); return d.toDateString() === new Date().toDateString()
  ? d.toTimeString().slice(0, 5) : `${d.getDate()}/${d.getMonth() + 1}`; };

// ------------------------------------------------------------------ pieces
function ciChip(ci) {
  if (!ci) return '';
  const st = ci.state;
  const map = { passing: ['ok', 'CI passing'], failing: ['bad', `CI failing${ci.failed?.length ? ': ' + ci.failed.join(', ') : ''}`],
    running: ['amb', 'CI running'], approval: ['amb', 'CI waiting for approval'], none: ['', 'no CI yet'] };
  const [cls, text] = map[st] || ['', st];
  return `<a class="chip ${cls}" data-url="${esc(ci.url || ci.checks_url)}" title="Open the checks">${esc(text)}</a>`;
}
function reviewChip(r) {
  if (!r || r.state === 'none') return '<span class="chip">no review yet</span>';
  const map = { approved: ['ok', 'approved'], changes: ['bad', 'changes requested'], commented: ['cy', 'reviewed'] };
  const [cls, text] = map[r.state] || ['', r.state];
  return `<span class="chip ${cls}" title="${esc(r.by.join(', '))}">${text}${r.by.length ? ' · ' + esc(r.by.join(', ')) : ''}</span>`;
}
function areaChips(areas) {
  return (areas || []).map((a) => `<span class="chip ${a === '950' || a === 'hub' ? 'hw' : ''}">${a === '950' ? '950 remote' : a === 'hub' ? 'Hub' : esc(a)}</span>`).join('');
}
const WAIT = { you: ['you', 'next move: yours'], reviewer: ['cy', 'waiting on review'], merge: ['ok', 'ready to merge'], draft: ['', 'draft'] };

function prRow(p, opts = {}) {
  const labels = (p.labels || []).map((l) => `<span class="chip">${esc(l)}</span>`).join('');
  const conflict = p.mergeable === false ? '<span class="chip bad">conflicts with main</span>' : '';
  const stale = p.stale ? '<span class="chip amb">quiet 7 d+</span>' : '';
  const wait = p.waiting_on ? `<span class="chip ${WAIT[p.waiting_on][0]}">${WAIT[p.waiting_on][1]}</span>` : '';
  const over = p.overlaps?.length ? `<span title="Changes the same code files as these open PRs (docs and translations ignored)">shares code with ${p.overlaps.map((n) => '#' + n).join(', ')}</span>` : '';
  const size = p.changed_files != null ? `<span>${p.changed_files} files +${p.additions}/−${p.deletions}</span>` : '';
  const repo = p.repo !== view.me.upstream ? `<span class="chip cy">${esc(p.repo)}</span>` : '';
  return `<div class="pr ${p.mine ? 'mine' : ''} ${p.draft ? 'draft' : ''}">
    <div class="t"><span class="n">#${p.number}</span><a data-url="${esc(p.url)}" title="${esc(p.title)}">${esc(p.title)}</a></div>
    <div class="m">${wait}${repo}<span>${esc(p.user)}</span><span>updated ${ago(p.updated)} ago</span>${ciChip(p.ci)}${reviewChip(p.review)}${conflict}${stale}${labels}${opts.areas !== false ? areaChips(p.areas) : ''}${size}${over}</div>
    ${opts.extra || ''}</div>`;
}

function section(key, title, count, inner, hot) {
  return `<details class="sec" data-key="${esc(key)}" ${openSecs.has(key) ? 'open' : ''}><summary>${esc(title)}<b class="${hot ? 'redc' : ''}">${count}</b></summary>${inner}</details>`;
}
function tile(value, label, hot, title) {
  return `<div class="tile ${hot ? 'hot' : ''}" ${title ? `title="${esc(title)}"` : ''}><b>${esc(value ?? '–')}</b><span>${esc(label)}</span></div>`;
}
function evRow(e) {
  const what = e.number ? `#${e.number} ${e.title || ''}` : (e.title || '');
  return `<div class="ev ${e.level} ${e.read ? '' : 'unread'}"><span class="when" title="${new Date(e.at * 1000).toLocaleString()}">${clock(e.at)}</span><i class="dot"></i>
    <div class="txt">${e.url ? `<a data-url="${esc(e.url)}" data-id="${e.id}">${esc(e.text)}</a>` : esc(e.text)}${e.actor ? ` <span class="dimc">· ${esc(e.actor)}</span>` : ''}
    ${what ? `<small>${esc(what)}</small>` : ''}</div></div>`;
}

// ------------------------------------------------------------------ sub-tabs
const RENDER = {
  you() {
    const t = view.totals;
    const alerts = view.events.filter((e) => e.level === 'alert' && !e.read);
    const hist = t.history.map((h) => {
      const res = h.merged ? `<span class="okc">merged in ${hours(Math.round((h.merged - h.created) / 360) / 10)}</span>`
        : h.closed ? '<span class="dimc">closed</span>' : '<span class="cyan">open</span>';
      return `<tr><td>#${h.number}</td><td class="why"><a data-url="https://github.com/${view.me.upstream}/pull/${h.number}">${esc(h.title)}</a></td><td>${clock(h.created)}</td><td>${res}</td></tr>`;
    }).join('');
    return `<div class="tiles">
        ${tile(t.open, 'your open PRs upstream')}${tile(t.on_you, 'waiting on you', t.on_you > 0, 'Changes requested, conflicts with main, failing CI or a "waiting on PR author" label')}
        ${tile(t.on_reviewer, 'waiting on review or merge')}${tile(t.drafts, 'drafts')}
        ${tile(`${t.merged_7d} / ${t.merged_30d}`, 'merged in 7 / 30 days')}${tile(t.merged_all, `merged in all${t.closed_unmerged ? ` · ${t.closed_unmerged} closed unmerged` : ''}`)}
        ${tile(hours(t.first_review_h), 'median wait for a first review', false, 'Your last 20 closed PRs; reviews by someone else')}${tile(hours(t.merge_h), 'median time to merge', false, 'Your last 20 merged PRs, from opening to merge')}
      </div>
      ${section('you-alerts', 'Alerts you haven\'t opened', alerts.length, alerts.length
        ? alerts.map(evRow).join('') + '<div class="toolbar" style="padding:6px 8px"><button class="link" data-act="readall">Mark all read</button></div>'
        : '<p class="para" style="padding:6px 8px">Nothing new. Reviews, comments, labels, failing CI, conflicts and merges on your PRs, mentions and new releases show up here.</p>', alerts.length > 0)}
      ${section('you-prs', 'Your open PRs', view.mine.length, view.mine.map((p) => prRow(p)).join('') || '<p class="para" style="padding:6px 8px">None open.</p>')}
      ${section('you-history', 'Your PR history', t.history.length, `<table><tbody>${hist}</tbody></table>`)}`;
  },

  timeline() {
    const want = { alerts: ['alert'], notices: ['alert', 'notice'], all: ['alert', 'notice', 'quiet'] }[timelineFilter];
    const evs = view.events.filter((e) => want.includes(e.level));
    return `<div class="toolbar"><span class="seg" id="gh-tl">${[['alerts', 'Alerts'], ['notices', 'Alerts and notices'], ['all', 'Everything']]
      .map(([v, l]) => `<button data-v="${v}" aria-pressed="${timelineFilter === v}">${l}</button>`).join('')}</span>
      <button class="link" data-act="readall">Mark all read</button>
      <span class="hint">kept in github.sqlite, including changes made while the window was closed</span></div>
      <div class="panel" style="padding:0">${evs.map(evRow).join('') || '<p class="para" style="padding:8px">Nothing yet.</p>'}</div>`;
  },

  triage() {
    const s = view.stats;
    const trend = view.trend.map((d) => d.open);
    const contributors = s.contributors.slice(0, 10).map(([w, n]) => `${esc(w)} ${n}`).join(' · ');
    return `<div class="tiles">
        ${tile(s.open, `open PRs · ${s.drafts} drafts`)}${tile(s.opened_7d, 'PRs opened in 7 days')}
        ${tile(`${s.merged_7d ?? '–'} / ${s.merged_30d ?? '–'}`, 'merged in 7 / 30 days')}${tile(hours(s.merge_h), 'median open → merge', false, `Over the last ${s.closed_seen} closed PRs (${s.closed_window_days} days)`)}
        ${tile(s.conflicts, 'conflict with main', s.conflicts > 0)}${tile(s.ci_failing, 'ready PRs failing CI', s.ci_failing > 0)}
        ${tile(s.ci_approval, 'CI runs awaiting approval', s.ci_approval > 0, 'First-time contributors: a maintainer must approve their workflow runs')}
        ${tile(`${s.issues_opened_7d ?? '–'} / ${s.issues_closed_7d ?? '–'}`, 'issues opened / closed in 7 d')}
      </div>
      <p class="para">Merged in the last ${s.closed_window_days ?? '–'} days by author: ${contributors || '–'}</p>
      ${trend.length > 1 ? `<p class="para">Open PRs by day: ${trend.join(' → ')}</p>` : ''}
      <p class="para">Columns follow the repo's own labels (<i>waiting on review</i>, <i>waiting on PR author</i>, <i>needs Hub test</i>, <i>ready to merge</i>, <i>blocked</i>), then reviews, conflicts and CI.</p>
      ${view.columns.map((c) => section('col-' + c.key, c.title, c.prs.length, c.prs.map((p) => prRow(p)).join('') || '<p class="para" style="padding:6px 8px">None.</p>', c.key === 'maintainer' && c.prs.length > 5)).join('')}`;
  },

  overlaps() {
    const items = view.overlaps.filter((o) => !hideNoise || !o.noise);
    const mine = items.filter((o) => o.prs.some((p) => p.mine));
    const row = (o) => `<div class="file"><code>${esc(o.file)}</code> <span class="chip ${o.area === '950' || o.area === 'hub' ? 'hw' : ''}">${esc(o.area)}</span>
      <div class="m">${o.prs.map((p) => `<a class="chip ${p.mine ? 'you' : p.draft ? '' : 'cy'}" data-url="https://github.com/${view.me.upstream}/pull/${p.number}" title="${p.draft ? 'draft' : ''}">#${p.number} ${esc(p.user)}</a>`).join('')}</div></div>`;
    return `<div class="toolbar"><button class="btn" data-act="noise" aria-pressed="${hideNoise}">Hide docs and translations <i class="sw"></i></button>
      <span class="hint">Files changed by two or more open PRs: whoever merges second will likely have a conflict.</span></div>
      ${mine.length ? section('ov-mine', 'Files your PRs share', mine.length, mine.map(row).join(''), true) : ''}
      ${section('ov-all', 'Shared files, most-shared first', items.length, items.map(row).join('') || '<p class="para" style="padding:6px 8px">No overlaps.</p>')}`;
  },

  release() {
    const r = view.release;
    const main = r.main || {};
    const commits = (main.commits || []).map((c) => `<tr><td><a data-url="${esc(c.url)}">${esc(c.sha)}</a></td><td class="why">${esc(c.title)}</td><td>${esc(c.who)}</td><td>${ago(c.at)}</td></tr>`).join('');
    return `${r.latest ? `<p class="para">Latest release <b><a data-url="${esc(r.latest.url)}">${esc(r.latest.tag)}</a></b>, ${ago(r.latest.at)} ago. <b>${r.merged.length}</b> PRs merged into main since.
        Main's CI: ${ciChip(main.ci)}</p>` : '<p class="para">No release yet.</p>'}
      <div class="toolbar"><button class="btn" data-act="copynotes">⧉ Copy draft release notes</button><span class="hint">grouped by label, else by the title's fix/feat/docs prefix; no @mentions, so pasting notifies nobody</span></div>
      <textarea class="notes" readonly>${esc(r.notes)}</textarea>
      ${section('rel-commits', 'Latest commits on main', (main.commits || []).length, `<table><tbody>${commits}</tbody></table>`)}`;
  },

  hardware() {
    return `<p class="para">Open PRs that change <b>950 remote</b> or <b>Hub</b> code, or carry the <i>needs Hub test</i> label. Installing a PR's build on a device is done by hand, with your OK each time; here you record what you tested, with the remote's screen attached if you like, and copy a report to paste into the PR yourself.</p>
      ${view.hardware.map((p) => {
        const key = `${p.repo}#${p.number}`;
        const dev = testDevice[key] || (p.areas.includes('950') ? '950' : 'hub');
        const tests = p.tests.map((t) => `<div><span class="${t.result === 'pass' ? 'okc' : t.result === 'fail' ? 'redc' : 'cyan'}">${t.result}</span> on ${t.device === '950' ? '950' : 'Hub'} · ${clock(t.at)} · at ${esc(t.sha)}${t.current ? '' : ' <span class="ambc">(older commit)</span>'}${t.notes ? ' · ' + esc(t.notes) : ''}${t.shot ? ' · screenshot saved' : ''}</div>`).join('');
        const extra = `<div class="tests">${tests}</div>
          <div class="testrow" data-key="${esc(key)}" data-repo="${esc(p.repo)}" data-number="${p.number}">
            <span class="seg">${['950', 'hub'].map((d) => `<button data-dev="${d}" aria-pressed="${dev === d}">${d === '950' ? '950' : 'Hub'}</button>`).join('')}</span>
            <input type="text" placeholder="What you checked, what happened" data-notes>
            <label class="hint"><input type="checkbox" data-shot> attach the 950's screen</label>
            <button class="btn" data-test="pass">Pass</button><button class="btn" data-test="fail">Fail</button><button class="btn" data-test="note">Note</button>
            ${p.tests.length ? '<button class="link" data-act="report">Copy report</button>' : ''}
            ${p.build_url ? `<a class="link" data-url="${esc(p.build_url)}">build</a>` : ''}
          </div>`;
        return `<div class="panel" style="padding:0">${prRow(p, { extra })}</div>`;
      }).join('') || '<p class="para">None right now.</p>'}`;
  },

  issues() {
    return `<p class="para"><b>${view.issue_count}</b> open issues.</p>` + view.issues.map((g) => section('iss-' + g.title, g.title, g.items.length,
      g.items.map((i) => `<div class="pr"><div class="t"><span class="n">#${i.number}</span><a data-url="${esc(i.url)}" title="${esc(i.title)}">${esc(i.title)}</a></div>
        <div class="m"><span>${esc(i.user)}</span><span>opened ${ago(i.created)} ago</span><span>${i.comments} comment${i.comments === 1 ? '' : 's'}</span>${i.labels.map((l) => `<span class="chip">${esc(l)}</span>`).join('')}</div></div>`).join('')
      || '<p class="para" style="padding:6px 8px">None.</p>', g.title === 'No reply yet' && g.items.length > 0)).join('');
  },
};

// ------------------------------------------------------------------ drawing
function header() {
  const me = view.me;
  const core = me.rate?.core;
  const ok = !me.user ? 'public data (sign in to GitHub below to see your own PRs)'
    : me.authed ? `reading as <b>${esc(me.user)}</b> ✓` : `reading as <b>${esc(me.user)}</b> (public data)`;
  const when = me.checking ? 'checking…' : me.last_check ? `checked ${ago(me.last_check)} ago` : 'not checked yet';
  $('gh-who').innerHTML = `${ok} · <b>${esc(me.upstream)}</b> · ${when}${me.next_check && !me.checking ? ` · next ${new Date(me.next_check * 1000).toTimeString().slice(0, 5)}` : ''}${core ? ` · ${core.remaining} of ${core.limit} requests left this hour` : ''}`;
  $('gh-who').title = $('gh-who').textContent;
  $('gh-error').hidden = !me.error;
  $('gh-error').textContent = me.error ? `GitHub: ${me.error}` : '';
  const n = view.unread;
  $('gh-count').hidden = !n;
  $('gh-count').textContent = n;
  document.title = n ? `ng\u00b7pc \u00b7 Notifications: ${n}` : 'ng\u00b7pc';   // the unread GitHub alerts
  if (!drawRepos.drawnFor && meInfo().upstream) { drawRepos.drawnFor = 1; drawRepos(); }   // now the fork is known
  for (const b of $('gh-tabs').querySelectorAll('button')) {
    b.setAttribute('aria-selected', b.dataset.sub === sub ? 'true' : 'false');
    if (b.dataset.sub === 'you') b.innerHTML = `For you${n ? ` <span class="count">${n}</span>` : ''}`;
  }
}

function draw() {
  if (!view || view.disabled) {
    $('gh-who').textContent = view?.disabled ? 'GitHub is off (started with --no-github).' : 'GitHub: starting…';
    return;
  }
  header();
  const body = $('gh-body');
  // Keep half-typed test notes across a redraw.
  const typed = {};
  for (const row of body.querySelectorAll('.testrow')) {
    typed[row.dataset.key] = { notes: row.querySelector('[data-notes]').value, shot: row.querySelector('[data-shot]').checked };
  }
  if (document.activeElement && body.contains(document.activeElement) && document.activeElement.matches('input[type=text]')) {
    return; // don't redraw under someone typing; the next update will
  }
  const top = body.scrollTop;
  body.innerHTML = RENDER[sub]();
  for (const row of body.querySelectorAll('.testrow')) {
    const t = typed[row.dataset.key];
    if (t) { row.querySelector('[data-notes]').value = t.notes; row.querySelector('[data-shot]').checked = t.shot; }
  }
  body.scrollTop = top;
}

// ------------------------------------------------------------------ alerts
function alertsWanted() { return localStorage.getItem('gh-alerts') === 'on' && 'Notification' in window && Notification.permission === 'granted'; }
function showAlertsSwitch() { $('gh-alerts').setAttribute('aria-pressed', alertsWanted() ? 'true' : 'false'); }

function notify(events, afterGap) {
  const alerts = events.filter((e) => e.level === 'alert');
  for (const e of events) log(e.level === 'alert' ? 'warn' : 'info', `GitHub: ${e.number ? '#' + e.number + ' ' : ''}${e.text}`);
  if (!alerts.length || !alertsWanted()) return;
  const list = afterGap && alerts.length > 3
    ? [{ text: `${alerts.length} GitHub changes while the window was closed`, title: 'Open the GitHub tab to see them', url: null }]
    : alerts.slice(0, 4);
  for (const e of list) {
    const n = new Notification(e.number ? `#${e.number} ${e.text}` : e.text, { body: e.title || '', tag: `gh-${e.id || 'gap'}`, silent: false });
    n.onclick = () => {
      window.focus();
      if (e.url) openLink(e.url, e.id);
      if (!e.url || !linksHere() || position === 'tab') selectTab('github');
      sub = e.url ? 'you' : 'timeline'; draw();
      n.close();
    };
  }
}

// ------------------------------------------------------------------ the GitHub pane
// In PC Control's own window (host/PCControlHost.exe), GitHub is a second view inside the
// window, placed over #gh-pane: this page tells the window where the pane is and what to
// open, and the window says what GitHub is showing. GitHub runs there as in any browser tab.
// In a plain browser window there's no such view, and GitHub links open in your browser.
const host = window.chrome?.webview || null;
const linksHere = () => localStorage.getItem('gh-links') !== 'browser';
let ghPage = null;          // what the pane shows (null: nothing yet)
let ghBack = false;
let askUrl = null;          // a non-GitHub link the pane asked about

let position = 'tab';
let paneControls = false;

// Restore once, after tab selection settles so an explicit link wins.
const lastPageKey = 'gh-last-page';
let visitedPane = false;
function rememberPage(url) {
  try {
    const page = new URL(url);
    if (page.origin !== 'https://github.com' || page.username || page.password) return;
    if (/^\/(?:login|logout|sessions|oauth|password_reset|signup)(?:\/|$)/.test(page.pathname)) return;
    localStorage.setItem(lastPageKey, page.href);
  } catch { /* A blocked storage write must not interrupt navigation. */ }
}

function ensurePage() {
  visitedPane = true;
  if (ghPage) return;
  const last = localStorage.getItem(lastPageKey);
  if (last?.startsWith('https://github.com/')) openInPane(last);
  else $('gh-pane-home').click();
}

function firstVisit() {
  if (!visitedPane && !$('tab-github').hidden) {
    visitedPane = true;
    if (linksHere()) ensurePage();
  }
}

function requestPosition(mode) {
  host.postMessage({ type: 'position', mode, dpr: devicePixelRatio });
}

// Only move the placeholder. The host keeps the same WebView and navigation stack.
function showPosition(mode) {
  const panel = $('gh-pane-panel');
  const docked = mode === 'right';
  position = mode;
  document.body.classList.toggle('gh-docked', docked);
  document.body.classList.toggle('gh-floating', mode === 'float');
  $('gh-side').hidden = !docked;
  $('gh-away').hidden = mode !== 'float';
  const parent = docked ? $('gh-side') : $('tab-github');
  if (panel.parentElement !== parent) parent.append(panel);
  // Keep shortcuts accessible from the GitHub tab while its page is detached.
  if (mode === 'float') $('gh-away').prepend($('gh-repos'));
  else if ($('gh-repos').parentElement !== panel) panel.querySelector('h3').after($('gh-repos'));
  panel.hidden = mode === 'float';
  $('gh-dock').textContent = docked ? 'Return to tab' : 'Dock right';
  if (panel.classList.contains('closed')) panel.querySelector('h3').click();
  if (mode === 'tab') {
    selectTab('github');
    panel.scrollIntoView({ block: 'nearest' });
  } else if (document.body.dataset.tab === 'github') selectTab('remote');
  paneState();
}

function paneState() {
  const open = !!ghPage;
  $('gh-pane-empty').hidden = open;
  $('gh-pane-back').hidden = !open || !ghBack;
  for (const id of ['gh-pane-browser', 'gh-pane-close']) $(id).hidden = !open;
  $('gh-ask').hidden = !askUrl;
  $('gh-dock').hidden = !paneControls;
  $('gh-float').hidden = !paneControls;
  sendBox();
}

// Where the pane is, so the window can put GitHub exactly there (and hide it when it isn't showing).
function sendBox() {
  if (!host) return;
  const r = $('gh-pane').getBoundingClientRect();
  const clip = $('tab-github').getBoundingClientRect();
  const inTab = !$('tab-github').hidden && r.top >= clip.top - 1 && r.bottom <= clip.bottom + 1;
  const visible = !!ghPage && position !== 'float' && (position === 'right' || inTab) && !$('gh-pane-panel').classList.contains('closed') && r.height > 40
    && !document.body.classList.contains('setup-open');   // the welcome setup covers the console
  host.postMessage({ type: 'pane', x: r.left + 1, y: r.top + 1, w: r.width - 2, h: r.height - 2, dpr: devicePixelRatio, visible });
}

function openInPane(url) {
  if (!host) { post('/api/gh/open', { url }).catch((err) => log('warn', err.message)); return; }
  if ($('gh-pane-panel').classList.contains('closed')) $('gh-pane-panel').querySelector('h3').click();
  if (position === 'tab') $('gh-pane-panel').scrollIntoView({ block: 'nearest' });
  visitedPane = true;
  ghPage = url;
  host.postMessage({ type: 'open', url });
  paneState();
}

function openLink(url, id) {
  const here = linksHere() && !!host;
  post('/api/gh/open', { url, id, in_pane: here }).catch((err) => log('warn', err.message));
  if (here) {
    if (position === 'tab') selectTab('github');
    openInPane(url);
  }
}

// ---- repo shortcuts above the pane: Harmony-NG, your fork, and any you add (kept in this window)
const meInfo = () => view?.me || {};
const homeRepo = () => meInfo().fork || meInfo().upstream || 'Harmony-NG/harmony-ng';
let addingRepo = false;

function repos() {
  const saved = JSON.parse(localStorage.getItem('gh-repos') || 'null');
  if (saved) return saved;
  return [...new Set([meInfo().upstream || 'Harmony-NG/harmony-ng', meInfo().fork].filter(Boolean))];
}
const saveRepos = (list) => localStorage.setItem('gh-repos', JSON.stringify(list));

function drawRepos() {
  const box = $('gh-repos');
  if (!box) return;
  const list = repos();
  box.innerHTML = list.map((r) => `<span class="gh-repo"><button class="btn" data-repo="${esc(r)}" title="Open ${esc(r)} below">${esc(r)}</button><button class="x" data-drop="${esc(r)}" title="Remove ${esc(r)} from these shortcuts">×</button></span>`).join('')
    + (addingRepo
      ? '<input id="gh-repo-new" class="txt" placeholder="owner/repo or a GitHub link" size="28"><button class="btn" id="gh-repo-save">Add</button><button class="link" id="gh-repo-cancel">Cancel</button><span class="hint" id="gh-repo-err"></span>'
      : '<button class="link" id="gh-repo-add">+ Add repo</button>');
  const homeName = homeRepo();
  $('gh-pane-home').textContent = homeName === (meInfo().upstream || 'Harmony-NG/harmony-ng') ? 'Open Harmony-NG on GitHub' : `Open your fork, ${homeName}, on GitHub`;
  if (addingRepo) $('gh-repo-new').focus();
}

function addRepo() {
  const raw = $('gh-repo-new').value.trim();
  const m = raw.match(/^(?:https?:\/\/github\.com\/)?([A-Za-z0-9-]+\/[A-Za-z0-9._-]+?)(?:\.git)?(?:[/?#].*)?$/);
  if (!m) { $('gh-repo-err').textContent = 'type owner/repo, like Harmony-NG/harmony-ng'; return; }
  const list = repos();
  if (!list.some((r) => r.toLowerCase() === m[1].toLowerCase())) list.push(m[1]);
  saveRepos(list);
  addingRepo = false;
  drawRepos();
}

function repoClick(e) {
  const t = e.target.closest('button');
  if (!t) return;
  if (t.dataset.repo) openInPane(`https://github.com/${t.dataset.repo}`);
  else if (t.dataset.drop) { saveRepos(repos().filter((r) => r !== t.dataset.drop)); drawRepos(); }
  else if (t.id === 'gh-repo-add') { addingRepo = true; drawRepos(); }
  else if (t.id === 'gh-repo-save') addRepo();
  else if (t.id === 'gh-repo-cancel') { addingRepo = false; drawRepos(); }
}

function showLinksSetting() {
  for (const b of $('gh-links').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.v === (linksHere() ? 'here' : 'browser')));
}

function initPane() {
  if (!host) {
    $('gh-pane-empty').querySelector('.hint').textContent = 'GitHub shows here in PC Control\'s own window. This window is a plain browser window, so GitHub opens in your browser instead.';
    $('gh-links').hidden = true;
  }
  host?.addEventListener('message', (e) => {
    const m = e.data || {};
    if (m.type === 'host' && m.paneModes) {
      paneControls = true;
      paneState();
    } else if (m.type === 'width') {
      $('window-wide').hidden = false;
      $('window-wide').textContent = m.wide ? 'Compact' : 'Wide';
      $('window-wide').setAttribute('aria-pressed', String(m.wide));
      document.body.classList.toggle('window-wide', m.wide);
      sendBox();
    } else if (m.type === 'position') {
      showPosition(m.mode);
    } else if (m.type === 'paneAction') {
      if (m.action === 'browser') $('gh-pane-browser').click();
    } else if (m.type === 'gh') {
      if (!m.url || m.url === 'about:blank') return;
      ghPage = m.url;
      rememberPage(m.url);
      ghBack = !!m.canGoBack;
      $('gh-pane-title').textContent = (m.title || '').replace(/ · GitHub$/, '');
      paneState();
    } else if (m.type === 'ghLogin') {
      // The GitHub CLI may already know this user while Setup still needs the pane login.
      // The settings handler skips writes when the saved username already matches.
      if (m.login) {
        post('/api/settings', { github_user: m.login })
          .catch((err) => log('warn', `Could not save the GitHub username: ${err.message}`));
      }
    } else if (m.type === 'askExternal') {
      if (position === 'float') requestPosition('tab');
      else if (position === 'tab' && $('tab-github').hidden) selectTab('github');
      askUrl = m.url;
      $('gh-ask-url').textContent = m.url;
      paneState();
    } else if (m.type === 'ghFailed') {
      post('/api/note', { level: 'warn', text: `GitHub pane: the view stopped (${m.kind}); open a page to start it again` }).catch(() => {});
    }
  });
  // Return and arrow keys here belong to GitHub, even with the Remote tab selected.
  $('gh-side').addEventListener('keydown', (event) => event.stopPropagation());
  $('window-wide').onclick = () => host.postMessage({ type: 'toggleWide' });
  $('gh-dock').onclick = () => {
    if (position !== 'right') ensurePage();
    requestPosition(position === 'right' ? 'tab' : 'right');
  };
  $('gh-float').onclick = () => {
    ensurePage();
    requestPosition('float');
  };
  $('gh-return').onclick = () => requestPosition('tab');
  $('gh-show').onclick = () => requestPosition('float');
  host?.postMessage({ type: 'hello' });
  new MutationObserver(sendBox).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  new ResizeObserver(sendBox).observe($('gh-pane'));
  queueMicrotask(firstVisit);
  new MutationObserver(() => { firstVisit(); sendBox(); }).observe($('tab-github'), { attributes: true, attributeFilter: ['hidden'] });
  new MutationObserver(sendBox).observe($('gh-pane-panel'), { attributes: true, attributeFilter: ['class'] });
  addEventListener('resize', sendBox);
  matchMedia(`(resolution: ${devicePixelRatio}dppx)`).addEventListener?.('change', sendBox);   // moved to another monitor
  document.addEventListener('scroll', sendBox, true);     // a list above the pane scrolling moves it
  $('gh-pane-home').onclick = () => openInPane(`https://github.com/${homeRepo()}`);
  $('gh-repos').addEventListener('click', repoClick);
  $('gh-repos').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.id === 'gh-repo-new') addRepo(); if (e.key === 'Escape') { addingRepo = false; drawRepos(); } });
  drawRepos();
  $('gh-pane-back').onclick = () => host?.postMessage({ type: 'back' });
  $('gh-pane-browser').onclick = () => post('/api/gh/open', { url: ghPage }).catch((err) => log('warn', err.message));
  $('gh-pane-close').onclick = () => {
    ghPage = null;
    ghBack = false;
    askUrl = null;
    host?.postMessage({ type: 'close' });
    $('gh-pane-title').textContent = '';
    paneState();
  };
  $('gh-ask-open').onclick = () => { host?.postMessage({ type: 'external', url: askUrl }); askUrl = null; paneState(); };
  $('gh-ask-cancel').onclick = () => { askUrl = null; paneState(); };
  $('gh-links').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-v]');
    if (!b) return;
    localStorage.setItem('gh-links', b.dataset.v);
    showLinksSetting();
  });
  showLinksSetting();
  paneState();
}

// ------------------------------------------------------------------ wiring
let selectTab = () => {};

export function initGitHub(deps) {
  post = deps.post; log = deps.log; selectTab = deps.selectTab;
  $('gh-check').onclick = () => post('/api/gh/check').then(() => log('info', 'GitHub: checking now')).catch((e) => log('warn', e.message));
  $('gh-alerts').onclick = async () => {
    if (alertsWanted()) { localStorage.setItem('gh-alerts', 'off'); showAlertsSwitch(); return; }
    if (!('Notification' in window)) { log('warn', 'this window has no desktop notifications'); return; }
    const perm = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
    if (perm === 'granted') { localStorage.setItem('gh-alerts', 'on'); log('info', 'GitHub desktop alerts on'); }
    else log('warn', 'desktop alerts were not allowed for this window');
    showAlertsSwitch();
  };
  showAlertsSwitch();
  initPane();
  $('gh-tabs').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-sub]');
    if (b) { sub = b.dataset.sub; $('gh-body').scrollTop = 0; draw(); }
  });
  const body = $('gh-body');
  body.addEventListener('toggle', (e) => {
    const d = e.target;
    if (d.matches?.('details.sec')) { if (d.open) openSecs.add(d.dataset.key); else openSecs.delete(d.dataset.key); }
  }, true);
  body.addEventListener('click', async (e) => {
    const link = e.target.closest('[data-url]');
    if (link && link.dataset.url && link.dataset.url !== 'null') {
      e.preventDefault();
      openLink(link.dataset.url, link.dataset.id ? Number(link.dataset.id) : undefined);
      return;
    }
    const tl = e.target.closest('#gh-tl button');
    if (tl) { timelineFilter = tl.dataset.v; draw(); return; }
    const a = e.target.closest('[data-act]');
    if (a) {
      const what = a.dataset.act;
      if (what === 'readall') post('/api/gh/read', {}).catch((err) => log('warn', err.message));
      if (what === 'noise') { hideNoise = !hideNoise; draw(); }
      if (what === 'copynotes') navigator.clipboard.writeText(view.release.notes).then(() => log('info', 'draft release notes copied'));
      if (what === 'report') {
        const row = a.closest('.testrow');
        const p = view.hardware.find((x) => x.repo === row.dataset.repo && x.number === Number(row.dataset.number));
        const lines = [`Tested #${p.number} on hardware:`, ''];
        for (const t of p.tests) lines.push(`- ${t.result === 'pass' ? '✅ pass' : t.result === 'fail' ? '❌ fail' : 'ℹ️ note'} on ${t.device === '950' ? 'Harmony Elite 950' : 'Hub'} at ${t.sha}${t.current ? '' : ' (older commit)'}${t.notes ? ': ' + t.notes : ''}`);
        navigator.clipboard.writeText(lines.join('\n') + '\n').then(() => log('info', `test report for #${p.number} copied`));
      }
      return;
    }
    const devBtn = e.target.closest('.testrow [data-dev]');
    if (devBtn) { testDevice[devBtn.closest('.testrow').dataset.key] = devBtn.dataset.dev; draw(); return; }
    const tb = e.target.closest('.testrow [data-test]');
    if (tb) {
      const row = tb.closest('.testrow');
      const key = row.dataset.key;
      const notes = row.querySelector('[data-notes]').value;
      const shot = row.querySelector('[data-shot]').checked;
      const device = testDevice[key] || (row.querySelector('[data-dev][aria-pressed="true"]')?.dataset.dev ?? '950');
      try {
        const r = await post('/api/gh/test', { repo: row.dataset.repo, number: Number(row.dataset.number), result: tb.dataset.test, device, notes, shot });
        row.querySelector('[data-notes]').value = '';
        row.querySelector('[data-notes]').blur();
        log('info', `recorded ${tb.dataset.test} for #${row.dataset.number}${r.shot ? ' with the screen' : ''}`);
      } catch (err) { log('warn', err.message); }
    }
  });
  setInterval(() => { if (view && !document.hidden && !$('tab-github').hidden) header(); }, 5000);
}

export function ghEvent(kind, data) {
  if (kind === 'view') { view = data; draw(); }
  if (kind === 'busy' && view) { view.me.checking = data.checking; header(); }
  if (kind === 'new') notify(data.events, data.after_gap);
}
