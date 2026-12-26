"""GitHub watcher for the PC Control window: harmony-ng PRs, CI, reviews and releases.

Read-only: it never posts, comments, labels or merges anything.

Whose view: the GitHub account you sign in to in the GitHub pane (the window
reads the name from GitHub's page; it's the github_user setting), or until
then the GitHub CLI's active account. No key is needed: Harmony-NG's PRs, CI,
reviews, releases and issues are public, so without one the watcher reads them
anonymously (every 10 minutes, to stay inside GitHub's 60 requests an hour). If
the GitHub CLI is signed in as that account, its token is used in the
background (`gh auth token --user NAME`, checked to belong to NAME): checks can
then run every minute, and your private GitHub notifications are read too.

Every request is conditional (ETag / If-Modified-Since). GitHub doesn't count
an unchanged answer (304) against the rate limit, so a check where nothing
changed costs nothing. The HTTP cache, the event history, the last seen state
and local hardware-test notes live in github.sqlite next to this file, so
changes made while the window was closed show up the next time it opens.

The pure functions near the top (classify, CI summary, triage column, overlaps,
release notes, diff) hold the rules and are covered by test_pc_control.py.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
DB_FILE = HERE / "github.sqlite"

MAINTAINER = "iranl"
UPSTREAM = "Harmony-NG/harmony-ng"     # moved from iranl/harmony-ng, which now redirects here
OLD_NAMES = ("iranl/harmony-ng",)
API = "https://api.github.com"
WEB = "https://github.com"
INTERVALS = {"1m": 60, "5m": 300, "off": None}
ANON_INTERVAL = 600         # without a token: GitHub allows 60 requests an hour
ANON_RESERVE = 15           # requests kept back for the next check's lists, without a token
SEARCH_EVERY = 600

# ------------------------------------------------------------------ rules (pure)

AREAS = (  # first match wins
    ("950", ("payload/source/remote/", "payload/source/remote_text_support/", "remote/",
             "tools/remote_render/", "tools/remote_automation/", "tools/remote_simulator/",
             "tools/install_remote", "tools/rollback_remote")),
    ("hub", ("payload/", "tools/install_hub", "tools/root_hub", "tools/install_kernel6", "tools/rollback_kernel6")),
    ("app", ("app/", "frontend/", "android-app/")),
    ("ci", (".github/",)),
    ("tests", ("tests/",)),
    ("docs", ("docs/",)),
    ("tools", ("tools/", "scripts/", "build/", "drivers/")),
)
HARDWARE = ("950", "hub")


def area(path):
    for name, prefixes in AREAS:
        if path.startswith(prefixes):
            return name
    return "docs" if path.endswith(".md") else "other"


def classify(files):
    """Areas a PR touches, hardware first."""
    found = {area(f) for f in files}
    order = [name for name, _ in AREAS] + ["other"]
    return sorted(found, key=order.index)


BAD = {"failure", "timed_out", "startup_failure", "cancelled"}


def ci_summary(runs):
    """One state for a commit's Actions runs: latest run of each workflow counts."""
    latest = {}
    for r in runs:
        name = r.get("name") or "?"
        if name not in latest or (r.get("run_attempt", 1), r.get("id", 0)) > (latest[name].get("run_attempt", 1), latest[name].get("id", 0)):
            latest[name] = r
    if not latest:
        return {"state": "none", "failed": [], "running": [], "url": None}
    failed = sorted(n for n, r in latest.items() if r.get("conclusion") in BAD)
    waiting = sorted(n for n, r in latest.items() if r.get("conclusion") == "action_required")
    running = sorted(n for n, r in latest.items() if r.get("status") != "completed")
    url = None
    for r in latest.values():
        if r.get("conclusion") in BAD:
            url = r.get("html_url")
            break
    if failed:
        state = "failing"
    elif waiting:
        state = "approval"     # a first-time contributor's run waits for a maintainer to approve it
    elif running:
        state = "running"
    else:
        state = "passing"
    return {"state": state, "failed": failed + waiting, "running": running, "url": url}


def review_summary(reviews, author):
    last = {}
    for rv in reviews:
        who = (rv.get("user") or {}).get("login")
        st = rv.get("state")
        if not who or who == author or st in ("PENDING", "DISMISSED"):
            continue
        if st == "COMMENTED" and last.get(who) in ("APPROVED", "CHANGES_REQUESTED"):
            continue
        last[who] = st
    if any(s == "CHANGES_REQUESTED" for s in last.values()):
        return {"state": "changes", "by": sorted(w for w, s in last.items() if s == "CHANGES_REQUESTED")}
    if any(s == "APPROVED" for s in last.values()):
        return {"state": "approved", "by": sorted(w for w, s in last.items() if s == "APPROVED")}
    if last:
        return {"state": "commented", "by": sorted(last)}
    return {"state": "none", "by": []}


ON_AUTHOR = {"waiting on PR author", "needs main merge", "Waiting on issue reporter"}
ON_MAINTAINER = {"waiting on review", "review in progress", "marked for maintainer analysis"}
COLUMNS = (
    ("maintainer", "Waiting on the maintainer"),
    ("author", "Waiting on the author"),
    ("hardware", "Needs a hardware test"),
    ("ready", "Ready to merge"),
    ("blocked", "Blocked"),
    ("own", "Maintainer's own"),
    ("draft", "Drafts"),
)


def triage_column(pr, maintainer=MAINTAINER):
    labels = set(pr.get("labels") or ())
    if pr.get("draft"):
        return "draft"
    if "blocked" in labels:
        return "blocked"
    if "ready to merge" in labels:
        return "ready"
    if "needs Hub test" in labels:
        return "hardware"
    if labels & ON_AUTHOR or (pr.get("review") or {}).get("state") == "changes" or pr.get("mergeable") is False:
        return "author"
    if labels & ON_MAINTAINER:
        return "maintainer"
    if (pr.get("review") or {}).get("state") == "approved" and (pr.get("ci") or {}).get("state") == "passing":
        return "ready"
    if pr.get("user") == maintainer:
        return "own"
    return "maintainer"


def waiting_on(pr):
    """For one of my PRs: is the next move mine?"""
    if pr.get("draft"):
        return "draft"
    col = triage_column(pr)
    if col == "author" or (pr.get("ci") or {}).get("state") == "failing":
        return "you"
    if col == "ready":
        return "merge"
    return "reviewer"


def overlaps(files_by_pr):
    """Files changed by two or more open PRs, most-shared first."""
    by_file = {}
    for key, files in files_by_pr.items():
        for f in files:
            by_file.setdefault(f, []).append(key)
    shared = [(f, sorted(keys)) for f, keys in by_file.items() if len(keys) > 1]
    shared.sort(key=lambda x: (noise(x[0]), -len(x[1]), x[0]))
    return [{"file": f, "prs": keys, "noise": noise(f)} for f, keys in shared]


def noise(path):
    """Files nearly every PR touches (docs, translations, changelogs): overlap there rarely means a real conflict."""
    return area(path) == "docs" or "/i18n/" in path or "/locales/" in path or path.endswith(("CHANGELOG.md", "VERSION"))


def overlap_pairs(files_by_pr):
    pairs = {}
    for item in overlaps(files_by_pr):
        if item["noise"]:
            continue
        keys = item["prs"]
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                pairs.setdefault((a, b), []).append(item["file"])
    return pairs


SECTIONS = (("Fixes", {"bug"}), ("Features", {"enhancement", "feature request"}),
            ("Docs", {"documentation"}))


def release_notes(tag, merged):
    """Draft notes for everything merged since `tag`. No @mentions, so pasting it notifies nobody."""
    groups = {name: [] for name, _ in SECTIONS}
    groups["Other"] = []
    for pr in sorted(merged, key=lambda p: p.get("merged_at") or 0):
        labels = set(pr.get("labels") or ())
        prefix = re.match(r"(\w+)(\([^)]*\))?!?:", pr.get("title") or "")
        kind = {"fix": "Fixes", "feat": "Features", "docs": "Docs"}.get(prefix.group(1).lower() if prefix else "")
        for name, want in SECTIONS:
            if labels & want:
                groups[name].append(pr)
                break
        else:
            groups[kind or "Other"].append(pr)
    lines = [f"## Changes since {tag}" if tag else "## Changes", ""]
    for name, prs in groups.items():
        if not prs:
            continue
        lines.append(f"### {name}")
        for p in prs:
            who = p.get("user") or "?"
            lines.append(f"- {p['title']} (#{p['number']}) by [{who}]({WEB}/{who})")
        lines.append("")
    if not merged:
        lines.append("Nothing merged yet.")
    return "\n".join(lines).rstrip() + "\n"


def ev(level, kind, pr_or_repo, text, actor=None, url=None, number=None, title=None):
    if isinstance(pr_or_repo, dict):
        p = pr_or_repo
        return {"level": level, "kind": kind, "repo": p["repo"], "number": p["number"], "title": p["title"],
                "text": text, "actor": actor, "url": url or p.get("url")}
    return {"level": level, "kind": kind, "repo": pr_or_repo, "number": number, "title": title,
            "text": text, "actor": actor, "url": url}


REVIEW_WORDS = {"APPROVED": "approved", "CHANGES_REQUESTED": "asked for changes on", "COMMENTED": "reviewed"}


def diff_prs(old, new, gone, me=None):
    """Events between two snapshots of open PRs.

    old/new: {key: snap}; gone: {key: ("merged"|"closed", snap)} for PRs that left the open list.
    A snap has repo, number, title, url, user, draft, labels, sha, ci, ci_failed, reviews
    {id: [login, state]}, mergeable, files.
    """
    out = []
    for key, p in new.items():
        mine = p["user"] == me
        o = old.get(key)
        if o is None:
            out.append(ev("notice" if mine else "quiet", "opened", p,
                          "You opened this PR" if mine else f"New PR by {p['user']}", p["user"]))
            continue
        added = sorted(set(p["labels"]) - set(o["labels"]))
        removed = sorted(set(o["labels"]) - set(p["labels"]))
        if added or removed:
            bits = [f"+{x}" for x in added] + [f"−{x}" for x in removed]
            out.append(ev("alert" if mine else "quiet", "labels", p, "Labels: " + ", ".join(bits)))
        if o["draft"] and not p["draft"]:
            out.append(ev("quiet", "ready", p, "Marked ready for review", p["user"]))
        if p["sha"] != o["sha"]:
            out.append(ev("quiet", "pushed", p, "New commits pushed", p["user"]))
        if p["ci"] != o["ci"] and p["ci"] in ("failing", "passing", "approval"):
            if p["ci"] == "failing":
                out.append(ev("alert" if mine else "quiet", "ci", p, "CI failed: " + ", ".join(p["ci_failed"] or ["?"])))
            elif p["ci"] == "approval":
                out.append(ev("quiet", "ci", p, "CI is waiting for a maintainer to approve the run"))
            elif o["ci"] == "failing" or mine:
                out.append(ev("notice" if mine else "quiet", "ci", p, "CI passed"))
        for rid, (who, state) in sorted(p["reviews"].items()):
            if rid in o["reviews"] or who == p["user"]:
                continue
            level = "alert" if mine and who != me else "quiet"
            out.append(ev(level, "review", p, f"{who} {REVIEW_WORDS.get(state, state.lower())} this PR", who))
        if o["mergeable"] is True and p["mergeable"] is False:
            out.append(ev("alert" if mine else "quiet", "conflict", p, "Now conflicts with main"))
        elif o["mergeable"] is False and p["mergeable"] is True:
            out.append(ev("notice" if mine else "quiet", "conflict", p, "Conflict with main resolved"))
    for key, (how, p) in gone.items():
        mine = p["user"] == me
        if how == "merged":
            out.append(ev("alert" if mine else "quiet", "merged", p, "Merged"))
        else:
            out.append(ev("alert" if mine else "quiet", "closed", p, "Closed without merging"))
    # Another PR starts touching files one of mine changes.
    def pairs(snaps):
        return overlap_pairs({k: s.get("files") or [] for k, s in snaps.items()})
    before, after = pairs(old), pairs(new)
    for (a, b), files in after.items():
        if (a, b) in before:
            continue
        for mine_key, other_key in ((a, b), (b, a)):
            m, other = new[mine_key], new[other_key]
            if m["user"] == me and other["user"] != me:
                out.append(ev("notice", "overlap", other,
                              f"Touches {len(files)} file{'s' if len(files) != 1 else ''} your #{m['number']} also changes: "
                              + ", ".join(f.rsplit("/", 1)[-1] for f in files[:3]) + (" …" if len(files) > 3 else ""),
                              other["user"]))
    return out


def ts(iso):
    if not iso:
        return None
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def html_url(api_url):
    """https://api.github.com/repos/o/r/pulls/12 -> https://github.com/o/r/pull/12"""
    if not api_url:
        return None
    m = re.match(r"https://api\.github\.com/repos/([^/]+/[^/]+)/(pulls|issues|commits|releases)/(.+)$", api_url)
    if not m:
        return None
    repo, kind, rest = m.groups()
    if kind == "releases":
        return f"{WEB}/{repo}/releases"
    page = {"pulls": "pull", "issues": "issues", "commits": "commit"}[kind]
    return f"{WEB}/{repo}/{page}/{rest}"


def median_hours(pairs):
    vals = [(b - a) / 3600 for a, b in pairs if a and b and b >= a]
    return round(statistics.median(vals), 1) if vals else None


# ------------------------------------------------------------------ storage

class Store:
    def __init__(self, path=DB_FILE):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS http (url TEXT PRIMARY KEY, etag TEXT, lastmod TEXT, link TEXT, body BLOB, at REAL);
            CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL, level TEXT, kind TEXT, repo TEXT,
                number INTEGER, title TEXT, text TEXT, actor TEXT, url TEXT, read INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS mine (repo TEXT, number INTEGER, title TEXT, created REAL, closed REAL,
                merged REAL, first_review REAL, PRIMARY KEY (repo, number));
            CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY, at REAL, repo TEXT, number INTEGER, sha TEXT,
                device TEXT, result TEXT, notes TEXT, shot TEXT);
            CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, v TEXT);
        """)

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    def get(self, k, default=None):
        rows = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(rows[0][0]) if rows else default

    def put(self, k, v):
        self.x("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, json.dumps(v)))

    def add_events(self, events, at=None):
        at = at or time.time()
        added = []
        for e in events:
            if e["level"] == "alert" and e.get("actor") and e.get("number") and self.q(
                    "SELECT 1 FROM events WHERE level='alert' AND repo=? AND number=? AND actor=? AND at>?",
                    (e["repo"], e["number"], e["actor"], at - 120)):
                e = dict(e, level="notice")   # the same person's second ping about one PR within 2 min
            rid = self.x("INSERT INTO events (at, level, kind, repo, number, title, text, actor, url) VALUES (?,?,?,?,?,?,?,?,?)",
                         (at, e["level"], e["kind"], e["repo"], e.get("number"), e.get("title"), e["text"],
                          e.get("actor"), e.get("url")))
            added.append(dict(e, id=rid, at=at, read=0))
        return added


# ------------------------------------------------------------------ HTTP

class GitHubError(RuntimeError):
    pass


class Api:
    def __init__(self, store, user=lambda: None):
        self.store = store
        self.wanted = user          # the account to read as (the github_user setting), or None
        self.user = None            # who it reads as now
        self._token = None
        self._tried = None          # (wanted, time) of the last token look-up
        self.verified = None        # the token's account, checked with /user
        self.rate = {}
        self.poll_interval = 60
        self.spent = 0

    def token(self):
        """The GitHub CLI's token for the account to read as, or None (read anonymously).
        Looked up again when the account changes, else at most every 10 minutes."""
        wanted = self.wanted() or None
        if self._token and (not wanted or (self.verified or "").lower() == wanted.lower()):
            return self._token
        if self._tried and self._tried[0] == wanted and time.time() - self._tried[1] < 600:
            return None
        self._tried = (wanted, time.time())
        self._token = self.verified = None
        self.user = wanted
        cmd = ["gh", "auth", "token", "--hostname", "github.com"] + (["--user", wanted] if wanted else [])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            return None                             # no GitHub CLI: read anonymously
        tok = r.stdout.strip()
        if r.returncode or not tok:
            return None
        self._token = tok
        try:
            login = (self.request("/user", conditional=False)[0] or {}).get("login")
        except GitHubError:
            login = None
        if not login or (wanted and login.lower() != wanted.lower()):
            self._token = None                      # not that account's token: don't use it
            return None
        self.verified = self.user = login
        return tok

    def _note_rate(self, hdr):
        if hdr is None:
            return
        res = hdr.get("X-RateLimit-Resource") or "core"
        if hdr.get("X-RateLimit-Remaining") is not None:
            self.rate[res] = {"remaining": int(hdr["X-RateLimit-Remaining"]), "limit": int(hdr.get("X-RateLimit-Limit") or 0),
                              "reset": int(hdr.get("X-RateLimit-Reset") or 0)}
        if hdr.get("X-Poll-Interval"):
            self.poll_interval = max(60, int(hdr["X-Poll-Interval"]))

    def request(self, path, params=None, conditional=True, _retry=True):
        url = path if path.startswith("http") else API + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        token = self._token if path == "/user" else self.token()
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "harmony-ng-pc-control"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        row = self.store.q("SELECT etag, lastmod, link, body FROM http WHERE url=?", (url,)) if conditional else []
        if row:
            etag, lastmod = row[0][0], row[0][1]
            if etag:
                headers["If-None-Match"] = etag
            elif lastmod:
                headers["If-Modified-Since"] = lastmod
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read()
                self._note_rate(r.headers)
                self.spent += 1
                if conditional:
                    self.store.x("INSERT OR REPLACE INTO http VALUES (?,?,?,?,?,?)",
                                 (url, r.headers.get("ETag"), r.headers.get("Last-Modified"), r.headers.get("Link"),
                                  body, time.time()))
                return (json.loads(body) if body else None), r.headers.get("Link"), True
        except urllib.error.HTTPError as exc:
            self._note_rate(exc.headers)
            if exc.code == 304 and row:
                return json.loads(row[0][3]), row[0][2], False
            if exc.code == 401 and _retry and token:
                self._token = None
                self._tried = None
                return self.request(path, params, conditional, _retry=False)
            if exc.code in (403, 429) and (exc.headers.get("X-RateLimit-Remaining") == "0" or exc.headers.get("Retry-After")):
                reset = int(exc.headers.get("X-RateLimit-Reset") or time.time() + int(exc.headers.get("Retry-After") or 60))
                raise GitHubError(f"GitHub rate limit reached; it resets at {time.strftime('%H:%M', time.localtime(reset))}")
            raise GitHubError(f"GitHub said {exc.code} for {urllib.parse.urlsplit(url).path}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError(f"can't reach GitHub ({getattr(exc, 'reason', exc)})")

    def get(self, path, params=None):
        return self.request(path, params)[0]

    def get_all(self, path, params=None, pages=3, key=None):
        data, link, changed = self.request(path, params)
        items = list((data or {}).get(key) or [] if key else data or [])
        for _ in range(pages - 1):
            m = re.search(r'<([^>]+)>;\s*rel="next"', link or "")
            if not m:
                break
            more, link, ch = self.request(m.group(1))
            items += ((more or {}).get(key) or []) if key else (more or [])
            changed = changed or ch
        return items, changed


# ------------------------------------------------------------------ the watcher

def day():
    return time.strftime("%Y-%m-%d")


class Watcher:
    def __init__(self, publish, interval_key, log, store=None, user=lambda: None):
        self.publish = publish
        self.interval_key = interval_key
        self.log = log
        self.store = store or Store()
        self.api = Api(self.store, user)
        self.fork = None
        self.poke = threading.Event()
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.prs = {}           # key -> full PR record (view-ready + snap fields)
        self.detail = {}        # key -> (updated_at, sha) the detail was fetched for
        self.runs_by_sha = {}
        self.issues = []
        self.closed = []
        self.releases = []
        self.counts = {}
        self.release_merged = (None, [])
        self.main = {"sha": None, "ci": {"state": "none", "failed": [], "running": [], "url": None}}
        self.error = None
        self.last_check = None
        self.next_check = None
        self.last_search = 0
        self.checking = False
        self.view_cache = None

    # ---------------- loop
    def run(self):
        while not self.stop.is_set():
            secs = INTERVALS.get(self.interval_key(), 60)
            if secs is None and not self.poke.is_set() and self.last_check is not None:
                self.next_check = None
                self.poke.wait(3600)
                self.poke.clear()
                continue
            self.poke.clear()
            self.check()
            secs = INTERVALS.get(self.interval_key(), 60)
            if secs and not self.api._token:
                secs = max(secs, ANON_INTERVAL)
            wait = max(secs or 3600, self.api.poll_interval if secs else 0)
            self.next_check = time.time() + wait if secs else None
            self.publish_view()
            self.poke.wait(wait)

    def check_now(self):
        self.poke.set()

    def check(self):
        self.checking = True
        self.publish("gh_busy", {"checking": True})
        spent0 = self.api.spent
        try:
            authed = bool(self.api.token())
            self.find_fork()
            first = self.store.get("snapshot") is None
            events = []
            if authed:                       # notifications need a token; the rest is public
                events += self.check_notifications(first)
            events += self.check_repo(first)
            if time.time() - self.last_search > SEARCH_EVERY:
                self.check_mine()
                self.check_counts()
                self.last_search = time.time()
            self.save_daily()
            self.error = None
            added = self.store.add_events(events)
            news = [e for e in added if e["level"] in ("alert", "notice")]
            if news:
                self.publish("gh_new", {"events": news, "after_gap": first is False and self.last_check is None})
            if self.last_check is None:   # later checks stay quiet unless something happened
                who = self.api.user or "nobody yet (sign in to GitHub in the pane)"
                how = "" if self.api._token else ", public data"
                self.log("info", f"GitHub: watching {UPSTREAM} as {who}{how} "
                                 f"({self.api.spent - spent0} requests; {self.api.rate.get('core', {}).get('remaining', '?')} left this hour)")
            self.last_check = time.time()
        except GitHubError as exc:
            if self.error != str(exc):
                self.log("warn", f"GitHub: {exc}")
            self.error = str(exc)
        except Exception as exc:   # a bug here must never take the window down
            self.error = f"internal error: {exc!r}"
            self.log("error", f"GitHub watcher: {exc!r}")
            import traceback
            traceback.print_exc()
        finally:
            self.checking = False
            self.view_cache = None

    @property
    def me(self):
        return self.api.user

    def find_fork(self):
        """<you>/harmony-ng, when it's a fork of Harmony-NG (checked once per account)."""
        me = self.me
        if not me:
            self.fork = None
            return
        known = self.store.get("fork_of", {})
        if me.lower() not in known:
            try:
                r = self.api.get(f"/repos/{me}/harmony-ng") or {}
                parent = (r.get("parent") or {}).get("full_name") or ""
                known[me.lower()] = r.get("full_name") if r.get("fork") and parent.lower() in (UPSTREAM.lower(),) + OLD_NAMES else None
            except GitHubError:
                known[me.lower()] = None
            self.store.put("fork_of", known)
        self.fork = known.get(me.lower())

    def repos(self):
        return (UPSTREAM,) + ((self.fork,) if self.fork else ())

    # ---------------- notifications
    def check_notifications(self, first):
        items, changed = self.api.get_all("/notifications", {"all": "false", "per_page": 50}, pages=2)
        seen = self.store.get("notif_seen", {})
        out = []
        for n in items:
            repo = (n.get("repository") or {}).get("full_name")
            if repo not in self.repos() + OLD_NAMES:
                continue
            key = f"{n['id']}@{n.get('updated_at')}"
            if key in seen:
                continue
            seen[key] = time.time()
            subj = n.get("subject") or {}
            reason = n.get("reason")
            num = None
            m = re.search(r"/(pulls|issues)/(\d+)$", subj.get("url") or "")
            if m:
                num = int(m.group(2))
            if reason in ("subscribed", "ci_activity", "push", "security_alert"):
                level = "quiet"
            else:
                level = "notice" if first else "alert"
            actor, url = None, html_url(subj.get("url"))
            words = {"mention": "You were mentioned", "team_mention": "Your team was mentioned",
                     "review_requested": "Your review was requested", "assign": "You were assigned",
                     "author": "New activity on your thread", "comment": "New comment on a thread you're in",
                     "state_change": "State changed", "manual": "New activity on a thread you follow",
                     "subscribed": f"Activity on a {(subj.get('type') or 'thread').lower()} you watch",
                     "ci_activity": "CI activity"}.get(reason, reason)
            lc = subj.get("latest_comment_url")
            if level == "alert" and lc and lc != subj.get("url") and "/comments/" in lc:
                try:
                    c = self.api.get(lc) or {}
                    actor = (c.get("user") or {}).get("login")
                    url = c.get("html_url") or url
                    if actor:
                        words = f"{actor} commented" + (" on your PR" if reason == "author" else "")
                except GitHubError:
                    pass
                if actor and actor == self.me:
                    level = "quiet"
            out.append(ev(level, "notification", repo, words, actor, url, num, subj.get("title")))
        if len(seen) > 600:
            seen = dict(sorted(seen.items(), key=lambda kv: kv[1])[-400:])
        self.store.put("notif_seen", seen)
        return out

    # ---------------- PRs, CI, releases, issues
    def check_repo(self, first):
        open_prs = []
        for repo in self.repos():
            items, _ = self.api.get_all(f"/repos/{repo}/pulls", {"state": "open", "per_page": 100}, pages=3)
            open_prs += [(repo, p) for p in items]
        runs, _ = self.api.get_all(f"/repos/{UPSTREAM}/actions/runs", {"per_page": 100}, pages=2, key="workflow_runs")
        by_sha = {}
        for r in runs:
            by_sha.setdefault(r.get("head_sha"), []).append(r)
        main_runs = [r for r in runs if r.get("head_branch") == "main" and r.get("event") == "push"]
        commits = self.api.get(f"/repos/{UPSTREAM}/commits", {"sha": "main", "per_page": 30}) or []
        main_sha = commits[0]["sha"] if commits else None
        main_moved = main_sha != self.main["sha"]
        if main_runs:
            newest = max(main_runs, key=lambda r: r.get("created_at") or "")["head_sha"]
            self.main = {"sha": main_sha, "ci": ci_summary([r for r in main_runs if r["head_sha"] == newest]),
                         "commits": [{"sha": c["sha"][:8], "title": (c["commit"]["message"] or "").split("\n")[0],
                                      "who": ((c.get("author") or {}).get("login") or c["commit"]["author"]["name"]),
                                      "at": ts(c["commit"]["committer"]["date"]), "url": c["html_url"]} for c in commits[:15]]}
        else:
            self.main["sha"] = main_sha
        self.releases = [r for r in (self.api.get(f"/repos/{UPSTREAM}/releases", {"per_page": 10}) or [])
                         if not r.get("draft") and re.match(r"v\d", r.get("tag_name") or "")]
        self.closed, _ = self.api.get_all(f"/repos/{UPSTREAM}/pulls",
                                          {"state": "closed", "sort": "updated", "direction": "desc", "per_page": 100}, pages=2)
        issues, _ = self.api.get_all(f"/repos/{UPSTREAM}/issues", {"state": "open", "per_page": 100}, pages=2)
        self.issues = [i for i in issues if "pull_request" not in i]

        new, detail_jobs, ci_jobs = {}, [], []
        for repo, p in open_prs:
            key = f"{repo}#{p['number']}"
            rec = dict(self.prs.get(key) or {})
            rec.update(repo=repo, number=p["number"], title=p["title"], url=p["html_url"],
                       user=(p.get("user") or {}).get("login"), draft=bool(p.get("draft")),
                       labels=sorted(l["name"] for l in p.get("labels") or []), sha=p["head"]["sha"],
                       created=ts(p.get("created_at")), updated=ts(p.get("updated_at")),
                       branch=p["head"].get("ref"), mine=bool(self.me) and (p.get("user") or {}).get("login") == self.me)
            want = (p.get("updated_at"), p["head"]["sha"])
            stale_merge = rec.get("merge_pending", True) or (main_moved and not rec["draft"]) or rec["mine"]
            if self.detail.get(key) != want or stale_merge:
                detail_jobs.append((key, rec, want))
            if rec["sha"] not in by_sha and repo == UPSTREAM and (rec["mine"] or not rec["draft"]):
                ci_jobs.append(rec["sha"])
            new[key] = rec

        if not self.api._token:
            # Without a key GitHub allows 60 requests an hour, and each PR's reviews and files
            # cost a few. Fetch your own PRs first, then the most recently updated, as many as
            # fit while keeping a reserve for the next check's lists; the rest follow later.
            left = (self.api.rate.get("core") or {}).get("remaining", 60)
            room = max(0, (left - ANON_RESERVE) // 3)
            detail_jobs.sort(key=lambda j: (not j[1].get("mine"), -(j[1].get("updated") or 0)))
            detail_jobs = detail_jobs[:room]
            ci_jobs = [sha for sha in ci_jobs if any(r["sha"] == sha and r.get("mine") for r in new.values())][:2]

        def do_detail(job):
            key, rec, want = job
            try:
                self.fetch_detail(rec, files=self.detail.get(key, (None, None))[1] != want[1] or "files" not in rec,
                                  reviews=self.detail.get(key) != want or "reviews" not in rec)
                self.detail[key] = want
            except GitHubError as exc:
                self.log("warn", f"GitHub: PR #{rec['number']}: {exc}")

        def do_ci(sha):
            try:
                data = self.api.get(f"/repos/{UPSTREAM}/actions/runs", {"head_sha": sha, "per_page": 50}) or {}
                return sha, data.get("workflow_runs") or []
            except GitHubError:
                return sha, None

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(do_detail, detail_jobs))
            for sha, runs_here in pool.map(do_ci, ci_jobs):
                if runs_here is not None:
                    by_sha[sha] = runs_here

        for key, rec in new.items():
            runs_here = by_sha.get(rec["sha"])
            if runs_here is not None:
                rec["ci"] = ci_summary(runs_here)
                ota = [r for r in runs_here if "OTA" in (r.get("name") or "")]
                rec["build_url"] = max(ota, key=lambda r: r["id"])["html_url"] if ota else None
            rec.setdefault("ci", {"state": "none", "failed": [], "running": [], "url": None})
            rec["ci"]["checks_url"] = f"{rec['url']}/checks"
            rec.setdefault("files", [])
            rec.setdefault("reviews", {})
            rec.setdefault("build_url", None)
            rec["areas"] = classify(rec["files"])
            rec["review"] = review_summary([{"user": {"login": w}, "state": s} for _, (w, s) in sorted(rec["reviews"].items())],
                                           rec["user"])

        snap_old = self.store.get("snapshot")
        snap_new = {k: self.snap(r) for k, r in new.items()}
        events = []
        if snap_old is None:
            events.append(ev("quiet", "start", UPSTREAM,
                             f"Started watching: {sum(1 for r in new.values() if r['repo'] == UPSTREAM)} open PRs, "
                             f"{len(self.issues)} open issues"))
        else:
            gone = {}
            closed_by_key = {f"{UPSTREAM}#{c['number']}": c for c in self.closed}
            for key, s in snap_old["prs"].items():
                if key in snap_new:
                    continue
                c = closed_by_key.get(key)
                if c is None:
                    try:
                        c = self.api.get(f"/repos/{s['repo']}/pulls/{s['number']}")
                    except GitHubError:
                        c = None
                if c is not None:
                    gone[key] = ("merged" if c.get("merged_at") else "closed", s)
            events += diff_prs(snap_old["prs"], snap_new, gone, me=self.me)
            old_tags = set(snap_old.get("releases") or [])
            for r in self.releases:
                if r["tag_name"] not in old_tags and old_tags:
                    events.append(ev("alert", "release", UPSTREAM, f"New release {r['tag_name']}: {r.get('name') or ''}".strip(),
                                     (r.get("author") or {}).get("login"), r.get("html_url")))
            if snap_old.get("main") and main_sha and snap_old["main"] != main_sha:
                shas = [c["sha"] for c in commits]
                n = shas.index(snap_old["main"]) if snap_old["main"] in shas else len(shas)
                events.append(ev("quiet", "main", UPSTREAM, f"{n}{'+' if n == len(shas) else ''} new commit{'s' if n != 1 else ''} on main",
                                 url=f"{WEB}/{UPSTREAM}/commits/main"))
            old_ci = snap_old.get("main_ci")
            if old_ci and old_ci != self.main["ci"]["state"] and self.main["ci"]["state"] in ("failing", "passing"):
                if self.main["ci"]["state"] == "failing":
                    events.append(ev("notice", "main_ci", UPSTREAM, "CI failed on main: " + ", ".join(self.main["ci"]["failed"]),
                                     url=self.main["ci"]["url"]))
                elif old_ci == "failing":
                    events.append(ev("quiet", "main_ci", UPSTREAM, "CI on main passes again"))
        with self.lock:
            self.prs = new
        self.store.put("snapshot", {"prs": snap_new, "releases": [r["tag_name"] for r in self.releases],
                                    "main": main_sha, "main_ci": self.main["ci"]["state"], "at": time.time()})
        return events

    def fetch_detail(self, rec, files=True, reviews=True):
        base = f"/repos/{rec['repo']}/pulls/{rec['number']}"
        d = self.api.get(base) or {}
        # GitHub answers null while it recomputes mergeability (e.g. right after main moves):
        # keep the last known answer and ask again next check.
        rec["merge_pending"] = d.get("mergeable") is None
        if d.get("mergeable") is not None or "mergeable" not in rec:
            rec["mergeable"] = d.get("mergeable")
        rec.update(mergeable_state=d.get("mergeable_state"),
                   additions=d.get("additions"), deletions=d.get("deletions"), changed_files=d.get("changed_files"),
                   comments=(d.get("comments") or 0) + (d.get("review_comments") or 0))
        if files:
            items, _ = self.api.get_all(base + "/files", {"per_page": 100}, pages=5)
            rec["files"] = [f["filename"] for f in items]
        if reviews:
            items, _ = self.api.get_all(base + "/reviews", {"per_page": 100}, pages=2)
            rec["reviews"] = {str(r["id"]): [(r.get("user") or {}).get("login"), r.get("state")] for r in items
                              if r.get("state") != "PENDING"}

    @staticmethod
    def snap(r):
        return {"repo": r["repo"], "number": r["number"], "title": r["title"], "url": r["url"], "user": r["user"],
                "draft": r["draft"], "labels": r["labels"], "sha": r["sha"], "ci": r["ci"]["state"],
                "ci_failed": r["ci"]["failed"], "reviews": r["reviews"], "mergeable": r.get("mergeable"),
                "files": r["files"][:300]}

    # ---------------- my PR history
    def check_counts(self):
        """Exact repo-wide counts from search (the closed-PR list only reaches back a few days in this repo)."""
        def since(days):
            return time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
        for name, q in (("merged_7d", f"repo:{UPSTREAM} is:pr is:merged merged:>={since(7)}"),
                        ("merged_30d", f"repo:{UPSTREAM} is:pr is:merged merged:>={since(30)}"),
                        ("opened_7d", f"repo:{UPSTREAM} is:pr created:>={since(7)}"),
                        ("issues_opened_7d", f"repo:{UPSTREAM} is:issue created:>={since(7)}"),
                        ("issues_closed_7d", f"repo:{UPSTREAM} is:issue closed:>={since(7)}")):
            data = self.api.get("/search/issues", {"q": q, "per_page": 1}) or {}
            self.counts[name] = data.get("total_count")
        if self.releases:
            when = self.releases[0]["published_at"]
            items, _ = self.api.get_all("/search/issues", {"q": f"repo:{UPSTREAM} is:pr is:merged base:main merged:>={when}",
                                                           "per_page": 100, "sort": "updated"}, pages=5, key="items")
            self.release_merged = (self.releases[0]["tag_name"], [
                {"number": i["number"], "title": i["title"], "user": (i.get("user") or {}).get("login"),
                 "labels": [l["name"] for l in i.get("labels") or []],
                 "merged_at": ts((i.get("pull_request") or {}).get("merged_at")), "url": i["html_url"]} for i in items])

    def check_mine(self):
        if not self.me:
            return
        q = f"repo:{UPSTREAM} is:pr author:{self.me}"
        data = self.api.get("/search/issues", {"q": q, "per_page": 100, "sort": "created"}) or {}
        for it in data.get("items") or []:
            pr = it.get("pull_request") or {}
            self.store.x("""INSERT INTO mine (repo, number, title, created, closed, merged) VALUES (?,?,?,?,?,?)
                            ON CONFLICT(repo, number) DO UPDATE SET title=excluded.title, closed=excluded.closed,
                            merged=excluded.merged""",
                         (UPSTREAM, it["number"], it["title"], ts(it.get("created_at")), ts(it.get("closed_at")),
                          ts(pr.get("merged_at"))))
        for repo, number in self.store.q("SELECT repo, number FROM mine WHERE first_review IS NULL AND closed IS NOT NULL LIMIT 8"):
            try:
                items, _ = self.api.get_all(f"/repos/{repo}/pulls/{number}/reviews", {"per_page": 100}, pages=1)
            except GitHubError:
                break
            times = [ts(r.get("submitted_at")) for r in items if (r.get("user") or {}).get("login") != self.me and r.get("submitted_at")]
            self.store.x("UPDATE mine SET first_review=? WHERE repo=? AND number=?", (min(times) if times else -1, repo, number))

    def save_daily(self):
        ups = [r for r in self.prs.values() if r["repo"] == UPSTREAM]
        v = {"open": len(ups), "mine_open": sum(1 for r in ups if r["mine"]),
             "issues": len(self.issues),
             "mine_merged": self.store.q("SELECT COUNT(*) FROM mine WHERE merged IS NOT NULL")[0][0]}
        self.store.x("INSERT OR REPLACE INTO daily VALUES (?, ?)", (day(), json.dumps(v)))

    # ---------------- local actions
    def mark_read(self, ids=None):
        if ids:
            marks = ",".join("?" * len(ids))
            self.store.x(f"UPDATE events SET read=1 WHERE id IN ({marks})", [int(i) for i in ids])
        else:
            self.store.x("UPDATE events SET read=1 WHERE read=0")
        self.view_cache = None
        self.publish_view()

    def record_test(self, repo, number, result, device, notes, shot=None):
        key = f"{repo}#{number}"
        rec = self.prs.get(key)
        if rec is None:
            raise ValueError(f"#{number} isn't an open PR")
        if result not in ("pass", "fail", "note") or device not in ("950", "hub"):
            raise ValueError("result must be pass, fail or note; device 950 or hub")
        self.store.x("INSERT INTO tests (at, repo, number, sha, device, result, notes, shot) VALUES (?,?,?,?,?,?,?,?)",
                     (time.time(), repo, number, rec["sha"], device, result, (notes or "")[:2000], shot))
        self.view_cache = None
        self.publish_view()

    # ---------------- the view the window draws
    def publish_view(self):
        self.publish("gh", self.view())

    def view(self):
        with self.lock:
            if self.view_cache is not None:
                return self.view_cache
            now = time.time()
            prs = list(self.prs.values())
            tests = {}
            for at, repo, number, sha, device, result, notes, shot in self.store.q(
                    "SELECT at, repo, number, sha, device, result, notes, shot FROM tests ORDER BY at DESC"):
                tests.setdefault(f"{repo}#{number}", []).append(
                    {"at": at, "sha": sha[:8], "device": device, "result": result, "notes": notes, "shot": shot})
            files_by = {f"{r['repo']}#{r['number']}": r["files"] for r in prs if r["repo"] == UPSTREAM}
            pairs = overlap_pairs(files_by)
            shared_with = {}
            for (a, b) in pairs:
                shared_with.setdefault(a, []).append(int(b.split("#")[1]))
                shared_with.setdefault(b, []).append(int(a.split("#")[1]))

            def card(r):
                key = f"{r['repo']}#{r['number']}"
                c = {k: r.get(k) for k in ("repo", "number", "title", "url", "user", "draft", "labels", "created",
                                           "updated", "ci", "review", "mergeable", "areas", "additions", "deletions",
                                           "changed_files", "comments", "build_url", "mine")}
                c["column"] = triage_column(r)
                c["stale"] = bool(r.get("updated") and now - r["updated"] > 7 * 86400)
                c["overlaps"] = sorted(set(shared_with.get(key, [])))
                c["tests"] = [dict(t, current=(t["sha"] == r["sha"][:8])) for t in tests.get(key, [])[:6]]
                if r["mine"]:
                    c["waiting_on"] = waiting_on(r)
                return c

            cards = sorted((card(r) for r in prs), key=lambda c: -(c["updated"] or 0))
            ups = [c for c in cards if c["repo"] == UPSTREAM]
            mine = [c for c in cards if c["mine"]]

            # my totals
            rows = self.store.q("SELECT number, title, created, closed, merged, first_review FROM mine")
            merged = [r for r in rows if r[4]]
            totals = {
                "open": sum(1 for c in mine if c["repo"] == UPSTREAM),
                "on_you": sum(1 for c in mine if c.get("waiting_on") == "you"),
                "on_reviewer": sum(1 for c in mine if c.get("waiting_on") in ("reviewer", "merge")),
                "drafts": sum(1 for c in mine if c["draft"]),
                "merged_7d": sum(1 for r in merged if now - r[4] < 7 * 86400),
                "merged_30d": sum(1 for r in merged if now - r[4] < 30 * 86400),
                "merged_all": len(merged),
                "closed_unmerged": sum(1 for r in rows if r[3] and not r[4]),
                "first_review_h": median_hours([(r[2], r[5]) for r in rows if r[5] and r[5] > 0 and r[5] <= (r[3] or now)][-20:]),
                "merge_h": median_hours([(r[2], r[4]) for r in merged][-20:]),
                "history": [{"number": r[0], "title": r[1], "created": r[2], "closed": r[3], "merged": r[4]}
                            for r in sorted(rows, key=lambda r: -(r[2] or 0))[:40]],
            }

            # maintainer view
            columns = [{"key": k, "title": t, "prs": [c for c in ups if c["column"] == k]} for k, t in COLUMNS]
            merged_closed = [c for c in self.closed if c.get("merged_at")]
            contributors = {}
            for c in merged_closed:
                who = (c.get("user") or {}).get("login") or "?"
                contributors[who] = contributors.get(who, 0) + 1
            stats = {
                "open": len(ups), "drafts": sum(1 for c in ups if c["draft"]),
                "opened_7d": self.counts.get("opened_7d"),
                "merged_7d": self.counts.get("merged_7d"),
                "merged_30d": self.counts.get("merged_30d"),
                "issues_opened_7d": self.counts.get("issues_opened_7d"),
                "issues_closed_7d": self.counts.get("issues_closed_7d"),
                "merge_h": median_hours([(ts(c["created_at"]), ts(c["merged_at"])) for c in merged_closed]),
                "conflicts": sum(1 for c in ups if c["mergeable"] is False),
                "ci_failing": sum(1 for c in ups if c["ci"]["state"] == "failing" and not c["draft"]),
                "ci_approval": sum(1 for c in ups if c["ci"]["state"] == "approval"),
                "stale": sum(1 for c in ups if c["stale"] and not c["draft"]),
                "contributors": sorted(contributors.items(), key=lambda kv: -kv[1]),
                "closed_seen": len(self.closed),
                "closed_window_days": round((now - min(ts(c["updated_at"]) for c in self.closed)) / 86400, 1) if self.closed else None,
            }
            shared = overlaps(files_by)
            pr_by_key = {f"{c['repo']}#{c['number']}": c for c in ups}
            overlap_view = [{"file": o["file"], "area": area(o["file"]), "noise": o["noise"],
                             "prs": [{"number": pr_by_key[k]["number"], "user": pr_by_key[k]["user"],
                                      "draft": pr_by_key[k]["draft"], "mine": pr_by_key[k]["mine"]} for k in o["prs"]]}
                            for o in shared[:150]]

            rel = self.releases[0] if self.releases else None
            since = ts(rel["published_at"]) if rel else 0
            if rel and self.release_merged[0] == rel["tag_name"]:
                merged_since = [p for p in self.release_merged[1] if (p["merged_at"] or 0) > since]
            else:
                merged_since = [{"number": c["number"], "title": c["title"], "user": (c.get("user") or {}).get("login"),
                                 "labels": [l["name"] for l in c.get("labels") or []], "merged_at": ts(c["merged_at"]),
                                 "url": c["html_url"]}
                                for c in merged_closed if ts(c["merged_at"]) > since and (c.get("base") or {}).get("ref") == "main"]
            release = {"latest": {"tag": rel["tag_name"], "name": rel.get("name"), "at": since, "url": rel["html_url"]} if rel else None,
                       "merged": sorted(merged_since, key=lambda p: p["merged_at"]),
                       "notes": release_notes(rel["tag_name"] if rel else None, merged_since),
                       "main": self.main}

            hw = [c for c in ups if not c["draft"] and (set(c["areas"] or ()) & set(HARDWARE) or "needs Hub test" in c["labels"])]
            hw.sort(key=lambda c: ("needs Hub test" not in c["labels"], not c["mine"], -(c["updated"] or 0)))

            iss = []
            for i in self.issues:
                labels = [l["name"] for l in i.get("labels") or []]
                iss.append({"number": i["number"], "title": i["title"], "user": (i.get("user") or {}).get("login"),
                            "labels": labels, "comments": i.get("comments", 0), "created": ts(i.get("created_at")),
                            "updated": ts(i.get("updated_at")), "url": i["html_url"]})
            issue_groups = [
                {"title": "No reply yet", "items": [i for i in iss if i["comments"] == 0 and i["user"] != MAINTAINER]},
                {"title": "Not labelled", "items": [i for i in iss if not i["labels"]]},
                {"title": "Waiting on the reporter", "items": [i for i in iss if "Waiting on issue reporter" in i["labels"]]},
                {"title": "Quiet for 14 days", "items": [i for i in iss if i["updated"] and now - i["updated"] > 14 * 86400]},
                {"title": "All open issues", "items": sorted(iss, key=lambda i: -(i["updated"] or 0))},
            ]

            evs = [{"id": r[0], "at": r[1], "level": r[2], "kind": r[3], "repo": r[4], "number": r[5], "title": r[6],
                    "text": r[7], "actor": r[8], "url": r[9], "read": bool(r[10])}
                   for r in self.store.q("SELECT id, at, level, kind, repo, number, title, text, actor, url, read "
                                         "FROM events ORDER BY id DESC LIMIT 300")]
            unread = self.store.q("SELECT COUNT(*) FROM events WHERE read=0 AND level='alert'")[0][0]
            trend = [{"day": d, **json.loads(v)} for d, v in self.store.q("SELECT day, v FROM daily ORDER BY day DESC LIMIT 60")][::-1]

            self.view_cache = {
                "me": {"user": self.me, "verified": self.api.verified, "authed": bool(self.api._token),
                       "error": self.error, "checking": self.checking,
                       "last_check": self.last_check, "next_check": self.next_check, "rate": self.api.rate,
                       "maintainer": MAINTAINER, "upstream": UPSTREAM, "fork": self.fork},
                "unread": unread, "mine": mine, "totals": totals, "columns": columns, "stats": stats,
                "overlaps": overlap_view, "release": release, "hardware": hw, "issues": issue_groups,
                "issue_count": len(iss), "events": evs, "trend": trend,
            }
            return self.view_cache
