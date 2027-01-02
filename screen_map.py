"""The screen map: what each page of the 950 looks like, and what each tap or key leads to.

The window learns as you use it. Every time the remote settles on a page, the
picture is filed under that page's name (taken from the remote's own state
reply: view, settings page, menu, selection, scroll). Every tap, key or jump is
remembered as "on this page, this led to that page". Next time, the window can
show the page straight away and swap in the real picture when it arrives.

Nothing here talks to the remote; pc_control.py feeds it pages and moves.
"""

import hashlib
import re
import sqlite3
import threading
import time
import zlib

W, H = 240, 320
FRAME_BYTES = W * H * 2
TAP_CELL = 16              # taps within the same 16x16 px cell count as the same tap
STATUS_ROWS = 30           # the status bar: rows refreshed from the latest real picture
STATUS_COLS = ((24, 72), (160, 240))   # signal on the left; battery, clock and USB on the right
# Pages that show the Hub's activities or devices: a change to the Hub's settings can change them.
HUB_VIEWS = {"activities", "activity_commands", "devices", "favorites"}


_ITEM = re.compile(r"/(dev|act)(-?\d+)")


def page_shape(key):
    """A page name without which device or activity it shows: "t|devices/dev3/list0" -> "t|devices/dev*/list0"."""
    return _ITEM.sub(lambda m: f"/{m.group(1)}*", key)


def view_of(key):
    """The view part of a stored key ("theme-neon|devices/list0" -> "devices")."""
    return key.split("|", 1)[-1].split("/", 1)[0]


# On the 950 grid the selection identifies a page after the swipe
# animation returns home_offset to zero. The other list's offset can linger.
GRID_SIZE = 6


def activity_grid(st):
    return max(0, int(st.get("selected_activity", 0))) // GRID_SIZE


def page_key(st):
    """A page's name from the remote's state reply, or None when it isn't a settled page."""
    if not st or not st.get("screen_on") or st.get("busy") or not st.get("settled"):
        return None
    view = st.get("view") or "unknown"
    if view == "activities" and not st.get("menu"):
        return f"activities/grid{activity_grid(st)}/list0"
    parts = [view]
    if view == "settings":
        parts.append(st.get("settings_page") or "-")
        selection = st.get("settings_selection")
        if type(selection) is int and selection >= 0:
            parts.append(f"sel{selection}")
            if st.get("local_focus"):
                parts.append("focus")
    if st.get("menu"):
        parts.append(f"menu{st.get('menu_selection', 0)}")
    if view in ("activity_commands", "favorites"):      # each activity has its own
        parts.append(f"act{st.get('selected_activity', -1)}")
    if view == "devices" and st.get("selected_device", -1) >= 0:
        parts.append(f"dev{st['selected_device']}")
    parts.append(f"list{st.get('list_offset', 0)}")
    if st.get("home_offset"):
        parts.append(f"home{st['home_offset']}")
    return "/".join(str(p) for p in parts)


def page_label(st):
    """A short human name for a page: "Devices", "Settings › display", "Activities › menu"."""
    view = (st.get("view") or "unknown").replace("_", " ")
    label = view[:1].upper() + view[1:]
    if st.get("view") == "settings" and st.get("settings_page"):
        label += f" › {st['settings_page'].replace('_', ' ')}"
    if st.get("menu"):
        label += " › menu"
    return label


def vertical_page_swipes(key):
    """These views use vertical swipes to move between selections or pages."""
    return bool(key and (view_of(key) == "settings" or re.search(r"(?:^|\|)activities/grid\d+/list0$", key)))


def action_sig(action, src=None):
    """The part of an action that decides where it leads, or None when the map can't predict it.

    Vertical page swipes have discrete destinations. List drags can scroll by varying amounts."""
    kind = action.get("kind")
    if kind == "key":
        return f"key:{int(action['code'])}"
    if kind == "tap":
        if int(action.get("ms", 0)) >= 450:
            return f"hold:{int(action['x']) // TAP_CELL}:{int(action['y']) // TAP_CELL}"
        return f"tap:{int(action['x']) // TAP_CELL}:{int(action['y']) // TAP_CELL}"
    if kind == "go":
        return f"go:{action['dest']}:{int(action.get('index', 0))}"
    if kind == "path":
        points = action.get("points") or []
        sig = swipe_sig(points)
        if not sig and vertical_page_swipes(src) and len(points) >= 2:
            dx = int(points[-1][0]) - int(points[0][0])
            dy = int(points[-1][1]) - int(points[0][1])
            if abs(dy) >= 40 and abs(dy) > 2 * abs(dx):
                return "swipe:up" if dy < 0 else "swipe:down"
        return sig
    return None


def swipe_sig(points):
    """A sideways swipe (the home pages, settings pages) as "swipe:left" or "swipe:right", else None.

    Up and down drags scroll lists by varying amounts, so the map leaves them to the drag preview."""
    if len(points) < 2:
        return None
    dx = int(points[-1][0]) - int(points[0][0])
    dy = int(points[-1][1]) - int(points[0][1])
    if abs(dx) >= 40 and abs(dx) > 2 * abs(dy):
        return "swipe:left" if dx < 0 else "swipe:right"
    return None


def with_fresh_status(page, live):
    """The stored page with the status bar (clock, battery, signal) copied from the latest real picture."""
    if not live or len(live) != FRAME_BYTES or len(page) != FRAME_BYTES:
        return page
    out = bytearray(page)
    for y in range(STATUS_ROWS):
        row = y * W * 2
        for x0, x1 in STATUS_COLS:
            out[row + 2 * x0:row + 2 * x1] = live[row + 2 * x0:row + 2 * x1]
    return bytes(out)


def content_hash(frame):
    """Compare LCD content without treating clock, battery or signal as a new page."""
    return hashlib.md5(with_fresh_status(frame, bytes(FRAME_BYTES))).digest()


class ScreenMap:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pages (key TEXT PRIMARY KEY, label TEXT, frame BLOB, seen REAL, uses INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS moves (src TEXT, sig TEXT, dst TEXT, seen REAL, times INTEGER DEFAULT 1,
                                              PRIMARY KEY (src, sig));
        """)
        # Jumps to the home pages learned from a refused jump (the remote stayed where it was): drop them.
        for dest, view in (("activity-commands", "activity_commands"), ("numpad", "numpad"), ("favorites", "favorites"),
                           ("gestures", "gestures"), ("activities", "activities"), ("devices", "devices")):
            self.db.execute("DELETE FROM moves WHERE sig LIKE ? AND dst NOT LIKE ?", (f"go:{dest}:%", f"%|{view}/%"))
        # Pages stored before page names carried the theme can't be matched to one: drop them.
        self.db.execute("DELETE FROM pages WHERE key NOT LIKE '%|%'")
        self.db.execute("DELETE FROM moves WHERE src NOT LIKE '%|%' OR dst NOT LIKE '%|%'")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(pages)")}
        for col in ("ui TEXT", "hub TEXT"):           # which remote_ui and Hub settings a page was stored under
            if col.split()[0] not in cols:
                self.db.execute(f"ALTER TABLE pages ADD COLUMN {col}")
        self.db.commit()

    def learn_page(self, key, label, frame, ui=None, hub=None):
        if not key or len(frame) != FRAME_BYTES:
            return
        blob = zlib.compress(frame, 6)
        with self.lock:
            self.db.execute("INSERT INTO pages (key, label, frame, seen, ui, hub) VALUES (?,?,?,?,?,?) "
                            "ON CONFLICT(key) DO UPDATE SET label=excluded.label, frame=excluded.frame, seen=excluded.seen, "
                            "ui=excluded.ui, hub=excluded.hub",
                            (key, label, blob, time.time(), ui, hub))
            self.db.commit()

    def page_versions(self, key):
        with self.lock:
            row = self.db.execute("SELECT ui, hub FROM pages WHERE key=?", (key,)).fetchone()
        return dict(zip(("ui", "hub"), row)) if row else {}

    def jump_pages(self):
        """One lookup for the map table, including lists with many stored positions."""
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT DISTINCT dst FROM moves WHERE sig LIKE 'go:%'")}

    def browse(self, theme, src, action):
        """Read only stored pictures. Never guess a tap from a different device."""
        prefix = theme + "|"
        if src and not src.startswith(prefix):
            return None
        with self.lock:
            if not src:
                row = self.db.execute("SELECT key FROM pages WHERE substr(key,1,?)=? ORDER BY seen DESC LIMIT 1",
                                      (len(prefix), prefix)).fetchone()
                src = row[0] if row else None
            if not src:
                return None
            key = src
            kind = action.get("kind")
            grid = re.fullmatch(r"activities/grid(\d+)/list0", src[len(prefix):])
            if kind == "path":
                points = action["points"]
                dx, dy = (int(points[-1][i]) - int(points[0][i]) for i in (0, 1))
                if view_of(src) != "settings" and abs(dy) > abs(dx) and abs(dy) >= 8:
                    if grid:
                        page = int(grid[1]) + (1 if dy < 0 else -1)
                        if page < 0:
                            return None
                        key = prefix + f"activities/grid{page}/list0"
                    elif src.startswith(prefix + "activities/list") and self._grid_home(prefix):
                        return None  # legacy focus variants have no reliable page number
                    else:
                        key = self._neighbor(src, dy < 0)
            if action and key == src:
                sig = action_sig(action, src)
                if not sig:
                    return None
                key = self._local_move(prefix, src, sig, action)
            if not key or not key.startswith(prefix):
                return None
            row = self.db.execute("SELECT label, frame FROM pages WHERE key=?", (key,)).fetchone()
        return (key, row[0], zlib.decompress(row[1])) if row else None

    def _grid_home(self, prefix):
        """Recognise the two-column 950 layout using previously observed tile hits."""
        stem = prefix + "activities/list"
        rows = self.db.execute("SELECT sig, dst FROM moves WHERE substr(src,1,?)=? AND sig LIKE 'tap:%'",
                               (len(stem), stem))
        for sig, dst in rows:
            match = re.fullmatch(r"tap:(\d+):(\d+)", sig)
            if not match:
                continue
            x, y = ((int(v) * TAP_CELL + TAP_CELL // 2) for v in match.groups())
            slot = self._tile(x, y)
            if slot is not None and slot % 2 and dst.startswith(prefix + f"activity_commands/act{slot}/"):
                return True
        return False

    @staticmethod
    def _tile(x, y):
        # The 950 grid has two 112 x 86 tiles per row with four-pixel gutters.
        col, dx = divmod(x - 6, 116)
        row, dy = divmod(y - 38, 90)
        if 0 <= col < 2 and 0 <= row < 3 and dx < 112 and dy < 86:
            return row * 2 + col
        return None

    def _local_move(self, prefix, src, sig, action):
        """Resolve a stored destination without creating a live gesture or changing the map."""
        home = prefix + "activities/list"
        grid = re.fullmatch(r"activities/grid(\d+)/list0", src[len(prefix):])
        if grid and sig.startswith("tap:"):
            slot = self._tile(int(action["x"]), int(action["y"]))
            if slot is None:
                return None
            index = int(grid[1]) * GRID_SIZE + slot
            return prefix + f"activity_commands/act{index}/list0"
        if sig in ("go:activities:0", "key:364") or (
                src.startswith(prefix + "activity_commands/") and sig == "swipe:right"):
            match = re.search(r"/act(\d+)/", src) if sig == "swipe:right" else None
            page = int(match[1]) // GRID_SIZE if match else 0
            target = prefix + f"activities/grid{page}/list0"
            if self.db.execute("SELECT 1 FROM pages WHERE key=?", (target,)).fetchone():
                return target
        if src.startswith(home) and sig.startswith("tap:") and self._grid_home(prefix):
            slot = self._tile(int(action["x"]), int(action["y"]))
            if slot is None:
                return None
            # Use the full button rectangle. Missing pictures must never fall
            # through to the last activity selected on a different page.
            return prefix + f"activity_commands/act{slot}/list0"
        row = self.db.execute("SELECT dst FROM moves WHERE src=? AND sig=?", (src, sig)).fetchone()
        if row:
            return row[0]
        if sig == "key:364" or (src.startswith(prefix + "activity_commands/") and sig == "swipe:right"):
            return home + "0"
        if sig == "key:102":
            return prefix + "devices/list0"
        if sig.startswith("go:"):
            row = self.db.execute("SELECT dst FROM moves WHERE sig=? AND substr(src,1,?)=? "
                                  "ORDER BY seen DESC LIMIT 1", (sig, len(prefix), prefix)).fetchone()
        return row[0] if row else None

    def _neighbor(self, src, down):
        """Only move within the same list, device, activity, menu and theme."""
        stem, sep, offset = src.rpartition("/list")
        if not sep or not offset.isdigit():
            return None
        prefix = stem + sep
        rows = self.db.execute("SELECT key FROM pages WHERE substr(key,1,?)=?", (len(prefix), prefix))
        offsets = [int(suffix) for (key,) in rows if (suffix := key[len(prefix):]).isdigit()]
        current = int(offset)
        if down:
            target = min((v for v in offsets if v > current), default=None)
        else:
            target = max((v for v in offsets if v < current), default=None)
        return prefix + str(target) if target is not None else None

    def pages(self):
        """Every stored page without its picture: key, label, seen, ui, hub."""
        with self.lock:
            rows = self.db.execute("SELECT key, label, seen, ui, hub FROM pages ORDER BY label, key").fetchall()
        return [dict(zip(("key", "label", "seen", "ui", "hub"), r)) for r in rows]

    def route_to(self, key):
        """A Go-to jump that has led to this page, as a destination name, or None."""
        with self.lock:
            row = self.db.execute("SELECT sig FROM moves WHERE dst=? AND sig LIKE 'go:%' ORDER BY seen DESC", (key,)).fetchone()
        return row[0].split(":")[1:] if row else None

    def forget(self):
        with self.lock:
            self.db.execute("DELETE FROM pages")
            self.db.execute("DELETE FROM moves")
            self.db.commit()

    def learn_move(self, src, sig, dst):
        if not (src and sig and dst):
            return
        with self.lock:
            row = self.db.execute("SELECT dst FROM moves WHERE src=? AND sig=?", (src, sig)).fetchone()
            if row and row[0] == dst:
                self.db.execute("UPDATE moves SET seen=?, times=times+1 WHERE src=? AND sig=?", (time.time(), src, sig))
            else:   # new, or the UI changed: the latest answer wins
                self.db.execute("INSERT OR REPLACE INTO moves (src, sig, dst, seen, times) VALUES (?,?,?,?,1)",
                                (src, sig, dst, time.time()))
            self.db.commit()

    def predict(self, src, sig, count=True, exact=False):
        """(page key, label, picture) the move led to last time, or None."""
        if not (src and sig):
            return None
        with self.lock:
            row = self.db.execute("SELECT p.key, p.label, p.frame FROM moves m JOIN pages p ON p.key = m.dst "
                                  "WHERE m.src=? AND m.sig=?", (src, sig)).fetchone()
            if not row and sig.startswith("go:"):
                # A jump lands on the same page from anywhere (within the same theme).
                ctx = src.split("|", 1)[0] + "|" if "|" in src else ""
                row = self.db.execute("SELECT p.key, p.label, p.frame FROM moves m JOIN pages p ON p.key = m.dst "
                                      "WHERE m.sig=? AND m.src LIKE ? ORDER BY m.seen DESC", (sig, ctx + "%")).fetchone()
            if not row and not exact and _ITEM.search(src):
                # The same move on another device's (or activity's) page, e.g. swiping back from any
                # device to the device list. Only when it led somewhere that isn't about that device.
                shape = page_shape(src)
                for cand in self.db.execute(
                        "SELECT m.src, p.key, p.label, p.frame FROM moves m JOIN pages p ON p.key = m.dst "
                        "WHERE m.sig=? AND m.src LIKE ? ORDER BY m.seen DESC LIMIT 50", (sig, shape.split("*")[0] + "%")):
                    if page_shape(cand[0]) == shape and not _ITEM.search(cand[1]):
                        row = cand[1:]
                        break
            if row and count:
                self.db.execute("UPDATE pages SET uses=uses+1 WHERE key=?", (row[0],))
                self.db.commit()
        if not row:
            return None
        return row[0], row[1], zlib.decompress(row[2])

    def swipe_map(self, theme, firmware, hub):
        """Read exact learned swipe edges and their compressed destination pictures."""
        prefix = theme + "|"
        with self.lock:
            rows = self.db.execute(
                "SELECT m.src, m.sig, m.dst, p.frame, p.ui, p.hub "
                "FROM moves m JOIN pages p ON p.key=m.dst "
                "WHERE substr(m.src,1,?)=? AND substr(m.dst,1,?)=? AND m.sig LIKE 'swipe:%' "
                "ORDER BY m.seen DESC LIMIT 240", (len(prefix), prefix, len(prefix), prefix)).fetchall()
        edges, frames = [], {}
        for src, sig, dst, blob, saved_ui, saved_hub in rows:
            if (firmware and saved_ui and firmware != saved_ui or
                    hub and saved_hub and hub != saved_hub and view_of(dst) in HUB_VIEWS):
                continue
            if dst not in frames and len(frames) >= 100:
                continue
            frames.setdefault(dst, blob)
            edges.append((src, sig.split(":", 1)[1], dst))
        return edges, frames

    def counts(self):
        with self.lock:
            return {"pages": self.db.execute("SELECT COUNT(*) FROM pages").fetchone()[0],
                    "moves": self.db.execute("SELECT COUNT(*) FROM moves").fetchone()[0]}

    def close(self):
        with self.lock:
            self.db.close()
