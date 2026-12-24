"""950 PC Control: drive the Harmony Elite 950 from this PC's mouse and keyboard.

    py -3.13 pc_control.py            open the window (Edge or Chrome app window)
    py -3.13 pc_control.py --sim      same, against a simulated 950 (no hardware)
    py -3.13 pc_control.py --no-window --port 8950

The window shows exactly what is on the remote's screen and sends your clicks,
drags and key presses to it through the input automation service in
`remote_ui` (Harmony-NG handset builds from `handset/main-port` 6c18593f on).

This bridge owns two persistent SSH sessions to the 950 (192.168.2.1 over USB
Ethernet): one runs input actions through `/tmp/ui_inject`, the other watches
the screen. Nothing is written to the remote. The helper must already be
installed with `python 950ui.py install` (tools/remote_automation).

The screen is mirrored by fingerprint: the watcher hashes the displayed
framebuffer page on the 950 (MD5, ~10-20 ms of its CPU) and sends the page,
compressed with BusyBox lzop, only when the hash differs from the frame the
window already shows. Each received frame is checked against that hash.
"""

import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import queue
import secrets
import socket
import shutil
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import zlib

import github_watch
import screen_map
import lzo1x

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
SHOTS = HERE / "shots"
SETTINGS_FILE = HERE / "settings.json"
W, H = 240, 320
FRAME_BYTES = W * H * 2

HOST = "root@192.168.2.1"
PC_IP = "192.168.2.2"     # ARES's side of the USB Ethernet link
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3",
       "-o", "UserKnownHostsFile=~/.ssh/harmony_ng_known_hosts", "-o", "StrictHostKeyChecking=yes",
       "-i", os.path.expanduser("~/.ssh/harmony_owner_ed25519"), "-o", "IdentitiesOnly=yes",
       "-c", "chacha20-poly1305@openssh.com", HOST, "sh"]

# Same key map and rules as tools/remote_automation/950ui.py.
KEYS = {
    "devices": 102, "activities": 364,
    "up": 103, "down": 108, "left": 105, "right": 106,
    "ok": 352, "exit": 174, "menu": 139,
    "info": 358, "guide": 395, "dvr": 389, "power": 116,
    "volup": 115, "voldown": 114, "mute": 113,
    "chup": 402, "chdown": 403, "prev": 412,
    "play": 207, "pause": 119, "record": 167, "ff": 159, "rew": 168, "stop": 128,
    "red": 398, "green": 399, "yellow": 400, "blue": 401,
    "lighton": 148, "lightoff": 149, "plugon": 202, "plugoff": 203,
    "rockerup": 78, "rockerdown": 74,
}
KEY_NAMES = {code: name for name, code in KEYS.items()}
POSSIBLY_LOCAL = {102, 364, 74, 78, 148, 149, 202, 203}
DESTINATIONS = dict(zip((
    "activities", "devices", "activity-commands", "numpad", "favorites", "gestures",
    "settings", "preferences", "display", "controls", "power", "system", "updates", "themes",
    "graphic-themes", "colour-themes", "wallpaper", "theme-schedule", "day-theme", "night-theme", "device",
), range(1, 22)))
MAX_MS = 10000
FRAME_MS = 12
MAX_SEGMENTS = 24
HELPER_VERSION = "remote-ui-automation-v1"

MOVING_FRAME_INTERVAL = {"settled": None, "2fps": 0.5, "5fps": 0.2}
IDLE_INTERVAL = {"2s": 2.0, "10s": 10.0, "off": None}
PREDICT = ("off", "line", "glow")   # predicted screen: off, console line only, line plus glow round the screen
DEFAULT_SETTINGS = {"body": "gloss", "buttons": "shaded", "moving": "2fps", "idle": "2s", "github": "1m", "predict": "line", "trail": "on"}

# Shell functions defined once per SSH session (BusyBox ash on the 950).
# Every reply ends with a sentinel line, so the bridge always knows where a
# reply stops. Only the watcher's pcc_chk sends binary data: one lzop stream,
# which is self-delimiting.
REMOTE_DEFS = r"""
B=/data/busybox; FB=/sys/class/graphics/fb0; UI=/tmp/ui_inject
S=$(cat $FB/stride 2>/dev/null); [ -n "$S" ] || S=480
pcc_page() { $B dd if=/dev/fb0 bs=$S skip=${1#*,} count=320 2>/dev/null; }
pcc_hello() {
  v=$($UI version 2>/dev/null); m=$($B md5sum $UI 2>/dev/null); u=$($B pidof remote_ui)
  l=no; $B --list 2>/dev/null | $B grep -qx lzop && l=yes
  echo "HELLO stride=$S pan=$(cat $FB/pan) version=$v helper=${m%% *} ui_pid=$u lzop=$l"
  echo "@@END"
}
pcc_chk() {
  st=$($UI state 2>&1); echo "S $st"; echo "C $($B head -n 1 /proc/stat)"
  case "$st" in *'"screen_on":true'*) ;; *) echo "@@END"; return ;; esac
  p=$(cat $FB/pan); h=$(pcc_page $p | $B md5sum); h=${h%% *}
  if [ "$h" = "$1" ]; then echo "H $h $p"
  else echo "F $h $p"; pcc_page $p | $B lzop -1 -c; echo; echo "P $(cat $FB/pan)"; fi
  echo "@@END"
}
pcc_state() { echo "S $($UI state 2>&1)"; echo "@@END"; }
pcc_do() { $UI "$@" 2>&1; echo "@@RC $?"; }
pcc_run() { rf=; [ "$1" = --rf ] && { rf=--rf; shift; }; printf '%s\n' "$@" | $UI $rf run 2>&1; echo "@@RC $?"; }
pcc_log() { $B tail -n $1 /tmp/remote_ui.log 2>&1; echo "@@END"; }
echo "@@DEFS"
"""


class StateBusy(RuntimeError):
    """`ui_inject state` answered with an error instead of the state, e.g. while another
    automation request (a gesture on the input channel) holds the service. The reply still
    ended with its sentinel, so the stream is in step: look again shortly, don't reconnect."""


class ChannelError(RuntimeError):
    pass


class Pipe:
    """Buffered reader for a subprocess pipe, with deadlines (Windows pipes can't select)."""

    def __init__(self, raw):
        self.raw = raw
        self.buf = bytearray()
        self.cv = threading.Condition()
        self.eof = False
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        try:
            while True:
                chunk = self.raw.read(65536)
                if not chunk:
                    break
                with self.cv:
                    self.buf += chunk
                    self.cv.notify_all()
        except (OSError, ValueError):
            pass
        with self.cv:
            self.eof = True
            self.cv.notify_all()

    def _wait(self, ready, deadline):
        with self.cv:
            while not ready():
                if self.eof:
                    raise ChannelError("connection closed")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ChannelError("timed out waiting for the remote")
                self.cv.wait(left)

    def readline(self, deadline):
        self._wait(lambda: b"\n" in self.buf, deadline)
        with self.cv:
            i = self.buf.index(b"\n")
            line = bytes(self.buf[:i])
            del self.buf[:i + 1]
        return line.rstrip(b"\r").decode("utf-8", "replace")

    def read(self, n, deadline):
        self._wait(lambda: len(self.buf) > 0, deadline)
        with self.cv:
            chunk = bytes(self.buf[:n])
            del self.buf[:len(chunk)]
        return chunk


class Channel:
    """One persistent shell on the 950 (or the simulator)."""

    def __init__(self, name, argv, log):
        self.name, self.argv, self.log = name, argv, log
        self.proc = None
        self.out = None
        self.lock = threading.Lock()

    def open(self, timeout=20):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0, creationflags=flags)
        self.out = Pipe(self.proc.stdout)
        threading.Thread(target=self._stderr, args=(self.proc.stderr,), daemon=True).start()
        self.send(REMOTE_DEFS)
        deadline = time.monotonic() + timeout
        while self.out.readline(deadline) != "@@DEFS":
            pass

    def _stderr(self, pipe):
        for raw in iter(pipe.readline, b""):
            text = raw.decode("utf-8", "replace").strip()
            if text:
                self.log("warn", f"{self.name}: {text}")

    def send(self, text):
        try:
            self.proc.stdin.write(text.encode("ascii") + (b"" if text.endswith("\n") else b"\n"))
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise ChannelError(f"{self.name}: {exc}") from exc

    def lines_until(self, sentinel, deadline):
        lines = []
        while True:
            line = self.out.readline(deadline)
            if line.startswith(sentinel):
                return lines, line
            lines.append(line)

    def close(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                proc.kill()
            except OSError:
                pass


# ------------------------------------------------------------------ helpers

def numeric(value, low, high, what):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{what} must be an integer {low}..{high}")
    return value


def canonical(action, rf_enabled):
    """Turn a window action into one helper command line, or raise ValueError."""
    kind = action.get("kind")
    if kind == "tap":
        x = numeric(action.get("x"), 0, W - 1, "x")
        y = numeric(action.get("y"), 0, H - 1, "y")
        ms = numeric(action.get("ms", 60), 20, MAX_MS, "ms")
        return f"tap {x} {y} {ms}", False
    if kind == "path":
        pts = action.get("points")
        if not isinstance(pts, list) or not 2 <= len(pts) <= MAX_SEGMENTS + 1:
            raise ValueError(f"a path has 1..{MAX_SEGMENTS} segments")
        sx = numeric(pts[0][0], 0, W - 1, "x")
        sy = numeric(pts[0][1], 0, H - 1, "y")
        words, total = [f"path {sx} {sy}"], FRAME_MS
        for p in pts[1:]:
            if not isinstance(p, list) or len(p) != 3:
                raise ValueError("path points are [x, y, ms]")
            px = numeric(p[0], 0, W - 1, "x")
            py = numeric(p[1], 0, H - 1, "y")
            ms = numeric(p[2], 0, MAX_MS, "ms")
            total += ms
            words.append(f"{px} {py} {ms}")
        if total > MAX_MS:
            raise ValueError("a contact can last at most 10 seconds")
        return " ".join(words), False
    if kind == "key":
        code = numeric(action.get("code"), 0, 767, "key code")
        if code not in KEY_NAMES:
            raise ValueError(f"key {code} is not on the 950")
        ms = numeric(action.get("ms", 60), 20, MAX_MS, "ms")
        if code not in POSSIBLY_LOCAL and not rf_enabled:
            raise PermissionError(f"{KEY_NAMES[code]} goes to the Hub over RF: turn RF keys on to send it")
        return f"key {code} {ms}", rf_enabled
    if kind == "go":
        dest = action.get("dest")
        if dest not in DESTINATIONS:
            raise ValueError(f"unknown destination {dest!r}")
        if dest == "device":
            return f"go {DESTINATIONS[dest]} {numeric(action.get('index'), 0, 65535, 'device index')}", False
        return f"go {DESTINATIONS[dest]}", False
    if kind == "wake":
        return "sleep 0", False
    raise ValueError(f"unknown action {kind!r}")


def describe(action):
    k = action.get("kind")
    if k == "tap":
        return "tap", f"{action['x']},{action['y']}", action.get("ms")
    if k == "path":
        p = action["points"]
        ms = sum(q[2] for q in p[1:]) + FRAME_MS
        return ("fling" if action.get("fling") else "drag"), f"{p[0][0]},{p[0][1]} → {p[-1][0]},{p[-1][1]}", ms
    if k == "key":
        return "key", f"{action.get('label') or KEY_NAMES.get(action['code'], '?')} ({action['code']})", action.get("ms")
    if k == "go":
        return "go", action["dest"] + (f" {action.get('index')}" if action["dest"] == "device" else ""), None
    if k == "wake":
        return "wake", "", None
    return k, "", None


def rgb565_to_png(rgb565, scale=1):
    rows = bytearray()
    for y in range(H):
        line = bytearray()
        for x in range(W):
            v = rgb565[2 * (y * W + x)] | (rgb565[2 * (y * W + x) + 1] << 8)
            px = bytes((((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31))
            line += px * scale
        for _ in range(scale):
            rows += b"\x00" + line

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W * scale, H * scale, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


def crop(page, stride):
    if stride == W * 2:
        return page[:FRAME_BYTES]
    return b"".join(page[r * stride:r * stride + W * 2] for r in range(H))


# ------------------------------------------------------------------ event bus

class Bus:
    def __init__(self):
        self.subs = set()
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()
        self.ever = False

    def subscribe(self):
        q = queue.Queue(maxsize=500)
        with self.lock:
            self.subs.add(q)
            self.ever = True
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.subs.discard(q)
            self.last_seen = time.monotonic()

    def publish(self, kind, data):
        msg = f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with self.lock:
            for q in list(self.subs):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    self.subs.discard(q)


# ------------------------------------------------------------------ the controller

class Controller:
    def __init__(self, argv_factory, bus, screens=None):
        self.argv_factory = argv_factory
        self.map = screens       # screen_map.ScreenMap, or None
        self.pc_ip = PC_IP       # None with the simulator: there is no USB link to wait for
        self.bus = bus
        self.settings = dict(DEFAULT_SETTINGS)
        try:
            saved = json.loads(SETTINGS_FILE.read_text("utf-8"))
            self.settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
        except (OSError, ValueError):
            pass
        self.rf = False          # never persisted: every start begins with RF keys off
        self.keep_awake = False
        self.input_on = True
        self.visible = True
        self.connected = False
        self.hello = {}
        self.status = "connecting"
        self.state = None
        self.state_at = 0.0
        self.frame = None        # cropped RGB565 bytes
        self.frame_hash = ""
        self.frame_seq = 0
        self.frame_meta = {}
        self.cpu_prev = None
        self.moving = False
        self.last_frame_at = 0.0
        self.last_action_at = 0.0
        self.actions = queue.Queue(maxsize=8)
        self.poke = threading.Event()
        self.gesture_no = 0
        self.inp = self.scr = None
        self.stop = threading.Event()
        self.in_gesture = threading.Event()   # set while the input channel runs an action
        self.busy_streak = 0
        self.ran_on_remote = False
        self.lag_probe = None   # (gesture no., sent, receipt) until the first picture after it
        self.pred = None        # the predicted screen being shown: {id, key, label, frame, t}
        self.pred_id = 0
        self.learn_from = None  # (page key, action) waiting for the page it leads to
        self.awaiting_settle = False   # an action ran; the next settled page answers it
        self.learned = None     # (page key, frame hash) last filed, so an unchanged page isn't rewritten

    # ---------------- logging and publishing
    def log(self, level, text):
        stamp = time.strftime("%H:%M:%S")
        try:
            print(f"{stamp} {level:5} {text}", flush=True)
        except (OSError, ValueError):
            pass  # a closed or odd console must never stop the bridge
        self.bus.publish("log", {"t": stamp, "level": level, "text": text})

    def set_status(self, status, detail=""):
        self.status = status
        self.bus.publish("status", {"status": status, "detail": detail, "hello": self.hello})

    def snapshot(self):
        return {"status": self.status, "hello": self.hello, "settings": self.settings, "rf": self.rf,
                "keep_awake": self.keep_awake, "input_on": self.input_on, "state": self.state,
                "frame": dict(self.frame_meta, seq=self.frame_seq) if self.frame else None,
                "map": self.map.counts() if self.map else None,
                "destinations": list(DESTINATIONS), "keys": KEYS, "possibly_local": sorted(POSSIBLY_LOCAL)}

    def save_settings(self):
        try:
            SETTINGS_FILE.write_text(json.dumps(self.settings, indent=1), "utf-8")
        except OSError as exc:
            self.log("warn", f"settings not saved: {exc}")

    # ---------------- connection
    def run(self):
        threading.Thread(target=self.screen_loop, daemon=True).start()
        threading.Thread(target=self.input_loop, daemon=True).start()
        link_since = None
        while not self.stop.is_set():
            if self.connected:
                self.stop.wait(1.0)
                continue
            # Until Windows gives the USB adapter its address there is nothing to connect to:
            # look twice a second (a local check, no traffic to the remote) and go the moment it's there.
            if not self.link_present():
                if link_since is not None or self.status != "offline":
                    self.set_status("offline", f"Waiting for the 950's USB connection ({self.pc_ip} isn't on this PC yet). "
                                               "Plug the remote in; it connects as soon as Windows has the adapter up.")
                link_since = None
                self.stop.wait(0.5)
                continue
            if link_since is None:
                link_since = time.monotonic()
                if self.pc_ip:
                    self.log("info", f"USB link up ({self.pc_ip}); connecting")
            self.connect()
            if self.connected and self.pc_ip:
                self.log("info", f"connected {time.monotonic() - link_since:.1f} s after the USB link came up")
            if not self.connected:
                self.stop.wait(1.5)   # the remote's SSH may still be starting, or it's waking

    def link_present(self):
        """True when this PC has its USB Ethernet address, so the 950 can be reached."""
        if not self.pc_ip:
            return True
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((self.pc_ip, 0))
            return True
        except OSError:
            return False

    def connect(self):
        self.set_status("connecting")
        chans = [Channel("input", self.argv_factory(), self.log), Channel("screen", self.argv_factory(), self.log)]
        errors = []

        def opener(ch):
            try:
                ch.open()
            except (ChannelError, OSError) as exc:
                errors.append(f"{ch.name}: {exc}")

        threads = [threading.Thread(target=opener, args=(c,)) for c in chans]
        t0 = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            for c in chans:
                c.close()
            self.set_status("offline", "; ".join(errors) + ". Is the 950 plugged in, with 192.168.2.2 on ARES's USB Ethernet adapter?")
            return
        self.inp, self.scr = chans
        try:
            with self.scr.lock:
                self.scr.send("pcc_hello")
                lines, _ = self.scr.lines_until("@@END", time.monotonic() + 10)
        except ChannelError as exc:
            self.drop(f"hello failed: {exc}")
            return
        hello = {}
        for line in lines:
            if line.startswith("HELLO "):
                for word in line[6:].split():
                    k, _, v = word.partition("=")
                    hello[k] = v
        self.hello = hello
        self.connected = True
        self.log("info", f"connected in {1000 * (time.monotonic() - t0):.0f} ms: remote_ui PID {hello.get('ui_pid') or '?'}, "
                         f"helper {hello.get('version') or 'missing'}, stride {hello.get('stride')}")
        if hello.get("version") != HELPER_VERSION:
            self.set_status("helper", "The input helper isn't on the remote (it lives in /tmp, so a restart removes it). "
                                      "Run  python 950ui.py install  in tools/remote_automation, then press Reconnect.")
        elif hello.get("lzop") != "yes":
            self.set_status("nolzop", "/data/busybox has no lzop applet, so the screen can't be mirrored.")
        elif hello.get("stride", "480").isdigit() and int(hello["stride"]) < W * 2:
            self.set_status("fbformat", f"unexpected framebuffer stride {hello['stride']}")
        else:
            self.set_status("online")
        self.frame_hash = ""
        self.poke.set()

    def drop(self, why):
        if self.connected or self.inp:
            self.log("error", f"link lost: {why}")
        self.connected = False
        for ch in (self.inp, self.scr):
            if ch:
                ch.close()
        self.inp = self.scr = None
        self.set_status("offline", why)

    def reconnect(self):
        self.drop("reconnect requested")

    # ---------------- screen watcher
    def screen_loop(self):
        while not self.stop.is_set():
            timeout = self.next_check_in()
            self.poke.wait(timeout)
            self.poke.clear()
            if not self.connected or self.status not in ("online",):
                continue
            if self.in_gesture.is_set():
                # The gesture's own receipt carries the state, and the automation service
                # answers one request at a time: look again once the gesture is done.
                continue
            try:
                frame_due = (not self.moving or
                             (MOVING_FRAME_INTERVAL[self.settings["moving"]] is not None and
                              time.monotonic() - self.last_frame_at >= MOVING_FRAME_INTERVAL[self.settings["moving"]]))
                if frame_due:
                    self.check_screen()
                else:
                    self.poll_state()
                self.busy_streak = 0
            except StateBusy as exc:
                self.busy_streak += 1
                if self.busy_streak in (1, 20):
                    self.log("info" if self.busy_streak == 1 else "warn",
                             f"screen: remote busy ({exc}); checking again" +
                             (" (still busy after 20 tries)" if self.busy_streak == 20 else ""))
                threading.Timer(0.3, self.poke.set).start()
            except ChannelError as exc:
                self.reopen_screen(str(exc))
            except (lzo1x.LzoError, ValueError) as exc:
                self.log("error", f"screen: {exc}")
                self.reopen_screen(f"screen stream out of step ({exc})")

    def reopen_screen(self, why):
        """Replace only the screen channel; the input channel (and any gesture on it) carries on."""
        self.log("warn", f"screen channel reset: {why}")
        old, self.scr = self.scr, None
        if old:
            old.close()
        ch = Channel("screen", self.argv_factory(), self.log)
        try:
            ch.open()
        except (ChannelError, OSError) as exc:
            ch.close()
            self.drop(f"screen channel couldn't reopen: {exc}")
            return
        self.scr = ch
        self.frame_hash = ""
        self.poke.set()

    def next_check_in(self):
        if self.moving:
            return 0.15
        idle = IDLE_INTERVAL[self.settings["idle"]]
        if idle is None:
            return None
        return idle if self.visible else max(idle, 10.0)

    @staticmethod
    def read_state(line):
        """The state JSON from an "S ..." line, or StateBusy for an error reply."""
        text = line[2:]
        if text.startswith("ui_inject: "):
            text = text[len("ui_inject: "):]
        try:
            st = json.loads(text)
        except ValueError:
            raise StateBusy(text[:160]) from None
        if not isinstance(st, dict) or st.get("ok") is False or "screen_on" not in st:
            raise StateBusy(str(st.get("status") or st.get("error") or text)[:160] if isinstance(st, dict) else text[:160])
        return st

    def parse_state(self, line):
        st = self.read_state(line)
        self.state, self.state_at = st, time.monotonic()
        settled = bool(st.get("settled")) and not st.get("busy")
        self.moving = bool(st.get("screen_on")) and not settled
        self.bus.publish("state", st)
        return st

    def poll_state(self):
        t0 = time.monotonic()
        with self.scr.lock:
            self.scr.send("pcc_state")
            lines, _ = self.scr.lines_until("@@END", t0 + 10)
        for line in lines:
            if line.startswith("S "):
                self.parse_state(line)
        self.bus.publish("link", {"rtt": round(1000 * (time.monotonic() - t0), 1)})
        if not self.moving:
            self.poke.set()  # settled: fetch the final frame now

    def check_screen(self):
        t0 = time.monotonic()
        stride = int(self.hello.get("stride") or 480)
        frame = None
        nbytes = 0
        busy = None
        unchanged = False
        with self.scr.lock:
            ch = self.scr
            ch.send(f"pcc_chk {self.frame_hash or 'none'}")
            deadline = t0 + 15
            rtt = None
            while True:
                line = ch.out.readline(deadline)
                if line.startswith("S "):
                    rtt = 1000 * (time.monotonic() - t0)
                    try:
                        self.parse_state(line)
                    except StateBusy as exc:
                        busy = exc   # read on to @@END so the stream stays in step
                elif line.startswith("C "):
                    self.cpu(line[2:])
                elif line.startswith("H "):
                    unchanged = True
                elif line.startswith("F "):
                    _, want, pan = line.split()

                    def counted(n, _d=deadline):
                        nonlocal nbytes
                        chunk = ch.out.read(n, _d)
                        nbytes += len(chunk)
                        return chunk

                    t1 = time.monotonic()
                    page = lzo1x.read_lzop(counted)
                    t2 = time.monotonic()
                    frame = (want, pan, page, t1, t2)
                elif line.startswith("P "):
                    after = line[2:]
                    if frame and after != frame[1]:
                        frame = frame[:1] + ("torn",) + frame[2:]
                elif line == "@@END":
                    break
                elif line:
                    self.log("warn", f"screen: {line[:200]}")
        if rtt is not None:
            self.bus.publish("link", {"rtt": round(rtt, 1)})
        if busy is not None:
            raise busy
        if self.state and not self.state.get("screen_on"):
            self.bus.publish("screen", {"on": False})
            self.report_lag("(screen off) checked")
            self.learn_from = None
            self.end_prediction("screen off")
            return
        if frame is None:
            if unchanged and not self.moving:
                self.report_lag("unchanged, confirmed")
                self.page_settled()
            return
        want, pan, page, t1, t2 = frame
        if len(page) != stride * H:
            raise ValueError(f"page of {len(page)} bytes, expected {stride * H}")
        got = hashlib.md5(page).hexdigest()
        verified = got == want and pan != "torn"
        self.frame = crop(page, stride)
        self.frame_hash = got
        self.frame_seq += 1
        self.last_frame_at = time.monotonic()
        self.frame_meta = {"seq": self.frame_seq, "verified": verified, "bytes": nbytes,
                           "fetch_ms": round(1000 * (t2 - t0)), "decode_ms": round(1000 * (t2 - t1)),
                           "md5": got[:8], "at": time.time()}
        self.bus.publish("frame", self.frame_meta)
        if verified and not self.moving:
            self.report_lag(f"shown (fetch {self.frame_meta['fetch_ms']} ms, {nbytes // 1024} KB)")
            self.page_settled()
        if not verified:
            # The screen changed while it was read: look again shortly.
            threading.Timer(0.2, self.poke.set).start()

    def cpu(self, text):
        parts = text.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return
        vals = [int(v) for v in parts[1:]]
        total, idle = sum(vals), vals[3] + (vals[4] if len(vals) > 4 else 0)
        now = (total, idle, time.monotonic())
        if self.cpu_prev and now[0] > self.cpu_prev[0]:
            dt, di = now[0] - self.cpu_prev[0], now[1] - self.cpu_prev[1]
            self.bus.publish("cpu", {"pct": round(100 * (dt - di) / dt), "over_s": round(now[2] - self.cpu_prev[2], 1)})
        self.cpu_prev = now

    # ---------------- input
    def submit(self, action):
        if not self.input_on:
            raise PermissionError("PC control is off: the window only mirrors the remote")
        try:
            self.actions.put_nowait(action)
        except queue.Full:
            raise PermissionError("too many actions queued; wait for the remote to catch up")

    def input_loop(self):
        while not self.stop.is_set():
            action = self.actions.get()
            if action is None:
                return
            try:
                self.perform(action)
            except ChannelError as exc:
                self.receipt(action, "error", f"link lost: {exc}", None, None)
                self.drop(str(exc))
            except Exception as exc:  # report, never replay
                try:
                    self.receipt(action, "error", f"{type(exc).__name__}: {exc}", None, None)
                except Exception:
                    pass

    def ui_call(self, line, timeout):
        t0 = time.monotonic()
        with self.inp.lock:
            self.inp.send(line)
            lines, rc_line = self.inp.lines_until("@@RC", t0 + timeout)
        return lines, int(rc_line.split()[1]), 1000 * (time.monotonic() - t0)

    def fresh_state(self):
        for attempt in range(3):
            with self.inp.lock:
                self.inp.send("pcc_state")
                lines, _ = self.inp.lines_until("@@END", time.monotonic() + 10)
            for line in lines:
                if line.startswith("S "):
                    try:
                        return self.parse_state(line)
                    except StateBusy:
                        break
            else:
                return None
            time.sleep(0.15)
        return None   # treated as "busy": the caller wakes instead of touching

    def perform(self, action):
        self.in_gesture.set()
        sent = time.monotonic()
        self.ran_on_remote = False
        try:
            self._perform(action)
        finally:
            if self.ran_on_remote and not action.get("quiet"):
                self.lag_probe = (self.gesture_no, sent, time.monotonic())
                self.awaiting_settle = True
            else:
                if self.pred:
                    self.end_prediction(None, cancelled=True)
                if not action.get("quiet"):
                    # The window may be showing its own guess (a drag): tell it the action didn't run.
                    self.bus.publish("predict_end", {"id": 0, "ms": None, "label": None, "cancelled": True, "matched": None})
            self.in_gesture.clear()
            self.poke.set()

    # ---------------- the screen map and predicted screens
    def start_prediction(self, action):
        """Show what this action led to last time, or that the window is waiting, before it runs."""
        self.learn_from = None
        if action.get("quiet") or action["kind"] == "wake":
            return
        sig = screen_map.action_sig(action)
        fresh = (self.state if self.state and not self.moving and time.monotonic() - self.state_at < 3 else None)
        if fresh is None and sig:
            fresh = self.fresh_state()   # one short question (about 15 ms) so the move can be learned
        src = screen_map.page_key(fresh)
        if sig and src:
            self.learn_from = (src, sig)
        if self.settings.get("predict") == "off" or not sig:
            return
        hit = self.map.predict(src, sig) if self.map else None
        local = action["kind"] != "key" or action.get("code") in (364, 102)
        if not hit and not local:
            return   # an RF key that the map hasn't seen: it usually leaves the screen as it is
        self.pred_id += 1
        if hit:
            key, label, page = hit
            self.pred = {"id": self.pred_id, "key": key, "label": label, "t": time.monotonic(),
                         "frame": screen_map.with_fresh_status(page, self.frame)}
            self.bus.publish("predict", {"id": self.pred_id, "kind": "map", "label": label})
        else:
            self.pred = {"id": self.pred_id, "key": None, "label": None, "t": time.monotonic(), "frame": None}
            data = {"id": self.pred_id, "kind": "wait", "label": "not mapped yet"}
            if action["kind"] == "tap":
                data["at"] = [int(action["x"]), int(action["y"])]
            self.bus.publish("predict", data)

    def peek(self, direction):
        """The picture a sideways swipe led to last time from the current page, or None."""
        if direction not in ("left", "right") or not self.map:
            return None
        hit = self.map.predict(screen_map.page_key(self.state), f"swipe:{direction}", count=False)
        return screen_map.with_fresh_status(hit[2], self.frame) if hit else None

    def end_prediction(self, label, cancelled=False):
        pred, self.pred = self.pred, None
        if not pred:
            return
        key = screen_map.page_key(self.state)
        self.bus.publish("predict_end", {
            "id": pred["id"], "ms": round(1000 * (time.monotonic() - pred["t"])), "label": label,
            "cancelled": cancelled, "matched": (pred["key"] == key) if pred["key"] and not cancelled else None})

    def page_settled(self):
        """The remote is resting on a page with an exact picture: file it, the move that led here, end any prediction."""
        st = self.state
        key = screen_map.page_key(st)
        label = screen_map.page_label(st) if st else None
        if self.map and key and self.frame and self.learned != (key, self.frame_hash):
            self.map.learn_page(key, label, self.frame)
            self.learned = (key, self.frame_hash)
            self.bus.publish("map", self.map.counts())
        if self.map and self.learn_from and key:
            self.map.learn_move(*self.learn_from, key)
        self.learn_from = None
        if self.pred:
            self.end_prediction(label)
        elif self.awaiting_settle:
            # No guess of the bridge's own, but the window may be showing a drag preview.
            self.bus.publish("predict_end", {"id": 0, "ms": None, "label": label, "cancelled": False, "matched": None})
        self.awaiting_settle = False

    def report_lag(self, how):
        """Log once per gesture: when the remote answered, and when the window showed the result."""
        probe, self.lag_probe = self.lag_probe, None
        if not probe:
            return
        no, sent, done = probe
        now = time.monotonic()
        self.log("info", f"timing #{no}: remote answered {round(1000 * (done - sent))} ms after sending; "
                         f"picture {how} {round(1000 * (now - done))} ms after that")

    def _perform(self, action):
        if not self.connected or self.status != "online":
            self.receipt(action, "refused", "not connected", None, None)
            return
        try:
            cmd, rf = canonical(action, self.rf)
        except PermissionError as exc:
            self.receipt(action, "refused", str(exc), None, None)
            return
        # A touch acts only on a screen the window has confirmed. If the
        # remote may have blanked since we last looked, look first; if it is
        # off, wake it instead of touching blind.
        if action["kind"] in ("tap", "path"):
            st = self.state if time.monotonic() - self.state_at < 1.0 else self.fresh_state()
            if not st or not st.get("screen_on") or st.get("busy"):
                why = "the remote's screen was off" if st and not st.get("screen_on") else "the remote was busy"
                lines, rc, ms = self.ui_call("pcc_run 'sleep 0'", 20)
                self.receipt(action, "woke", f"{why}: woke it instead of touching. Click again.", self.first_json(lines), ms)
                self.poke.set()
                return
        self.start_prediction(action)
        timeout = 25 + MAX_MS / 1000
        if action["kind"] == "wake":
            lines, rc, ms = self.ui_call("pcc_run 'sleep 0'", timeout)
        else:
            lines, rc, ms = self.ui_call(f"pcc_do {'--rf ' if rf else ''}{cmd}", timeout)
        self.last_action_at = time.monotonic()
        self.ran_on_remote = True
        reply = self.first_json(lines)
        other = [l for l in lines if not l.lstrip().startswith("{") and not l.startswith("ui_inject: {")]
        if reply is not None:
            self.state, self.state_at = reply, time.monotonic()
            self.moving = bool(reply.get("screen_on")) and not (reply.get("settled") and not reply.get("busy"))
            self.bus.publish("state", reply)
        if rc == 0 and reply and reply.get("ok"):
            status = reply.get("status", "ok")
            if action["kind"] == "wake" and status == "state":
                status = "woke"
            self.receipt(action, status, "", reply, ms)
        else:
            why = (reply or {}).get("status") or "; ".join(other)[:200] or f"exit {rc}"
            self.receipt(action, "refused" if reply else "error", why, reply, ms)
        self.poke.set()

    @staticmethod
    def first_json(lines):
        for line in lines:
            text = line[len("ui_inject: "):] if line.startswith("ui_inject: {") else line
            if text.lstrip().startswith("{"):
                try:
                    return json.loads(text)
                except ValueError:
                    pass
        return None

    def receipt(self, action, status, detail, reply, ms):
        if action.get("quiet") and status == "woke":
            return  # Keep awake's own wakes stay out of the table and log
        self.gesture_no += 1
        what, where, length = describe(action)
        r = (reply or {}).get("receipt") or {}
        row = {"n": self.gesture_no, "what": what, "where": where, "ms": length, "status": status,
               "detail": detail, "ack_ms": round(ms) if ms is not None else None,
               "view": (reply or {}).get("view"), "settings_page": (reply or {}).get("settings_page"),
               "settled": (reply or {}).get("settled"), "frames": r.get("frames"),
               "expected_frames": r.get("expected_frames"), "mismatch": r.get("mismatch"),
               "reply": reply}
        self.bus.publish("receipt", row)
        level = "info" if status in ("verified", "jumped", "state", "woke") else "warn"
        took = f" ({row['ack_ms']} ms)" if ms is not None else ""
        self.log(level, f"#{row['n']} {what} {where}: {status}{' - ' + detail if detail else ''}{took}")

    def remote_log(self, n):
        scr = self.scr
        if not self.connected or scr is None:
            raise PermissionError("not connected")
        with scr.lock:
            scr.send(f"pcc_log {int(n)}")
            lines, _ = scr.lines_until("@@END", time.monotonic() + 10)
        return lines

    def keep_awake_loop(self):
        while not self.stop.wait(5):
            if (self.keep_awake and self.connected and self.status == "online" and self.actions.empty() and
                    time.monotonic() - self.last_action_at > 10):
                self.last_action_at = time.monotonic()
                try:
                    self.actions.put_nowait({"kind": "wake", "quiet": True})
                except queue.Full:
                    pass


# ------------------------------------------------------------------ HTTP

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "PCControl/1"
    ctl: Controller = None
    gh: "github_watch.Watcher" = None
    token = ""
    port = 0

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _token_ok(self, query):
        return secrets.compare_digest(self.headers.get("X-PCC-Token") or query.get("t", [""])[0], self.token)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if url.path == "/events":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self.events()
        if url.path == "/frame":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            frame = self.ctl.frame
            if frame is None:
                return self._send(404, {"error": "no frame yet"})
            return self._send(200, frame, "application/octet-stream", {"X-Frame-Seq": str(self.ctl.frame_seq)})
        if url.path == "/peek":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            page = self.ctl.peek(query.get("dir", [""])[0])
            if page is None:
                return self._send(404, {"error": "not in the map"})
            return self._send(200, page, "application/octet-stream")
        if url.path == "/predicted":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            pred = self.ctl.pred
            if not pred or not pred.get("frame") or str(pred["id"]) != query.get("id", [""])[0]:
                return self._send(404, {"error": "no such prediction"})
            return self._send(200, pred["frame"], "application/octet-stream")
        if url.path == "/api/snapshot":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, self.ctl.snapshot())
        if url.path == "/api/gh":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, self.gh.view() if self.gh else {"disabled": True})
        if url.path == "/api/log":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            n = query.get("n", ["60"])[0]
            try:
                return self._send(200, {"lines": self.ctl.remote_log(min(int(n), 500) if n.isdigit() else 60)})
            except (PermissionError, ChannelError) as exc:
                return self._send(409, {"error": str(exc)})
        rel = "index.html" if url.path in ("/", "/index.html") else url.path.lstrip("/")
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents or not target.is_file():
            return self._send(404, {"error": "not found"})
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
                 ".json": "application/json"}.get(target.suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), ctype)

    def events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q = self.ctl.bus.subscribe()
        try:
            self.wfile.write(f"event: snapshot\ndata: {json.dumps(self.ctl.snapshot())}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = b": keepalive\n\n"
                self.wfile.write(msg)
                self.wfile.flush()
        except (OSError, ValueError):
            pass
        finally:
            self.ctl.bus.unsubscribe(q)

    def do_POST(self):
        if not self._host_ok() or not self._token_ok({}):
            return self._send(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        path = urllib.parse.urlsplit(self.path).path
        ctl = self.ctl
        try:
            if path == "/api/act":
                ctl.submit(body)
                return self._send(202, {"queued": True})
            if path == "/api/settings":
                for k, v in body.items():
                    if k == "rf":
                        ctl.rf = bool(v)
                        ctl.log("warn" if ctl.rf else "info", f"RF keys {'ON: keys that go to the Hub will be sent' if ctl.rf else 'off'}")
                    elif k == "keep_awake":
                        ctl.keep_awake = bool(v)
                    elif k == "input_on":
                        ctl.input_on = bool(v)
                    elif k == "visible":
                        ctl.visible = bool(v)
                        if ctl.visible:
                            ctl.poke.set()
                    elif k in DEFAULT_SETTINGS and isinstance(v, str):
                        allowed = {"body": ("gloss", "flat"), "buttons": ("shaded", "flat"),
                                   "moving": tuple(MOVING_FRAME_INTERVAL), "idle": tuple(IDLE_INTERVAL),
                                   "github": tuple(github_watch.INTERVALS), "predict": PREDICT, "trail": ("on", "off")}[k]
                        if v not in allowed:
                            raise ValueError(f"{k} must be one of {allowed}")
                        ctl.settings[k] = v
                        ctl.save_settings()
                        ctl.poke.set()
                        if k == "github" and self.gh and v != "off":
                            self.gh.check_now()
                    else:
                        raise ValueError(f"unknown setting {k}")
                ctl.bus.publish("settings", {"settings": ctl.settings, "rf": ctl.rf, "keep_awake": ctl.keep_awake,
                                             "input_on": ctl.input_on})
                return self._send(200, {"ok": True})
            if path == "/api/shot":
                if ctl.frame is None:
                    raise PermissionError("no frame yet")
                SHOTS.mkdir(exist_ok=True)
                out = SHOTS / time.strftime("950-%Y%m%d-%H%M%S.png")
                out.write_bytes(rgb565_to_png(ctl.frame, int(body.get("scale", 1)) if body.get("scale") in (1, 2, 3) else 1))
                ctl.log("info", f"saved {out}")
                return self._send(200, {"path": str(out)})
            if path.startswith("/api/gh/"):
                return self.gh_post(path[8:], body)
            if path == "/api/reconnect":
                ctl.reconnect()
                return self._send(200, {"ok": True})
            if path == "/api/refresh":
                ctl.frame_hash = ""
                ctl.poke.set()
                return self._send(200, {"ok": True})
        except PermissionError as exc:
            return self._send(409, {"error": str(exc)})
        except (ValueError, TypeError, KeyError) as exc:
            return self._send(400, {"error": str(exc)})
        return self._send(404, {"error": "unknown"})


    def gh_post(self, what, body):
        gh = self.gh
        if gh is None:
            raise PermissionError("the GitHub panel is off (--no-github)")
        if what == "check":
            gh.check_now()
            return self._send(202, {"queued": True})
        if what == "read":
            ids = body.get("ids")
            gh.mark_read([int(i) for i in ids] if ids else None)
            return self._send(200, {"ok": True})
        if what == "open":
            # Links open in the normal browser, never in this app window. Only GitHub pages.
            url = str(body.get("url") or "")
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "https" or parts.netloc != "github.com":
                raise ValueError("only https://github.com/ links open from here")
            if body.get("id"):
                gh.mark_read([int(body["id"])])
            if hasattr(os, "startfile"):
                os.startfile(url)
            else:
                webbrowser.open(url)
            return self._send(200, {"ok": True})
        if what == "test":
            number = int(body.get("number"))
            shot = None
            if body.get("shot"):
                if self.ctl.frame is None:
                    raise PermissionError("no screen to attach yet")
                folder = SHOTS / f"pr-{number}"
                folder.mkdir(parents=True, exist_ok=True)
                out = folder / time.strftime("950-%Y%m%d-%H%M%S.png")
                out.write_bytes(rgb565_to_png(self.ctl.frame, 1))
                shot = str(out)
                self.ctl.log("info", f"saved {out} for PR #{number}")
            gh.record_test(str(body.get("repo") or github_watch.UPSTREAM), number, str(body.get("result")),
                           str(body.get("device") or "950"), str(body.get("notes") or ""), shot)
            return self._send(200, {"ok": True, "shot": shot})
        return self._send(404, {"error": "unknown"})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def find_browser():
    candidates = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                           Path(base) / "Google/Chrome/Application/chrome.exe"]
    for c in candidates:
        if c.is_file():
            return str(c)
    for name in ("msedge", "google-chrome", "chromium", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


EDGE_PROFILE = HERE / ".edge-harmony-ng"


def seed_profile():
    """A bare browser profile for the window only, named harmony-ng, created before the first launch."""
    prefs = EDGE_PROFILE / "Default" / "Preferences"
    if prefs.exists():
        return
    prefs.parent.mkdir(parents=True, exist_ok=True)
    prefs.write_text(json.dumps({"profile": {"name": "harmony-ng", "exit_type": "Normal"},
                                 "browser": {"has_seen_welcome_page": True}}), "utf-8")
    (EDGE_PROFILE / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {"name": "harmony-ng"}}, "last_used": "Default"}}), "utf-8")


def window_box():
    """Window size and position that fit the screen's work area (above the taskbar)."""
    w, h, x, y = 960, 1330, 40, 0
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        # This process isn't DPI-aware, so Windows answers in scaled pixels, the units Edge's
        # --window-size uses.
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
            aw, ah = r.right - r.left, r.bottom - r.top
            h = min(h, ah)
            w = min(w, aw)
            x, y = r.left + min(40, max(0, aw - w)), r.top
    except (AttributeError, OSError):
        pass
    return w, h, x, y


def open_window(url):
    # An app window (no tabs, no address bar) in its own profile folder next to the app, so
    # your normal Edge profiles are never used. Add-ons and sync are off and the first-run
    # pages are skipped: a new profile otherwise signs in with an account already on the PC,
    # syncs your extensions and opens their welcome pages in a second window.
    browser = find_browser()
    if not browser:
        webbrowser.open(url)
        return
    seed_profile()
    w, h, x, y = window_box()
    subprocess.Popen([browser, f"--app={url}", f"--window-size={w},{h}", f"--window-position={x},{y}",
                      f"--user-data-dir={EDGE_PROFILE}", "--profile-directory=Default",
                      "--no-first-run", "--no-default-browser-check",
                      "--disable-extensions", "--disable-sync", "--disable-background-networking",
                      # Edge's automatic sign-in with an account already on the PC (feature name
                      # found in msedge.dll 158; --disable-sync alone doesn't stop the sign-in).
                      "--disable-features=msImplicitSignin"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="950 PC Control")
    ap.add_argument("--port", type=int, default=8950)
    ap.add_argument("--sim", action="store_true", help="use a simulated 950 (sim950.py)")
    ap.add_argument("--no-window", action="store_true", help="don't open a window; print the URL")
    ap.add_argument("--keep-running", action="store_true", help="keep running after the window closes")
    ap.add_argument("--no-github", action="store_true", help="don't watch GitHub")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    if args.sim:
        def argv_factory():
            return [sys.executable, "-u", str(HERE / "sim950.py")]
    else:
        def argv_factory():
            return list(SSH)
    bus = Bus()
    screens = screen_map.ScreenMap(HERE / ("screen-map-sim.sqlite" if args.sim else "screen-map.sqlite"))
    ctl = Controller(argv_factory, bus, screens)
    if args.sim:
        ctl.pc_ip = None
    Handler.ctl = ctl
    Handler.token = secrets.token_urlsafe(24)
    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit("no free port")
    Handler.port = server.server_address[1]
    url = f"http://127.0.0.1:{Handler.port}/?t={Handler.token}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=ctl.run, daemon=True).start()
    threading.Thread(target=ctl.keep_awake_loop, daemon=True).start()
    if not args.no_github:
        Handler.gh = github_watch.Watcher(bus.publish, lambda: ctl.settings.get("github", "1m"), ctl.log)
        threading.Thread(target=Handler.gh.run, daemon=True).start()
    print(f"950 PC Control{' (simulated 950)' if args.sim else ''}: {url}", flush=True)
    if not args.no_window:
        open_window(url)
    try:
        while True:
            time.sleep(1)
            # Closing the window ends the app (after a grace period for reloads).
            if (not args.keep_running and not args.no_window and bus.ever and not bus.subs and
                    time.monotonic() - bus.last_seen > 8):
                print("window closed; exiting", flush=True)
                break
    except KeyboardInterrupt:
        pass
    ctl.stop.set()
    if Handler.gh:
        Handler.gh.stop.set()
        Handler.gh.poke.set()
    ctl.drop("exiting")
    server.shutdown()


if __name__ == "__main__":
    main()
