"""ng-pc (Harmony-NG PC Control): drive the Harmony Elite 950 from this PC's mouse and keyboard.

    py -3.13 pc_control.py            open the window (Edge or Chrome app window)
    py -3.13 pc_control.py --sim      same, against a simulated 950 (no hardware)
    py -3.13 pc_control.py --no-window --port 8950

The window shows exactly what is on the remote's screen and sends your clicks,
drags and key presses to it through the input automation service in
`remote_ui` (Harmony-NG handset builds from `handset/main-port` 6c18593f on).

This bridge owns two persistent SSH sessions to the 950 (192.168.2.1 over USB
Ethernet): one runs input actions through `/tmp/ui_inject`, the other watches
the screen. Nothing is written to the remote, except ng-pc's small input helper,
which Setup installs in /tmp with an md5 check (setup_check.py) when the user
presses Install, and puts back after the remote restarts. A remote whose firmware
has no automation service is shown view only.

The screen is mirrored by fingerprint: the watcher hashes the displayed
framebuffer page on the 950 (MD5, ~10-20 ms of its CPU) and sends the page,
compressed with BusyBox lzop (gzip where the BusyBox has no lzop), only when the
hash differs from the frame the window already shows. Each received frame is checked against that hash.
"""

import argparse
import hashlib
import http.server
import logging
from logging.handlers import RotatingFileHandler
import json
import tarfile
import os
from pathlib import Path
import queue
import re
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
import base64
import zlib

import backups
import github_watch
import hub_discovery
import screen_map
import offline_map
import setup_check
import lzo1x

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
SHOTS = HERE / "shots"
SETTINGS_FILE = HERE / "settings.json"
W, H = 240, 320
FRAME_BYTES = W * H * 2

HOST = "root@192.168.2.1"
PC_IP = "192.168.2.2"     # ARES's side of the USB Ethernet link
def ssh_argv(key_path, shell=True):
    """SSH to the remote with Harmony-NG's owner key. The remote's host key is checked against
    Harmony-NG's own records (harmony_ng_known_hosts_remotes, then the older harmony_ng_known_hosts).
    A remote never seen before is recorded on first use: it answers over its own USB cable,
    which Harmony-NG's tools treat as trusted too. A changed key stops the connection, and
    Setup explains it and offers to trust the new one."""
    hosts = " ".join('"' + str(p).replace("\\", "/") + '"' for p in setup_check.known_hosts_files())
    argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3",
            "-o", f"UserKnownHostsFile={hosts}", "-o", "StrictHostKeyChecking=accept-new",
            "-i", key_path, "-o", "IdentitiesOnly=yes",
            "-c", "chacha20-poly1305@openssh.com", HOST]
    return argv + ["sh"] if shell else argv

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
DEFAULT_SETTINGS = {"input_on": False, "body": "gloss", "buttons": "shaded", "moving": "2fps", "idle": "2s", "github": "1m", "predict": "line", "trail": "on",
                    "hub_address": "", "backup_root": "", "github_user": "", "backup_hub": "daily", "backup_950": "weekly+changes", "backup_950_size": "most",
                    # Setup: the key file the user picked ("" = find Harmony-NG's), whether the welcome
                    # setup has been seen, the steps left for later (comma list), and whether ng-pc may
                    # put its helper back on the remote by itself (yes once the user installed it).
                    "ssh_key": "", "setup_seen": "", "setup_later": "", "helper_auto": "",
                    "shot_scale": "1", "shots_dir": ""}   # where screenshots go ("" = shots\ next to the app)

# Shell functions defined once per SSH session (BusyBox ash on the 950).
# Every reply ends with a sentinel line, so the bridge always knows where a
# reply stops. Only the watcher's pcc_chk sends binary data: one lzop or gzip
# stream, both self-delimiting. A gzip frame is marked "gz" on its F line.
REMOTE_DEFS = r"""
B=/data/busybox; FB=/sys/class/graphics/fb0; UI=/tmp/ui_inject; BUILTIN=no
# Harmony-NG's USB install puts the automation client in /data (/usr/bin is only a fallback check):
# use the first whose version matches, and push nothing.
for f in /data/ui_inject /usr/bin/ui_inject; do
  [ -x $f ] && [ "$($f version 2>/dev/null)" = remote-ui-automation-v1 ] && { UI=$f; BUILTIN=yes; break; }
done
S=$(cat $FB/stride 2>/dev/null); [ -n "$S" ] || S=480
# lzop is the cheaper of the two on the 950; upstream Harmony-NG's BusyBox only has gzip.
ZIP=none; a=$($B --list 2>/dev/null)
echo "$a" | $B grep -qx gzip && ZIP=gzip
echo "$a" | $B grep -qx lzop && ZIP=lzop
SVC=0
pcc_page() { $B dd if=/dev/fb0 bs=$S skip=${1#*,} count=320 2>/dev/null; }
pcc_hello() {
  v=$($UI version 2>/dev/null); m=$($B md5sum $UI 2>/dev/null); u=$($B pidof remote_ui)
  pcc_svc >/dev/null
  echo "HELLO stride=$S pan=$(cat $FB/pan) version=$v helper=${m%% *} ui_pid=$u zip=$ZIP service=$SVC builtin=$BUILTIN $(pcc_info)"
  echo "@@END"
}
pcc_info() {
  C=/data/remote_settings.conf; r=$($B md5sum /data/remote_ui 2>/dev/null); c=$($B md5sum $C 2>/dev/null)
  echo -n "ui_md5=${r%% *} conf_md5=${c%% *}"
  for k in theme theme_auto theme_day theme_night night_start night_end; do echo -n " $k=$($B sed -n "s/^$k=//p" $C)"; done
}
pcc_conf() { echo "CONF $(pcc_info)"; echo "@@END"; }
pcc_rf() { cat /data/remote_rf_config.json 2>/dev/null; echo; echo "@@END"; }
pcc_irq() { echo "IRQ $($B sed -n '/musb/{p;q}' /proc/interrupts)"; echo "@@END"; }
pcc_svc() { n=$($B grep -cF '@harmony-ng.remote-input.v1' /proc/net/unix 2>/dev/null); SVC=${n:-0}; echo $SVC; }
# The remote's state from its automation service. Without the service or the helper (firmware
# without it, or a helper not installed yet) the screen is still mirrored: view only. SVC is
# looked up once per session (pcc_hello), so a frame check costs no extra process.
pcc_ust() {
  if [ "$SVC" != 0 ] && [ -x $UI ]; then $UI state 2>&1
  else echo '{"ok":true,"status":"state","screen_on":true,"settled":true,"view_only":true}'; fi
}
pcc_chk() {
  st=$(pcc_ust); echo "S $st"; echo "C $($B head -n 1 /proc/stat)"
  case "$st" in *'"screen_on":true'*) ;; *) echo "@@END"; return ;; esac
  p=$(cat $FB/pan); h=$(pcc_page $p | $B md5sum); h=${h%% *}
  if [ "$h" = "$1" ]; then
    if [ "$p" = "$(cat $FB/pan)" ]; then echo "H $h $p"; else echo "R"; fi
  elif [ $ZIP = gzip ]; then echo "F $h $p gz"; pcc_page $p | $B gzip -1 -c; echo; echo "P $(cat $FB/pan)"
  else echo "F $h $p"; pcc_page $p | $B lzop -1 -c; echo; echo "P $(cat $FB/pan)"; fi
  echo "@@END"
}
pcc_state() { echo "S $(pcc_ust)"; echo "@@END"; }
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

    def unread(self, data):
        with self.cv:
            self.buf[:0] = data


def read_gzip(read, unread, limit):
    """One gzip stream from read(n). Bytes read past its end go back through unread()."""
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    data = bytearray()
    try:
        while not stream.eof:
            chunk = read(65536)
            if not chunk:
                raise ValueError("gzip stream cut short")
            data += stream.decompress(chunk, limit + 1 - len(data))
            if len(data) > limit:
                raise ValueError("gzip frame larger than a screen page")
    except zlib.error as exc:
        raise ValueError(f"bad gzip stream: {exc}") from None
    unread(stream.unused_data)
    return bytes(data)


class Channel:
    """One persistent shell on the 950 (or the simulator)."""

    def __init__(self, name, argv, log):
        self.name, self.argv, self.log = name, argv, log
        self.proc = None
        self.out = None
        self.lock = threading.Lock()
        self.hostkey_refused = False   # ssh refused the remote's host key (a different or re-flashed remote)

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
                if "Host key verification failed" in text or "IDENTIFICATION HAS CHANGED" in text:
                    self.hostkey_refused = True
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


def canonical(action):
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
        return f"key {code} {ms}", True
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
    def __init__(self, journal=None):
        self.subs = set()
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()
        self.ever = False
        self.journal = journal
        self.session = secrets.token_hex(8) if journal else None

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
        if self.journal and kind in ("log", "receipt", "lcd", "lcd_timing", "bridge_timing"):
            entry = {k: v for k, v in data.items() if k != "reply"}
            self.journal.info(json.dumps({"at": time.time(), "session": self.session, "event": kind, **entry}, ensure_ascii=False))
        msg = f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with self.lock:
            for q in list(self.subs):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    self.subs.discard(q)


# ------------------------------------------------------------------ apps on this PC that load the 950

# Task Manager (and TrafficMonitor's stock build) make Windows read the USB network adapter's
# statistics hundreds of times a second, and every read is a request to the 950 (measured 974
# interrupts/s on the remote, against 27 without). The remote then lags, and so do these timings.
IRQ_HIGH = 300       # USB interrupts a second on the 950 that mean something polls the adapter
LOAD_APPS = {"taskmgr.exe": "Task Manager", "trafficmonitor.exe": "TrafficMonitor"}


def load_apps():
    """The apps in LOAD_APPS that are running now, by their display names."""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    names = {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line}
    return [label for exe, label in LOAD_APPS.items() if exe in names]


def watch_load(bus, stop, every=15):
    last = None
    while not stop.is_set():
        apps = load_apps()
        if apps != last:
            bus.publish("pc_load", {"apps": apps})
            last = apps
        watch_load.last = apps
        stop.wait(every)


watch_load.last = []


# ------------------------------------------------------------------ backups

class BackupRunner:
    """Runs Hub and 950 backups: on schedule, after the remote changed, and when asked. One at a time."""

    def __init__(self, ctl, root, token_path, remote_argv):
        self.ctl, self.store, self.token_path = ctl, backups.Store(root), token_path
        self.remote_argv = remote_argv          # callable: SSH argv without the remote command
        self.lock = threading.Lock()
        self.service_lock = threading.Lock()
        self.busy = {"hub": None, "950": None}  # what's running, for the window
        self.error = {"hub": None, "950": None}
        self.tried = {"hub": 0.0, "950": 0.0}   # last automatic try, so a failing one waits an hour
        self.checked = {"hub": None, "950": None}   # last automatic check that found nothing to save
        self.remote_changed = False
        self.sim = False
        self.poke = threading.Event()
        self.stop = threading.Event()
        ctl.on_remote_change = self.remote_change
        hub = self.store.list("hub")
        ctl.set_hub_digest(hub[0].get("digest") if hub else None)

    # what the window sees; the token itself never leaves this process
    def view(self):
        st = self.ctl.settings
        last950 = self.store.list("950")
        return {"root": str(self.store.root),
                "hub": {"address": st.get("hub_address", ""), "token_set": self.token_path.exists(),
                        "schedule": st.get("backup_hub"), "keep": backups.KEEP_AUTO["hub"], "busy": self.busy["hub"],
                        "error": self.error["hub"], "list": self.store.list("hub")[:40]},
                "950": {"schedule": st.get("backup_950"), "size": st.get("backup_950_size"), "keep": backups.KEEP_AUTO["950"],
                        "sizes": backups.REMOTE_LABEL, "busy": self.busy["950"], "error": self.error["950"],
                        "connected": self.ctl.connected, "changed": self.remote_changed, "list": last950[:40]}}

    def publish(self):
        self.ctl.bus.publish("backups", self.view())

    def remote_change(self, info, changed_now):
        last = self.store.list("950")
        ref = next((m for m in last if m.get("ui_md5")), None)
        self.remote_changed = bool(ref) and (ref.get("ui_md5") != info.get("ui_md5") or ref.get("conf_md5") != info.get("conf_md5"))
        if self.remote_changed:
            self.poke.set()

    def read_activity(self, address):
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?", address) or not self.token_path.exists():
            return None
        token = backups.load_token(self.token_path)
        return backups.hub_activity(address, token) if token else None

    def hub_services(self, body):
        """Read the Hub's service flags or change one explicit flag and read it back."""
        if self.sim:
            raise ValueError("Hub services are unavailable in the simulator.")
        address = self.ctl.settings.get("hub_address", "")
        if not address or not self.token_path.exists():
            raise ValueError("Set up the Hub address and admin token in Backups first.")
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?", address):
            raise ValueError("Check the saved Hub address in Backups.")
        token = backups.load_token(self.token_path)
        if not token:
            raise ValueError("Save the Hub admin token again in Backups.")

        flags = {"rf": "rf_enabled", "bt": "bt_enabled"}
        if body:
            if (set(body) != {"service", "enabled", "address"}
                    or body["service"] not in ("rf", "bt", "ir")
                    or type(body["enabled"]) is not bool):
                raise ValueError("Choose IR, RF or Bluetooth and an on/off state.")
            if body["address"] != address:
                raise PermissionError("The selected Hub changed. Read its status again.")

        def read():
            data = backups.hub_services_request(address, token)
            state = {k: data.get(v) if type(data.get(v)) is bool else None for k, v in flags.items()}
            state["ir"] = None
            # Older Hubs lack IR. Only the dedicated IR endpoint checks the handset as well.
            if "ir_hub_enabled" in data:
                if state["rf"] is False or data.get("rf_running") is False:
                    state["ir_note"] = "The Hub needs RF to confirm the 950’s IR setting."
                else:
                    try:
                        ir = backups.hub_services_request(address, token, "ir")
                    except backups.HubError:
                        state["ir_note"] = "Unable to check IR on the remote and Hub. Refresh the Hub status."
                    else:
                        state["ir"], state["ir_note"] = backups.ir_status(ir)
            return state

        with self.service_lock:
            current = read()
            if body:
                service, enabled = body["service"], body["enabled"]
                if current[service] is None:
                    raise ValueError("The Hub could not verify this switch. Read its status again.")
                # Repeated enable requests restart RF. Only send a real change.
                if current[service] != enabled:
                    response = backups.hub_services_request(address, token, service, enabled)
                    if service == "ir" and backups.ir_status(response)[0] is not enabled:
                        raise PermissionError("IR may have changed on only some outputs. Check the remote and Hub again.")
                    current = read()
                    if current[service] is not enabled:
                        raise PermissionError("The Hub did not confirm the change. Check its status again.")
            return {"address": address, **current}

    def set_token(self, token):
        token = (token or "").strip()
        if not re.fullmatch(r"(pat|hht)_[A-Za-z0-9]{8,128}", token):
            raise ValueError("that doesn't look like a Hub access token (pat_ followed by letters and digits)")
        backups.save_token(self.token_path, token)
        self.error["hub"] = None
        self.ctl.log("info", "Hub access token saved (encrypted for this Windows user)")
        self.publish()

    def forget_token(self):
        self.token_path.unlink(missing_ok=True)
        self.ctl.log("info", "Hub access token forgotten")
        self.publish()

    def run(self, source, kind, name=""):
        """One backup now (in this thread). Returns the result dict or raises."""
        with self.lock:
            self.busy[source] = "backing up…"
            self.publish()
            try:
                if source == "hub":
                    address = self.ctl.settings.get("hub_address")
                    token = backups.load_token(self.token_path) if self.token_path.exists() else None
                    if not address or not token:
                        raise backups.HubError("set the Hub's address and an access token first")
                    res = backups.backup_hub(self.store, address, token, kind, name)
                    self.ctl.set_hub_digest(res.get("digest"))
                else:
                    if not self.ctl.connected:
                        raise RuntimeError("the 950 isn't connected")
                    info = dict(self.ctl.remote_info)
                    res = backups.backup_remote(self.store, self.remote_argv(), self.ctl.settings.get("backup_950_size", "most"),
                                                kind, name, info, self.stop)
                    self.remote_changed = False
                self.error[source] = None
                if res.get("skipped"):
                    self.ctl.log("info", f"Hub backup skipped: {res['why']}")
                else:
                    m = res["saved"]
                    what = f"{m['bytes'] // 1024} KB" + (f", changed: {', '.join(m['changed'])}" if m.get("changed") else "")
                    self.ctl.log("info", f"{'Hub' if source == 'hub' else '950'} backup saved ({kind}): {m['file']} · {what}"
                                         + (f"; removed {len(res['removed'])} old" if res.get("removed") else ""))
                return res
            except Exception as exc:
                self.error[source] = str(exc)
                self.ctl.log("warn", f"{'Hub' if source == 'hub' else '950'} backup failed: {exc}")
                raise
            finally:
                self.busy[source] = None
                self.publish()

    def loop(self):
        self.stop.wait(20)   # let the bridge connect first
        while not self.stop.is_set():
            now = time.time()
            for source in ("hub", "950"):
                sched = self.ctl.settings.get("backup_hub" if source == "hub" else "backup_950")
                autos = [m for m in self.store.list(source) if m.get("kind") == "auto"]
                last = max([t for t in (autos[0]["when"] if autos else None, self.checked[source]) if t is not None], default=None)
                want = backups.due(sched, last, now) or (source == "950" and sched == "weekly+changes" and self.remote_changed)
                if source == "950" and (not self.ctl.connected or self.ctl.map_running or self.ctl.in_gesture.is_set()):
                    want = False
                if source == "hub" and not (self.ctl.settings.get("hub_address") and self.token_path.exists()):
                    want = False
                if want and now - self.tried[source] > 3600:
                    self.tried[source] = now
                    try:
                        if self.run(source, "auto").get("skipped"):
                            self.checked[source] = now
                    except Exception:
                        pass
            self.poke.wait(300)
            self.poke.clear()


# ------------------------------------------------------------------ the controller

def local_commands(root):
    """Project a local 950 backup onto display strings only. Never extract or dispatch actions."""
    archives = (Path(root) / "950").glob("*.tar.gz")
    for path in sorted(archives, reverse=True):
        try:
            with tarfile.open(path, "r:gz") as archive:
                for item in archive:
                    if (item.name.split("/")[-1] != "remote_rf_config.json"
                            or not item.isfile() or not 0 < item.size <= 16 * 1024 * 1024):
                        continue
                    with archive.extractfile(item) as stream:
                        config = json.load(stream)
                    pages = list(activity_command_rows(config).values())
                    if pages:
                        return pages
        except (OSError, tarfile.TarError, ValueError, TypeError, KeyError, AttributeError, EOFError):
            continue
    return []


def activity_command_rows(config):
    rows = {}
    for button in config.get("buttons", []):
        if button.get("ctype") == 1:
            rows.setdefault(str(button["ctx"]), []).append(button)
    pages = {}
    for activity in config.get("activities", []):
        activity_id = str(activity["id"])
        if re.fullmatch(r"[A-Za-z0-9_-]+", activity_id):
            buttons = sorted(rows.get(activity_id, []), key=lambda b: int(b["bidx"]))
            pages[activity_id] = (str(activity["name"]), [str(b.get("label") or "Unnamed") for b in buttons])
    return pages


# Same first-match order as the 950's resolve_button_icon for activity labels.
# Numeric labels are keypad digits, never stock asset IDs.
COMMAND_ICONS = (
    (("power", "pwr", "standby"), "116"),
    (("next", "skipfwd", "skip+"), "144"),
    (("prev", "skiprev", "skip-"), "143"),
    (("home",), "195"),
    (("menu",), "90"),
    (("back", "return"), "39"),
    (("search",), "135"),
    (("tv",), "tv"),
    (("red",), "127"),
)


def command_icons(labels):
    icons = {}
    for label in dict.fromkeys(labels):
        lower = label.lower()
        for terms, asset in COMMAND_ICONS:
            if any(term in lower for term in terms):
                try:
                    png = (HERE / "preview-icons" / (asset + ".png")).read_bytes()
                    icons[label] = base64.b64encode(png).decode("ascii")
                except OSError:
                    pass
                break
    return icons


def command_art(root, theme):
    """Read only the Neon display assets from a local 950 archive."""
    if theme != "theme-neon":
        return {}
    files = {"body": "fonts/main_xlarge.faa", "heading": "fonts/title_large.faa",
             "wall": "backgrounds/neon-1.png"}
    for path in sorted((Path(root) / "950").glob("*.tar.gz"), reverse=True):
        try:
            with tarfile.open(path, "r:gz") as archive:
                art = {}
                for key, filename in files.items():
                    item = archive.getmember(f"./themes/{theme}/{filename}")
                    if not item.isfile() or not 0 < item.size <= 262144:
                        return {}
                    with archive.extractfile(item) as stream:
                        art[key] = base64.b64encode(stream.read()).decode("ascii")
                return art
        except (KeyError, OSError, tarfile.TarError, EOFError):
            continue
    return {}


class Controller:
    def __init__(self, argv_factory, bus, screens=None):
        self.argv_factory = argv_factory
        self.profile = None
        self.profile_watch = 0
        self.map_note = ""
        self.remap_gate = threading.Lock()
        self.map = screens       # screen_map.ScreenMap, or None
        self.pc_ip = PC_IP       # None with the simulator: there is no USB link to wait for
        self.bus = bus
        self.settings = dict(DEFAULT_SETTINGS)
        try:
            saved = json.loads(SETTINGS_FILE.read_text("utf-8"))
            if isinstance(saved, dict):
                self.settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
        except (OSError, ValueError):
            pass
        self.hostkey_changed = False   # the remote's host key differs from the recorded one (Setup offers to trust it)
        self.view_only = False         # connected, but no automation service or helper: the screen only
        self.helper_busy = False       # Setup is installing the helper
        self.helper_failed_at = None   # when an automatic reinstall last failed (no retry loop)
        self.keep_awake = False
        self.input_gate = threading.Lock()
        self.command_preview = None
        self.preview_art = {}
        self.input_epoch = 0
        self.input_on = self.settings["input_on"] is True
        self.settings["input_on"] = self.input_on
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
        self.lcd_frame = None   # atomic (metadata, verified RGB565 bytes)
        self.lcd = None        # last settled verification, including unchanged pictures
        self.lcd_revision = 0
        self.screen_gate = threading.Lock()
        self.screen_generation = 0
        self.connection_generation = 0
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
        self.remote_info = {}   # ui_md5, conf_md5 and the theme settings, from the remote
        self.theme = ""         # the theme the remote shows now: the screen map keeps one set of pages per theme
        self.conf_at = 0.0
        self.irq_prev = None    # (USB interrupt count, time) on the 950, for the interrupt rate
        self.irq_s = None
        self.irq_high = 0       # high readings in a row
        self.own_usb_at = 0.0   # when this app last moved data on the link (pictures, gestures, backups)
        self.hub_digest = None  # the Hub's settings as of the last Hub backup (a hash)
        self.settled_evt = threading.Event()
        self.map_running = False
        self.map_skipped = 0
        self.map_last_ok = False
        self.device_names = []        # the remote's devices, in its own order (from the Hub's sync)
        self.activity_commands = {}
        self.read_hub_activity = None
        self.hub_activity = None
        self.needs_activity = set()   # pages Map the UI skipped because no activity was on (by view)
        self.unsupported = {}   # remote_ui md5 -> Go-to destinations that build refused as destination_unsupported
        self.activity_ready = False   # ...and you're on one of them now, so they can be mapped
        self.map_stop = threading.Event()
        self.remap_later = None  # the reasons the user put off with Later
        self.on_remote_change = None   # called when remote_ui or its settings file changed (for 950 backups)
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
        mapping = {k: v for k, v in self.map_status().items() if k != "pages_list"} if self.map else None
        with self.input_gate:
            input_on, input_epoch, keep_awake = self.input_on, self.input_epoch, self.keep_awake
            if mapping is not None:
                mapping.update(running=self.map_running, input_epoch=input_epoch)
        return {"status": self.status, "hello": self.hello, "settings": self.settings,
                "default_shots_dir": str(SHOTS),
                "keep_awake": keep_awake, "input_on": input_on, "input_epoch": input_epoch, "state": self.state,
                "frame": self.lcd_frame[0] if self.lcd_frame else None, "lcd": self.lcd,
                "activity": self.activity_context(),
                "map": mapping,
                "pc_load": watch_load.last, "irq_s": self.irq_s, "irq_high": self.irq_high >= 2, "destinations": list(DESTINATIONS), "keys": KEYS}

    def save_settings(self):
        try:
            SETTINGS_FILE.write_text(json.dumps(self.settings, indent=1), "utf-8")
        except OSError as exc:
            self.log("warn", f"settings not saved: {exc}")

    # ---------------- connection
    def run(self):
        threading.Thread(target=self.screen_loop, daemon=True).start()
        threading.Thread(target=self.input_loop, daemon=True).start()
        if self.read_hub_activity:
            threading.Thread(target=self.activity_loop, daemon=True).start()
        link_since = None
        while not self.stop.is_set():
            if self.connected:
                self.stop.wait(1.0)
                if self.profile and self.profile.stamp and self.connected and not self.map_running and time.monotonic() >= self.profile_watch:
                    self.profile_watch = time.monotonic() + 120
                    threading.Thread(target=self.probe_profile, daemon=True).start()
                if (self.status == "online" and not self.in_gesture.is_set() and not self.moving and self.scr and
                        (self.irq_prev is None or time.monotonic() - self.irq_prev[1] >= 10)):
                    try:
                        self.check_irq()
                    except (ChannelError, OSError, ValueError) as exc:
                        self.log("warn", f"couldn't read the remote's USB interrupts: {exc}")
                if (self.status == "online" and time.monotonic() - self.conf_at > 60 and not self.in_gesture.is_set()
                        and not self.moving and self.scr):
                    try:
                        self.check_conf()
                    except (ChannelError, OSError) as exc:
                        self.log("warn", f"couldn't check the remote's settings: {exc}")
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
            time.sleep(0.2)   # let ssh's last stderr line arrive
            if any(c.hostkey_refused for c in chans):
                self.hostkey_changed = True
                self.set_status("hostkey", "This remote's SSH key isn't the one recorded for it. If you re-installed "
                                           "Harmony-NG on it or plugged in a different remote, open Setup to trust its new key.")
                self.stop.wait(5)
                return
            self.set_status("offline", "; ".join(errors) + ". Is the remote plugged in, with 192.168.2.2 on this PC's USB Ethernet adapter?")
            return
        self.hostkey_changed = False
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
        self.update_remote_info(hello)
        self.conf_at = time.monotonic()
        try:
            self.read_devices()
        except (ChannelError, OSError):
            pass
        self.log("info", f"connected in {1000 * (time.monotonic() - t0):.0f} ms: remote_ui PID {hello.get('ui_pid') or '?'}, "
                         f"helper {hello.get('version') or 'missing'}, stride {hello.get('stride')}")
        self.view_only = hello.get("service") == "0" or hello.get("version") != HELPER_VERSION
        if hello.get("service") == "0":
            self.set_status("viewonly", "This remote's firmware has no automation service, so ng-pc shows its screen "
                                        "but can't press anything. See the Setup tab.")
        elif (hello.get("version") != HELPER_VERSION and hello.get("builtin") != "yes" and setup_check.HELPER_FILE.is_file()
              and self.settings.get("helper_auto") == "yes" and not self.helper_busy
              and (self.helper_failed_at is None or time.monotonic() - self.helper_failed_at > 600)):
            self.log("info", "the input helper isn't on the remote (a restart of the remote removes it): putting it back")
            threading.Thread(target=self.install_helper, daemon=True).start()
            self.set_status("helper", "Putting ng-pc's input helper back on the remote…")
        elif hello.get("version") != HELPER_VERSION:
            self.set_status("helper", "View only: remote control needs one more step. See the Setup tab.")
        elif hello.get("zip") == "none":
            self.set_status("nolzop", "/data/busybox has neither lzop nor gzip, so the screen can't be mirrored.")
        elif hello.get("stride", "480").isdigit() and int(hello["stride"]) < W * 2:
            self.set_status("fbformat", f"unexpected framebuffer stride {hello['stride']}")
        else:
            self.set_status("online")
        self.frame_hash = ""
        self.poke.set()

    def drop(self, why):
        if self.connected or self.inp:
            self.log("error", f"link lost: {why}")
        self.profile_watch = 0
        with self.screen_gate:
            self.connected = False
            self.screen_generation += 1
            self.lcd = None
            self.frame_hash = ""
            self.hub_activity = None
        with self.input_gate:
            self.connection_generation += 1
        for ch in (self.inp, self.scr):
            if ch:
                ch.close()
        self.inp = self.scr = None
        self.set_status("offline", why)

    def reconnect(self):
        self.drop("reconnect requested")

    # ---------------- setup
    def install_helper(self):
        """Put ng-pc's bundled input helper on the remote, in /tmp: written under a private
        temporary name, checked against its md5 there, then moved into place (as 950ui.py
        install does). Then reconnect, so the new helper is used. Returns (ok, message)."""
        if self.helper_busy:
            return False, "already installing"
        if (self.hello or {}).get("builtin") == "yes":
            return False, "This remote's firmware has remote control built in; nothing to install."
        self.helper_busy = True
        try:
            data = setup_check.helper_bytes()
            argv = self.argv_factory()
            argv = (argv[:-1] if argv and argv[-1] == "sh" else argv) + [setup_check.helper_install_script(setup_check.HELPER_MD5)]
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            p = subprocess.run(argv, input=data, capture_output=True, timeout=60, creationflags=flags)
            got = p.stdout.decode("utf-8", "replace").split()[:1]
            if p.returncode != 0 or got != [setup_check.HELPER_MD5]:
                why = p.stderr.decode("utf-8", "replace").strip()[-200:] or f"exit {p.returncode}"
                self.log("error", f"helper install failed: {why}")
                self.helper_failed_at = time.monotonic()
                return False, f"The remote didn't accept the helper ({why})."
            self.log("info", f"installed the input helper on the remote ({setup_check.HELPER_MD5})")
            self.helper_failed_at = None
            if self.settings.get("helper_auto") != "yes":
                self.settings["helper_auto"] = "yes"
                self.save_settings()
            return True, "Installed and checked."
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.log("error", f"helper install failed: {exc}")
            self.helper_failed_at = time.monotonic()
            return False, str(exc)
        finally:
            self.helper_busy = False
            self.drop("reconnecting with the new helper")

    def key(self):
        return setup_check.find_key(chosen=self.settings.get("ssh_key", ""))

    def setup_view(self, backups_runner=None):
        st = self.settings
        root = getattr(getattr(backups_runner, "store", None), "root", "") if backups_runner else ""
        view = setup_check.build({
            "key": self.key(), "link": self.link_present(), "connected": self.connected, "status": self.status,
            "hello": dict(self.hello or {}, theme=self.theme or ""), "hostkey_changed": self.hostkey_changed,
            "helper_version": HELPER_VERSION, "hub_address": st.get("hub_address", ""),
            "token_set": bool(backups_runner and backups_runner.token_path.exists()),
            "backup_root": str(root), "backup_root_default": not st.get("backup_root"),
            "github_user": st.get("github_user", ""),
            "later": [x for x in st.get("setup_later", "").split(",") if x]})
        view.update(seen=st.get("setup_seen") == "yes", installing=self.helper_busy)
        return view

    def trust_new_host_key(self):
        removed = setup_check.forget_remote_host_key()
        self.log("info", "forgot the recorded SSH key of 192.168.2.1" + (f" ({', '.join(removed)})" if removed else "")
                 + "; the next connection records the remote's current key")
        self.hostkey_changed = False
        self.drop("trusting the remote's new key")
        return removed

    # ---------------- screen watcher
    def screen_loop(self):
        while not self.stop.is_set():
            timeout = self.next_check_in()
            self.poke.wait(timeout)
            self.poke.clear()
            if not self.connected or self.status not in ("online", "viewonly", "helper"):   # view only still mirrors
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
        self.bus.publish("state", dict(st, lcd_activity=self.activity_context()))
        return st

    def poll_state(self):
        with self.screen_gate:
            if self.in_gesture.is_set() or not self.scr:
                return
            generation, ch = self.screen_generation, self.scr
        t0 = time.monotonic()
        with ch.lock:
            ch.send("pcc_state")
            lines, _ = ch.lines_until("@@END", t0 + 10)
        with self.screen_gate:
            if self.in_gesture.is_set() or generation != self.screen_generation or ch is not self.scr:
                return
            for line in lines:
                if line.startswith("S "):
                    self.parse_state(line)
        self.bus.publish("link", {"rtt": round(1000 * (time.monotonic() - t0), 1)})
        if not self.moving:
            self.poke.set()  # settled: fetch the final frame now

    def check_screen(self):
        # A poll may still be reading the previous picture while a gesture runs.
        with self.screen_gate:
            if self.in_gesture.is_set() or not self.scr:
                return
            generation, ch = self.screen_generation, self.scr
        state_line = None
        t0 = time.monotonic()
        stride = int(self.hello.get("stride") or 480)
        frame = None
        nbytes = 0
        unchanged = False
        retry = False
        with ch.lock:
            ch.send(f"pcc_chk {self.frame_hash or 'none'}")
            deadline = t0 + 15
            rtt = None
            while True:
                line = ch.out.readline(deadline)
                if line.startswith("S "):
                    rtt = 1000 * (time.monotonic() - t0)
                    state_line = line   # finish reading before applying this state
                elif line.startswith("C "):
                    self.cpu(line[2:])
                elif line.startswith("H "):
                    unchanged = line.split()[1] == self.frame_hash
                elif line == "R":
                    retry = True
                elif line.startswith("F "):
                    _, want, pan, *fmt = line.split()

                    def counted(n, _d=deadline):
                        nonlocal nbytes
                        chunk = ch.out.read(n, _d)
                        nbytes += len(chunk)
                        return chunk

                    t1 = time.monotonic()
                    if fmt == ["gz"]:

                        def give_back(data):
                            nonlocal nbytes
                            nbytes -= len(data)
                            ch.out.unread(data)

                        page = read_gzip(counted, give_back, stride * H)
                    else:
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
        with self.screen_gate:
            if generation != self.screen_generation or self.in_gesture.is_set() or ch is not self.scr:
                return  # perform() requests another check after the reply
            if retry:
                self.poke.set()
                return
            self.apply_screen_check(state_line, frame, unchanged, nbytes, stride, t0)

    def apply_screen_check(self, state_line, frame, unchanged, nbytes, stride, t0):
        if state_line is None:
            raise StateBusy("missing screen state")
        self.parse_state(state_line)
        if self.state and not self.state.get("screen_on"):
            self.verify_lcd(on=False)
            self.bus.publish("screen", {"on": False})
            self.report_lag("(screen off) checked")
            self.learn_from = None
            self.end_prediction("screen off")
            self.settled_evt.set()
            return
        if frame is None:
            if unchanged and self.lcd_frame and not self.moving:
                self.report_lag("unchanged, confirmed")
                self.page_settled()
            return
        want, pan, page, t1, t2 = frame
        if len(page) != stride * H:
            raise ValueError(f"page of {len(page)} bytes, expected {stride * H}")
        got = hashlib.md5(page).hexdigest()
        verified = got == want and pan != "torn"
        if not verified:
            # Never let an unverified read become the baseline for an H response.
            threading.Timer(0.2, self.poke.set).start()
            return
        self.frame = crop(page, stride)
        self.frame_hash = got
        self.frame_seq += 1
        self.last_frame_at = time.monotonic()
        self.own_usb_at = self.last_frame_at
        self.frame_meta = {"seq": self.frame_seq, "verified": verified, "bytes": nbytes,
                           "content": screen_map.content_hash(self.frame).hex(),
                           "through": self.gesture_no,
                           "fetch_ms": round(1000 * (t2 - t0)), "decode_ms": round(1000 * (t2 - t1)),
                           "md5": got[:8], "at": time.time()}
        self.lcd_frame = (self.frame_meta, self.frame)
        self.bus.publish("frame", self.frame_meta)
        if not self.moving:
            self.report_lag(f"verified (fetch {self.frame_meta['fetch_ms']} ms, {nbytes // 1024} KB)")
            self.page_settled()

    def verify_lcd(self, on=True):
        meta = self.lcd_frame[0] if on and self.lcd_frame else {}
        lcd = {"seq": meta.get("seq", 0), "content": meta.get("content"),
               "through": self.gesture_no, "page": self.pkey(self.state) if on else None, "on": on}
        if not self.lcd or any(self.lcd.get(field) != value for field, value in lcd.items()):
            self.lcd_revision += 1
            self.lcd = dict(lcd, revision=self.lcd_revision)
            self.bus.publish("lcd", self.lcd)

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
    def set_input(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("input_on must be a boolean")
        with self.input_gate:
            self._set_input_locked(enabled)

    def _set_input_locked(self, enabled):
        if enabled == self.input_on:
            return
        if self.map_running:
            raise PermissionError("Wait for Remap to finish before changing Remote input.")
        self.input_on = enabled
        if not enabled:
            self.keep_awake = False
        self._discard_input_locked()
        if self.settings["input_on"] != enabled:
            self.settings["input_on"] = enabled
            self.save_settings()

    def _discard_input_locked(self):
        self.input_epoch += 1
        self.command_preview = None
        self.preview_art.clear()
        self.settled_evt.set()
        # Invalidate dequeued actions at the final write gate and free pending slots.
        while True:
            try:
                pending = self.actions.get_nowait()
            except queue.Empty:
                break
            if pending is None:
                self.actions.put_nowait(None)
                break

    def accepts_input(self, action):
        return (self.input_on and not self.map_running
                and action.get("_epoch", self.input_epoch) == self.input_epoch
                and action.get("_connection", self.connection_generation) == self.connection_generation)

    def browse(self, src, action, live_content=None):
        """The saved LCD has no input channel, including when a request arrives late."""
        if self.map_running:
            raise PermissionError("Wait for Remap to finish before browsing saved pages.")
        if self.input_on or not self.map:
            raise PermissionError("Saved pages require Safe mode.")
        epoch = self.input_epoch
        live = self.lcd if self.connected else None
        if live_content is not None:
            if (not live or not live["page"] or live["content"] != live_content or live["page"] != src
                    or self.pkey(self.state) != src):
                raise ValueError("The handset screen changed. Swipe again from the current screen.")
        if not src and not action and live and live["page"]:
            sample = self.lcd_frame
            if sample and sample[0]["seq"] == live["seq"]:
                return live["page"], screen_map.page_label(self.state), sample[1]
        # A clean install can render a local backup before learning any pages.
        if self.profile and not self.profile.stamp and not src and not action:
            with self.remap_gate:
                if epoch != self.input_epoch:
                    raise PermissionError("Remote input availability changed. Try browsing again.")
                if not self.profile.stamp and (not self.profile.root.exists() or self.map.counts()["pages"]):
                    root = self.settings.get("backup_root") or backups.DEFAULT_ROOT
                    if self.profile.upgrade_grid(root, self.theme):
                        self.publish_map()
        opens_sim = action.get("kind") == "go" and action.get("dest") in ("activities", "devices", "menu")
        if self.profile and self.profile.stamp and (not src or src.startswith("local|sim/") or opens_sim):
            if not isinstance(action, dict):
                raise ValueError("Expected a local gesture")
            with self.profile.lock:
                with self.input_gate:
                    if self.input_on or self.map_running or epoch != self.input_epoch:
                        raise PermissionError("Saved pages require Safe mode with no Remap running.")
                return self.profile.render(action)
        if not isinstance(action, dict):
            raise ValueError("Expected a saved move")
        if action:
            if action.get("kind") not in ("path", "go", "key", "tap"):
                return None
            canonical(action)  # validate only, including stored keys with no RF dispatch
        theme = self.theme or "theme"
        if not src and not action:
            key = self.pkey(self.state)
            if key:
                hit = self.map.browse(theme, key, {})
                if hit:
                    return hit
        prefix = theme + "|"
        if src and src.startswith(prefix):
            if live_content is not None and screen_map.swipe_sig(action.get("points") or []) == "swipe:left":
                if re.fullmatch(re.escape(prefix) + r"activities/grid\d+/list0", src):
                    return self.browse_running_activity(prefix, src, action)
            running = re.fullmatch(r"running/([A-Za-z0-9_-]+)/grid(\d+)", src[len(prefix):])
            if running:
                if (screen_map.swipe_sig(action.get("points") or []) == "swipe:right" or
                        action.get("kind") == "key" and action["code"] in (364, 174, 158) or
                        action.get("kind") == "tap" and action["y"] >= 306):
                    return self.map.browse(theme, prefix + f"activities/grid{running[2]}/list0", {})
                return None
            local = self.browse_commands(prefix, src[len(prefix):], action)
            if local:
                return local
        return self.map.browse(theme, src, action)

    def browse_commands(self, prefix, page, action):
        """Local 950 grid and command pages. The only output is a label and display data."""
        grid = re.fullmatch(r"activities/grid(\d+)/list0", page)
        cmd = re.fullmatch(r"preview/act(\d+)/list(\d+)", page)
        kind = action.get("kind")
        if grid and kind == "tap":
            slot = screen_map.ScreenMap._tile(int(action["x"]), int(action["y"]))
            if slot is None:
                return None
            index, offset = int(grid[1]) * screen_map.GRID_SIZE + slot, 0
        elif cmd:
            index, offset = map(int, cmd.groups())
            home = prefix + f"activities/grid{index // screen_map.GRID_SIZE}/list0"
            if (kind == "tap" and action["y"] >= 306) or (kind == "key" and action["code"] in (364, 174, 158)):
                return self.map.browse(self.theme or "theme", home, {})
            if kind == "path":
                points = action["points"]
                dx, dy = (int(points[-1][i]) - int(points[0][i]) for i in (0, 1))
                if dx > 36 and dx > abs(dy):
                    return self.map.browse(self.theme or "theme", home, {})
                if abs(dy) >= 8 and abs(dy) > abs(dx):
                    offset -= dy
            elif kind == "key" and action["code"] in (103, 108):
                offset += 53 if action["code"] == 108 else -53
            elif action and kind != "tap":
                return None
        else:
            return None
        if self.command_preview is None:
            self.command_preview = local_commands(self.settings.get("backup_root") or backups.DEFAULT_ROOT)
        if not 0 <= index < len(self.command_preview):
            return None
        name, labels = self.command_preview[index]
        return self.command_picture(prefix + f"preview/act{index}", name, labels, offset,
                                    prefix + f"activity_commands/act{index}/list0")

    def browse_running_activity(self, prefix, src, action):
        grid = re.fullmatch(re.escape(prefix) + r"activities/grid(\d+)/list0", src)
        if not grid:
            return None
        activity = self.activity_context()
        # Keep known page-to-page navigation. An old command prediction from this
        # grid may belong to a different activity, even if the selection is unchanged.
        hit = self.map.browse(prefix[:-1], src, action)
        if hit and hit[0] != src and screen_map.view_of(hit[0]) == "activities":
            return hit
        commands = self.activity_commands.get(activity["id"]) if activity else None
        if not commands:
            return hit if hit and screen_map.view_of(hit[0]) != "activity_commands" else None
        activity_id = activity["id"]
        name, labels = commands
        return self.command_picture(prefix + f"running/{activity_id}/grid{grid[1]}", name, labels, 0)

    def command_picture(self, key, name, labels, offset, reference=None):
        theme = key.split("|", 1)[0]
        if theme not in self.preview_art:
            self.preview_art[theme] = command_art(self.settings.get("backup_root") or backups.DEFAULT_ROOT, theme)
        art = self.preview_art[theme].copy()
        if art and reference:
            # Reuse saved header, handle and button icons without requesting a live frame.
            ref = self.map.browse(theme, reference, {})
            if ref and len(ref[2]) == 240 * 320 * 2:
                art["frame"] = base64.b64encode(ref[2]).decode("ascii")
        # 950 command rows have a 6 px gutter and a 268 px viewport.
        limit = max(0, len(labels) * 53 - 6 - 268)
        offset = min(limit, max(0, ((offset + 26) // 53) * 53))
        return (key + (f"/list{offset}" if reference else ""), name,
                {"name": name, "labels": labels, "offset": offset, "limit": limit, "art": art,
                 "icons": command_icons(labels)})

    def submit(self, action):
        if not isinstance(action, dict):
            raise ValueError("Expected a remote action.")
        if action.get("kind") == "map":
            raise PermissionError("Mapping never enters the live action queue.")
        with self.input_gate:
            if self.map_running:
                raise PermissionError("Remote input is paused during Remap.")
            if not self.accepts_input(action):
                raise PermissionError("Remote input is Safe or the mode has changed.")
            try:
                self.actions.put_nowait(dict(action, _epoch=self.input_epoch, _connection=self.connection_generation))
            except queue.Full:
                raise PermissionError("too many actions queued; wait for the remote to catch up")

    def input_loop(self):
        while not self.stop.is_set():
            action = self.actions.get()
            if action is None:
                return
            try:
                if not self.accepts_input(action):
                    continue
                self.perform(action)
            except ChannelError as exc:
                self.receipt(action, "error", f"link lost: {exc}", None, None)
                self.drop(str(exc))
            except Exception as exc:  # report, never replay
                try:
                    self.receipt(action, "error", f"{type(exc).__name__}: {exc}", None, None)
                except Exception:
                    pass

    def ui_call(self, line, timeout, action):
        with self.inp.lock:
            # The switch and the final write share a gate. Never hold it waiting for the reply.
            with self.input_gate:
                if not self.accepts_input(action):
                    self.learn_from = None
                    raise PermissionError("Input changed before the gesture was sent.")
                t0 = time.monotonic()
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
        if "_epoch" not in action:
            action = dict(action, _epoch=self.input_epoch)
        with self.screen_gate:
            self.screen_generation += 1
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
    def pkey(self, st):
        """The screen map's name for the page in this state, with the theme it's drawn in."""
        key = screen_map.page_key(st)
        return f"{self.theme or 'theme'}|{key}" if key else None

    @staticmethod
    def theme_now(info, hour=None):
        """The theme the remote shows, from its settings: the day or night theme when the schedule is on."""
        if info.get("theme_auto") == "1":
            hour = time.localtime().tm_hour if hour is None else hour
            try:
                a, b = int(info.get("night_start") or 22), int(info.get("night_end") or 7)
            except ValueError:
                a, b = 22, 7
            night = (a <= hour or hour < b) if a > b else (a <= hour < b)
            return (info.get("theme_night") if night else info.get("theme_day")) or "auto"
        return info.get("theme") or "theme"

    def update_remote_info(self, info):
        """New facts about the remote (on connect, and every few minutes): software, settings file, theme."""
        info = {k: v for k, v in info.items() if k in ("ui_md5", "conf_md5", "theme", "theme_auto", "theme_day",
                                                       "theme_night", "night_start", "night_end")}
        if not info.get("ui_md5"):
            return
        old, self.remote_info = self.remote_info, info
        theme = self.theme_now(info)
        if theme != self.theme:
            if self.theme:
                self.log("info", f"the remote's theme is now {theme}")
            self.theme = theme
        changed = [k for k in ("ui_md5", "conf_md5") if old.get(k) and old.get(k) != info.get(k)]
        if changed:
            self.log("info", "remote " + " and ".join({"ui_md5": "remote_ui", "conf_md5": "settings file"}[k] for k in changed) + " changed")
        if self.profile and self.profile.stamp:
            m = self.profile.stamp
            # Backup-derived profiles have no firmware fingerprint.
            firmware = m.get("files", {}).get("remote_ui")
            if (m.get("theme") != theme or (firmware and firmware != info.get("ui_md5")) or
                    (m.get("settings") and info.get("conf_md5") and m["settings"] != info["conf_md5"])):
                self.profile.invalidate("Display settings, theme or firmware changed. Remap the 950.")
        if self.on_remote_change:
            self.on_remote_change(info, bool(changed))
        self.publish_map()

    def check_conf(self):
        """Ask the remote which remote_ui and theme it has (two small checksums; nothing is written)."""
        self.conf_at = time.monotonic()
        with self.scr.lock:
            self.scr.send("pcc_conf")
            lines, _ = self.scr.lines_until("@@END", time.monotonic() + 10)
        for line in lines:
            if line.startswith("CONF "):
                self.update_remote_info(dict(w.partition("=")[::2] for w in line[5:].split()))

    def check_irq(self):
        """The 950's USB interrupts a second (musb-hdrc in /proc/interrupts), from two readings ~10 s apart.

        Normal is under 100 a second with this window open; an app on this PC that polls the
        adapter's statistics (Task Manager, stock TrafficMonitor) pushes it towards 1,000."""
        with self.scr.lock:
            self.scr.send("pcc_irq")
            lines, _ = self.scr.lines_until("@@END", time.monotonic() + 10)
        now = time.monotonic()
        for line in lines:
            if line.startswith("IRQ ") and ":" in line:
                count = int(line[4:].split(":", 1)[1].split()[0])
                prev, self.irq_prev = self.irq_prev, (count, now)
                if not prev or now <= prev[1] or count < prev[0]:
                    continue
                if self.own_usb_at >= prev[1] or self.map_running or self.busy_backup():
                    # This app moved pictures or a backup over the link in that time: its own
                    # interrupts would be counted as someone else's. Skip this reading.
                    continue
                self.irq_s = round((count - prev[0]) / (now - prev[1]))
                self.irq_high = self.irq_high + 1 if self.irq_s > IRQ_HIGH else 0
                self.bus.publish("usb", {"irq_s": self.irq_s, "high": self.irq_high >= 2, "apps": watch_load.last})

    def read_devices(self):
        """The remote's device list from /data/remote_rf_config.json (what the Hub synced to it). Read only."""
        with self.scr.lock:
            self.scr.send("pcc_rf")
            lines, _ = self.scr.lines_until("@@END", time.monotonic() + 10)
        try:
            cfg = json.loads("".join(lines))
            self.device_names = [str(d.get("name") or f"device {i + 1}") for i, d in enumerate(cfg.get("devices") or [])]
            self.activity_commands = activity_command_rows(cfg)
        except (ValueError, AttributeError, TypeError, KeyError):
            self.log("warn", "couldn't read the remote's device list; finding the devices by trying each number")
            self.device_names = []
            self.activity_commands = {}
        return self.device_names

    def activity_context(self):
        if not self.connected:
            return None
        # Automation's selected_activity is the home cursor. Only an explicit
        # running ID or a fresh reading from the configured Hub can name it.
        activity = (self.state or {}).get("active_activity_id")
        source = "handset"
        if activity is None:
            source = "hub"
            sample = self.hub_activity
            if not sample or sample[0] != self.settings.get("hub_address") or time.monotonic() - sample[1] > 6:
                return None
            activity = sample[2]
        if str(activity) == "-1":
            return {"id": "-1", "name": "Power off", "source": source}
        if str(activity) in self.activity_commands:
            return {"id": str(activity), "name": self.activity_commands[str(activity)][0], "source": source}
        return None

    def activity_loop(self):
        published = None
        while not self.stop.wait(2):
            address = self.settings.get("hub_address")
            channel = self.scr
            if self.connected and address:
                try:
                    activity = self.read_hub_activity(address)
                except (OSError, ValueError, http.client.HTTPException):
                    activity = None
                if self.connected and channel is self.scr and address == self.settings.get("hub_address"):
                    self.hub_activity = (address, time.monotonic(), activity)
            after = self.activity_context()
            if published != after:
                published = after
                self.bus.publish("activity", after)

    def busy_backup(self):
        return bool(self.on_remote_change and getattr(self.on_remote_change, "__self__", None) and
                    self.on_remote_change.__self__.busy.get("950"))

    def map_status(self):
        """What the window needs about the screen map: counts, pages for this theme, and why it may be out of date."""
        pages = self.map.pages() if self.map else []
        ui, hub = self.remote_info.get("ui_md5"), self.hub_digest
        prefix = f"{self.theme or 'theme'}|"
        mine, stale_ui, stale_hub, olds = [], 0, 0, set()
        jumps = self.map.jump_pages() if self.map else set()
        for p in pages:
            if not p["key"].startswith(prefix):
                continue
            why = None
            if ui and p.get("ui") and p["ui"] != ui:
                why, stale_ui = "remote_ui changed", stale_ui + 1
                olds.add(p["ui"][:8])
            elif hub and p.get("hub") and p["hub"] != hub and screen_map.view_of(p["key"]) in screen_map.HUB_VIEWS:
                why, stale_hub = "Hub settings changed", stale_hub + 1
            label = p["label"]
            m = re.search(r"/dev(\d+)/", p["key"])
            if m and int(m.group(1)) < len(self.device_names):
                label = f"Devices › {self.device_names[int(m.group(1))]}"
            mine.append({"key": p["key"], "label": label, "seen": p["seen"], "stale": why,
                         "route": p["key"] in jumps})
        reasons = []
        if stale_ui:
            reasons.append(f"A different remote_ui is installed ({', '.join(sorted(olds))} → {ui[:8]}): "
                           f"{stale_ui} stored page{'s' if stale_ui != 1 else ''} need checking.")
        if stale_hub:
            reasons.append(f"The Hub's activities or devices changed: {stale_hub} page{'s' if stale_hub != 1 else ''} may show old lists.")
        if self.activity_ready:
            names = ", ".join(sorted(n.replace("_", " ").capitalize() for n in self.needs_activity))
            reasons.append(f"An activity is on, so the pages Map the UI skipped last time can be mapped now ({names}).")
        if pages and not mine and self.theme:
            reasons.append(f"The remote's theme is now {self.theme}, and no pages are mapped for it yet "
                           f"({len(pages)} for other themes).")
        counts = self.map.counts() if self.map else {"pages": 0, "moves": 0}
        local = self.profile
        if local and local.stamp:
            reasons = [local.stale] if local.stale else []
            stale_ui = stale_hub = 0
            mine = []
            counts = {"pages": 0,"moves":0}
        elif local and (local.stale or self.map_note):
            reasons = [local.stale or self.map_note]
        with self.input_gate:
            running, input_epoch = self.map_running, self.input_epoch
        return dict(counts, offline=local.summary() if local else None, theme=self.theme,
                    theme_pages=len(mine), stale=stale_ui + stale_hub, pages_list=mine,
                    reasons=reasons, later=self.remap_later == reasons and bool(reasons),
                    running=running, input_epoch=input_epoch, destinations=3)

    def publish_map(self):
        if self.map:
            st = self.map_status()
            st.pop("pages_list")
            self.bus.publish("map", st)

    def set_hub_digest(self, digest):
        if digest and digest != self.hub_digest:
            self.hub_digest = digest
            if self.profile and self.profile.stamp and self.profile.stamp.get("hub") and digest != self.profile.stamp["hub"]:
                self.profile.invalidate("Hub changes detected. Remap after the 950 has synced.")
            self.publish_map()

    def readonly_source(self):
        if not self.connected or self.profile is None:
            raise PermissionError("Connect the 950 by USB to check for changes. Saved pages remain local.")
        argv = self.argv_factory()[:-1]
        return lambda cmd, cap: offline_map.read_ssh(argv, cmd, cap, self.map_stop)

    def probe_profile(self):
        if not self.remap_gate.acquire(False):
            return
        try:
            self.map_stop.clear()
            before = self.profile.stamp
            files = offline_map.index(self.readonly_source()(offline_map.INDEX,4 << 20))
            if before:
                # Backups omit firmware and may contain only a subset of the artwork.
                saved = before["files"]
                changed = (any(files.get(name) != digest for name, digest in saved.items())
                           if before.get("backup") else files != saved)
                warning = "950 activities, commands, settings or artwork changed. Remap to refresh."
                if changed:
                    self.profile.invalidate(warning)
                elif self.profile.stale == warning:
                    self.profile.stale = ""
        except Exception:
            self.log("warn", "Could not check the 950. Showing the last saved version.")
        finally:
            self.remap_gate.release()
            self.publish_map()

    def remap(self):
        """Fence live input before doing any read. Never use the live action queue for mapping."""
        if not self.remap_gate.acquire(False):
            raise PermissionError("A display check is already running. Try Remap in a moment.")
        try:
            with self.input_gate:
                self.map_running = True
                self._discard_input_locked()
                self.map_stop.clear()
            self.publish_map()
            threading.Thread(target=self.map_ui, name="remap-local", daemon=True).start()
        except Exception:
            self.finish_remap()
            raise

    def finish_remap(self):
        try:
            with self.input_gate:
                self.input_epoch += 1
                self.map_running = False
                self.remap_later = None
            self.publish_map()
        finally:
            self.remap_gate.release()

    def map_ui(self):
        def progress(label):
            self.bus.publish("map_progress",dict(running=True,i=1,n=1,label=label,eta_s=None))

        def publish(stamp,path,worker):
            with self.input_gate:
                if self.map_stop.is_set() or self.stop.is_set() or not self.connected:
                    raise RuntimeError("Remap cancelled")
                if (self.hub_digest,self.theme) != (hub,theme):
                    raise RuntimeError("Sync changed during Remap. Retry when the 950 settles.")
                self.profile.commit(stamp,path,worker)
        error = ""
        try:
            hub,theme = self.hub_digest,self.theme
            remote = self.readonly_source()
            n = self.profile.rebuild(remote,self.map_stop,progress,hub,theme,publish)
            self.map_note = "Offline preview ready" + (f" · {n} updated files" if n else " · already current")
            self.log("info",self.map_note)
            self.profile_watch = time.monotonic()+120
        except Exception as exc:
            error = offline_map.reason(exc)
            self.map_note = error
            self.log("warn",error)
        finally:
            try:
                self.bus.publish("map_progress",dict(running=False, i=1,n=1,stopped=bool(error),
                                                      message=self.map_note, offline=True))
            finally:
                self.finish_remap()

    def start_prediction(self, action):
        """Show what this action led to last time, or that the window is waiting, before it runs."""
        self.learn_from = None
        if action.get("quiet") or action["kind"] == "wake":
            return
        fresh = (self.state if self.state and not self.moving and time.monotonic() - self.state_at < 3 else None)
        sig = screen_map.action_sig(action, self.pkey(self.state))
        if fresh is None and (sig or action["kind"] == "path" and (self.state or {}).get("view") in ("activities", "settings")):
            fresh = self.fresh_state()   # one short question (about 15 ms) so the move can be learned
        src = self.pkey(fresh)
        sig = screen_map.action_sig(action, src)
        if sig and src:
            self.learn_from = (src, sig)
        if action.get("quiet_map"):
            return   # Map the UI: learn, but don't flash guesses
        if self.settings.get("predict") == "off" or not sig or sig == "swipe:right":
            return
        # A jump lands on the same page from anywhere, even from a dark screen.
        hit = self.map.predict(src or (f"{self.theme or 'theme'}|*" if sig.startswith("go:") else None), sig) if self.map else None
        if hit and (sig.startswith("swipe:") and hit[0] == src or self.legacy_settings_page(hit[0])):
            hit = None
        local = action["kind"] != "key" or action.get("code") in (364, 102)
        if not hit and not local:
            return   # an RF key that the map hasn't seen: it usually leaves the screen as it is
        self.pred_id += 1
        if hit:
            key, label, page = hit
            row = self.map.page_versions(key)
            if (row.get("ui") and self.remote_info.get("ui_md5") and row["ui"] != self.remote_info["ui_md5"]) or \
               (row.get("hub") and self.hub_digest and row["hub"] != self.hub_digest and screen_map.view_of(key) in screen_map.HUB_VIEWS):
                label += " (may be out of date)"
            self.pred = {"id": self.pred_id, "key": key, "label": label, "t": time.monotonic(),
                         "frame": page if sig.startswith("swipe:") else screen_map.with_fresh_status(page, self.frame)}
            self.bus.publish("predict", {"id": self.pred_id, "kind": "map", "label": label, "page": key,
                                         "preview_id": action.get("preview_id")})
        else:
            self.pred = {"id": self.pred_id, "key": None, "label": None, "t": time.monotonic(), "frame": None}
            data = {"id": self.pred_id, "kind": "wait", "label": "not mapped yet"}
            if action["kind"] == "tap":
                data["at"] = [int(action["x"]), int(action["y"])]
            self.bus.publish("predict", data)

    def peek(self, direction, page=None, with_page=False, chain=False):
        """The picture a sideways swipe led to last time from the current page, or None."""
        if not self.map:
            return None
        if page:
            if chain and (not self.connected or not page.startswith(f"{self.theme or 'theme'}|")):
                return None
            if not chain and (not self.lcd or page != self.lcd["page"]):
                return None
        page = page or self.pkey(self.state)
        directions = ("left", "right") if chain else ("left",)
        if direction not in directions and not (direction in ("up", "down") and screen_map.vertical_page_swipes(page)):
            return None
        hit = self.map.predict(page, f"swipe:{direction}", count=False, exact=chain)
        if not hit or (not chain and hit[0] == page) or self.legacy_settings_page(hit[0]):
            return None
        if with_page:
            return hit[0], hit[2]
        return screen_map.with_fresh_status(hit[2], self.frame)

    def legacy_settings_page(self, key):
        """Older cached Settings pictures cannot identify the selected row."""
        selection = (self.state or {}).get("settings_selection")
        return (type(selection) is int and selection >= 0 and screen_map.view_of(key) == "settings"
                and not re.search(r"/sel\d+(?:/|$)", key))

    def end_prediction(self, label, cancelled=False):
        pred, self.pred = self.pred, None
        if not pred:
            return
        key = self.pkey(self.state)
        self.bus.publish("predict_end", {
            "id": pred["id"], "ms": round(1000 * (time.monotonic() - pred["t"])), "label": label,
            "cancelled": cancelled, "matched": (pred["key"] == key) if pred["key"] and not cancelled else None})

    def page_settled(self):
        """The remote is resting on a page with an exact picture: file it, the move that led here, end any prediction."""
        self.verify_lcd()
        st = self.state
        key = self.pkey(st)
        label = screen_map.page_label(st) if st else None
        # End the visual preview at verification. Compression and SQL can follow.
        if self.pred:
            self.end_prediction(label)
        elif self.awaiting_settle:
            self.bus.publish("predict_end", {"id": 0, "ms": None, "label": label, "cancelled": False, "matched": None})
        self.awaiting_settle = False
        content = screen_map.content_hash(self.frame) if self.map and key and self.frame else None
        if content and self.learned != (key, content):
            self.map.learn_page(key, label, self.frame, self.remote_info.get("ui_md5"), self.hub_digest)
            self.learned = (key, content)
            if not self.map_running:
                self.publish_map()
        if (self.needs_activity and not self.activity_ready and key and not self.map_running
                and screen_map.view_of(key) in self.needs_activity):
            self.activity_ready = True     # an activity is on: the skipped pages exist now
            self.publish_map()
        if self.map and self.learn_from and key:
            self.map.learn_move(*self.learn_from, key)
        self.learn_from = None
        self.settled_evt.set()

    def report_lag(self, how):
        """Log once per gesture: input processing through reply, then reply through bridge verification."""
        probe, self.lag_probe = self.lag_probe, None
        if not probe:
            return
        no, sent, done = probe
        now = time.monotonic()
        self.bus.publish("bridge_timing", {
            "n": no, "input_to_reply_ms": round(1000 * (done - sent)),
            "reply_to_verification_ms": round(1000 * (now - done)), "verification": how,
        })
        self.log("info", f"timing #{no} · input start to reply {round(1000 * (done - sent))} ms · "
                         f"reply to bridge picture {round(1000 * (now - done))} ms · {how}")

    def _perform(self, action):
        if not self.accepts_input(action):
            return
        if not self.connected or self.status != "online":
            self.receipt(action, "refused", "not connected", None, None)
            return
        cmd, rf = canonical(action)
        # A touch acts only on a screen the window has confirmed. If the
        # remote may have blanked since we last looked, look first; if it is
        # off, wake it instead of touching blind.
        if action["kind"] in ("tap", "path"):
            st = self.state if time.monotonic() - self.state_at < 1.0 else self.fresh_state()
            if not self.accepts_input(action):
                return
            if action.get("auto_run"):
                if not st or not st.get("screen_on") or not st.get("view"):
                    lines, rc, _ = self.ui_call("pcc_run 'sleep 0'", 20, action)
                    wake_state = self.first_json(lines) if rc == 0 else None
                    if wake_state and wake_state.get("ok") and wake_state.get("screen_on"):
                        st = self.parse_state("S " + json.dumps(wake_state))
                    else:
                        st = self.fresh_state()
                    if not self.accepts_input(action):
                        return
                if not st or not st.get("screen_on") or st.get("busy"):
                    self.receipt(action, "refused", "Auto swipe could not confirm an awake screen.", st, None)
                    return
                if st.get("view") not in ("activities", "favorites", "activity_commands", "numpad", "devices", "settings"):
                    self.receipt(action, "refused", "Auto swipe stopped outside a navigation screen.", st, None)
                    return
            if action.get("quiet_map") and (not st or not st.get("screen_on") or st.get("busy")):
                self.map_stop.set()
                self.settled_evt.set()
                return
            if not st or not st.get("screen_on") or st.get("busy"):
                why = "the remote's screen was off" if st and not st.get("screen_on") else "the remote was busy"
                lines, rc, ms = self.ui_call("pcc_run 'sleep 0'", 20, action)
                self.receipt(action, "woke", f"{why}: woke it instead of touching. Click again.", self.first_json(lines), ms)
                self.poke.set()
                return
        self.start_prediction(action)
        timeout = 25 + MAX_MS / 1000
        if action["kind"] == "wake":
            lines, rc, ms = self.ui_call("pcc_run 'sleep 0'", timeout, action)
        else:
            lines, rc, ms = self.ui_call(f"pcc_do {'--rf ' if rf else ''}{cmd}", timeout, action)
        self.last_action_at = time.monotonic()
        self.own_usb_at = self.last_action_at
        self.ran_on_remote = True
        reply = self.first_json(lines)
        other = [l for l in lines if not l.lstrip().startswith("{") and not l.startswith("ui_inject: {")]
        if reply is not None:
            self.state, self.state_at = reply, time.monotonic()
            self.moving = bool(reply.get("screen_on")) and not (reply.get("settled") and not reply.get("busy"))
            self.bus.publish("state", dict(reply, lcd_activity=self.activity_context()))
        if rc == 0 and reply and reply.get("ok"):
            status = reply.get("status", "ok")
            if action["kind"] == "wake" and status == "state":
                status = "woke"
            self.receipt(action, status, "", reply, ms)
        else:
            self.learn_from = None   # a refused action led nowhere: don't file it as a move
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
               "reply": reply, "preview_id": action.get("preview_id"), "auto_run": action.get("auto_run"),
               "accepted": bool(reply and reply.get("ok") and status not in ("refused", "error", "woke"))}
        if action.get("kind") == "go" and "destination_unsupported" in f"{status} {detail}":
            # This build has no such screen and never will: remember it for this remote_ui, and
            # let the window grey the destination out. Never guess another number for it.
            md5 = (self.remote_info or {}).get("ui_md5", "")
            self.unsupported.setdefault(md5, set()).add(action["dest"])
            row["unsupported"] = True
        self.bus.publish("receipt", row)
        if action.get("quiet_map"):
            self.map_last_ok = status in ("verified", "jumped", "state", "woke")
            self.map_skipped += not self.map_last_ok and not row.get("unsupported")
            if action.get("kind") == "go" and "unavailable" in f"{status} {detail}":
                self.needs_activity.add(action["dest"].replace("-", "_"))
            return   # Map the UI reports its steps on its own progress line
        level = "info" if status in ("verified", "jumped", "state", "woke") else "warn"
        took = f" ({row['ack_ms']} ms)" if ms is not None else ""
        preview_id = row["preview_id"]
        correlation = ""
        if action.get("kind") == "path" and isinstance(preview_id, str) and re.fullmatch(r"[a-z0-9]{1,24}-\d{1,12}", preview_id):
            correlation = f" · input {preview_id}"
        self.log(level, f"#{row['n']} {what} {where}: {status}{' - ' + detail if detail else ''}{took}{correlation}")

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
            epoch = self.input_epoch
            if (self.input_on and not self.map_running and self.keep_awake and self.connected and self.status == "online" and self.actions.empty() and
                    time.monotonic() - self.last_action_at > 10):
                try:
                    self.submit({"kind": "wake", "quiet": True, "_epoch": epoch})
                except PermissionError:
                    pass
                else:
                    self.last_action_at = time.monotonic()


# ------------------------------------------------------------------ HTTP

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "PCControl/1"
    ctl: Controller = None
    gh: "github_watch.Watcher" = None
    token = ""
    backups = None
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
            sample = self.ctl.lcd_frame
            if sample is None:
                return self._send(404, {"error": "no frame yet"})
            meta, frame = sample
            return self._send(200, frame, "application/octet-stream",
                              {"X-Frame-Seq": str(meta["seq"]), "X-Frame-Through": str(meta["through"])})
        if url.path == "/peek":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            hit = self.ctl.peek(query.get("dir", [""])[0], query.get("page", [None])[0],
                                with_page=True, chain=query.get("chain") == ["1"])
            if not hit:
                return self._send(404, {"error": "not in the map"})
            key, pixels = hit
            return self._send(200, pixels, "application/octet-stream", {"X-Page": urllib.parse.quote(key)})
        if url.path == "/predicted":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            pred = self.ctl.pred
            if not pred or not pred.get("frame") or str(pred["id"]) != query.get("id", [""])[0]:
                return self._send(404, {"error": "no such prediction"})
            return self._send(200, pred["frame"], "application/octet-stream")
        if url.path == "/api/setup":        # the welcome setup's steps (local checks only)
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, self.ctl.setup_view(self.backups))
        if url.path == "/api/hubs":         # Harmony-NG Hubs on the local network (mDNS)
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, {"hubs": hub_discovery.discover(2.0)})
        if url.path == "/api/backups":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, self.backups.view() if self.backups else {})
        if url.path == "/api/map":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            return self._send(200, self.ctl.map_status() if self.ctl.map else {})
        if url.path == "/api/map/swipes":
            if not self._token_ok(query):
                return self._send(403, {"error": "token"})
            ctl = self.ctl
            edges, frames = ctl.map.swipe_map(ctl.theme or "theme", ctl.remote_info.get("ui_md5"), ctl.hub_digest) if ctl.map else ([], {})
            edges = [edge for edge in edges if not ctl.legacy_settings_page(edge[0]) and not ctl.legacy_settings_page(edge[2])]
            used = {edge[2] for edge in edges}
            return self._send(200, {"edges": edges, "frames": {
                key: base64.b64encode(frames[key]).decode("ascii") for key in used}})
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
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon",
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

    @staticmethod
    def _quiet(fn, *args):
        try:
            fn(*args)
        except Exception:
            pass   # already logged and shown in the Backups tab

    def do_POST(self):
        if not self._host_ok() or not self._token_ok({}):
            return self._send(403, {"error": "forbidden"})
        path = urllib.parse.urlsplit(self.path).path
        cached_frame = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if path == "/api/shot" and self.headers.get_content_type() == "application/octet-stream":
                if not 0 <= length <= W * H * 2:
                    return self._send(400, {"error": "Expected a 240 × 320 cached LCD frame."})
                cached_frame = self.rfile.read(length)
                if len(cached_frame) != W * H * 2:
                    return self._send(400, {"error": "Expected a 240 × 320 cached LCD frame."})
                body = {}
            else:
                body = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        ctl = self.ctl
        try:
            if path == "/api/hub/services" and self.backups:
                if not isinstance(body, dict):
                    raise ValueError("expected a Hub service request")
                try:
                    return self._send(200, self.backups.hub_services(body))
                except backups.HubError as exc:
                    return self._send(502, {"error": str(exc)})
            if path.startswith("/api/backups/") and self.backups:
                b, op = self.backups, path.rsplit("/", 1)[1]
                source = body.get("source")
                if op in ("run", "delete", "open") and source not in ("hub", "950"):
                    raise ValueError("source is hub or 950")
                if op == "run":
                    if b.busy[source]:
                        raise PermissionError("a backup of that is already running")
                    threading.Thread(target=lambda: self._quiet(b.run, source, "manual", str(body.get("name") or "")),
                                     daemon=True).start()
                    return self._send(202, {"started": True})
                if op == "delete":
                    b.store.delete(source, str(body.get("id") or ""))
                    b.publish()
                    return self._send(200, {"ok": True})
                if op == "open":
                    os.startfile(str(b.store.folder(source)))
                    return self._send(200, {"ok": True})
                if op == "open-hub":
                    address = ctl.settings.get("hub_address") or ""
                    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?", address):
                        raise ValueError("save the Hub address first")
                    os.startfile(address + "/app/")    # in your normal browser
                    return self._send(200, {"ok": True})
                if op == "token":
                    if body.get("forget"):
                        b.forget_token()
                    else:
                        b.set_token(str(body.get("token") or ""))
                    return self._send(200, {"ok": True})
                raise ValueError("unknown backup action")
            if path == "/api/map/run":
                keys = body.get("keys")
                if keys is not None and not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
                    raise ValueError("keys is a list of page names")
                if ctl.map_running:
                    raise PermissionError("already mapping")
                ctl.remap()
                return self._send(202, {"queued": True})
            if path == "/api/map/stop":
                with ctl.input_gate:
                    ctl.map_stop.set()
                return self._send(200, {"ok": True})
            if path == "/api/map/later":
                ctl.remap_later = ctl.map_status()["reasons"]
                ctl.publish_map()
                return self._send(200, {"ok": True})
            if path == "/api/map/forget":
                if ctl.map_running:
                    raise PermissionError("Wait for Remap to finish.")
                if ctl.profile:
                    with ctl.remap_gate:
                        ctl.profile.forget()
                ctl.map.forget()
                ctl.publish_map()
                return self._send(200, {"ok": True})
            if path == "/api/map/browse":
                if not isinstance(body, dict) or not isinstance(body.get("src", ""), str):
                    raise ValueError("Expected a saved page key")
                try:
                    hit = ctl.browse(body.get("src"), body.get("action") or {}, body.get("live_content"))
                except (RuntimeError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                    return self._send(409, {"error":offline_map.reason(exc)})
                if not hit:
                    return self._send(404, {"error": "No saved page for this move."})
                key, label, frame = hit
                if isinstance(frame, dict):
                    return self._send(200, frame, extra={"X-Page": urllib.parse.quote(key),
                                                         "X-Label": urllib.parse.quote(label)})
                return self._send(200, frame, "application/octet-stream",
                                  {"X-Page": urllib.parse.quote(key), "X-Label": urllib.parse.quote(label),
                                   "X-Idle": "1" if ctl.profile and ctl.profile.ticking else "0"})
            if path == "/api/act":
                if isinstance(body,dict) and body.get("kind")=="map":
                    raise PermissionError("Use Remap to update the local display.")
                ctl.submit(body)
                return self._send(202, {"queued": True})
            if path == "/api/settings":
                for k, v in body.items():
                    if k == "keep_awake":
                        with ctl.input_gate:
                            if v and not ctl.input_on:
                                raise PermissionError("Keep awake requires Active mode.")
                            ctl.keep_awake = bool(v)
                    elif k == "input_on":
                        ctl.set_input(v)
                    elif k == "visible":
                        ctl.visible = bool(v)
                        if ctl.visible:
                            ctl.poke.set()
                    elif k == "backup_root" and isinstance(v, str):
                        v = v.strip()
                        if v and not (os.path.isabs(v) and os.path.isdir(os.path.dirname(v.rstrip("\\/")) or v)):
                            raise ValueError("the backup folder must be a full path whose parent folder exists")
                        ctl.settings[k] = v
                        ctl.save_settings()
                        if self.backups and not self.backups.sim:
                            self.backups.store = backups.Store(v or backups.DEFAULT_ROOT)
                            self.backups.publish()
                    elif k == "shots_dir" and isinstance(v, str):
                        v = v.strip().strip('"')
                        if v and not (os.path.isabs(v) and os.path.isdir(os.path.dirname(v.rstrip("\\/")) or v)):
                            raise ValueError("the screenshot folder must be a full path whose parent folder exists")
                        ctl.settings[k] = v
                        ctl.save_settings()
                    elif k == "github_user" and isinstance(v, str):
                        # the account signed in to GitHub in the GitHub pane (the window reads it)
                        v = v.strip()
                        if v and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", v):
                            raise ValueError("that isn't a GitHub username")
                        if v != ctl.settings.get(k):
                            ctl.settings[k] = v
                            ctl.save_settings()
                            if self.gh:
                                self.gh.check_now()
                    elif k == "hub_address" and isinstance(v, str):
                        v = v.strip().rstrip("/")
                        if v and not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?", v):
                            raise ValueError("the Hub address looks like http://192.168.1.10:8089")
                        ctl.settings[k] = v
                        ctl.save_settings()
                        if self.backups:
                            self.backups.publish()
                    elif k in DEFAULT_SETTINGS and isinstance(v, str):
                        allowed = {"body": ("gloss", "flat"), "buttons": ("shaded", "flat"),
                                   "moving": tuple(MOVING_FRAME_INTERVAL), "idle": tuple(IDLE_INTERVAL),
                                   "shot_scale": ("1", "2", "3"),
                                   "github": tuple(github_watch.INTERVALS), "predict": PREDICT, "trail": ("on", "off"),
                                   "backup_hub": backups.SCHEDULES["hub"], "backup_950": backups.SCHEDULES["950"],
                                   "backup_950_size": tuple(backups.REMOTE_SETS)}[k]
                        if v not in allowed:
                            raise ValueError(f"{k} must be one of {allowed}")
                        ctl.settings[k] = v
                        ctl.save_settings()
                        ctl.poke.set()
                        if k == "github" and self.gh and v != "off":
                            self.gh.check_now()
                    else:
                        raise ValueError(f"unknown setting {k}")
                ctl.bus.publish("settings", {"settings": ctl.settings, "keep_awake": ctl.keep_awake,
                                             "input_on": ctl.input_on, "input_epoch": ctl.input_epoch})
                return self._send(200, {"ok": True, "input_on": ctl.input_on, "input_epoch": ctl.input_epoch})
            if path == "/api/shot/open":
                folder = Path(ctl.settings["shots_dir"] or SHOTS)
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(folder), "explore")
                except OSError as exc:
                    return self._send(409, {"error": f"Could not open screenshots folder: {exc}"})
                return self._send(200, {"ok": True})
            if path == "/api/shot":
                frame = cached_frame if cached_frame is not None else ctl.frame
                if frame is None:
                    raise PermissionError("no frame yet")
                scale = body.get("scale", int(ctl.settings["shot_scale"]))
                if type(scale) is not int or scale not in (1, 2, 3):
                    raise ValueError("choose a screenshot size of 1×, 2× or 3×")
                try:
                    out = save_lcd_shot(frame, Path(ctl.settings["shots_dir"] or SHOTS), scale,
                                        cached=cached_frame is not None)
                except OSError as exc:
                    return self._send(409, {"error": f"Could not save screenshot: {exc}. Check the folder in Tools."})
                ctl.log("info", f"saved {out}")
                return self._send(200, {"path": str(out), "snippet": shot_snippet(out.name)})
            if path.startswith("/api/gh/"):
                return self.gh_post(path[8:], body)
            if path == "/api/note":
                # A line from the page for the app's log (the GitHub pane's problems, for now).
                level = body.get("level") if body.get("level") in ("info", "warn", "error") else "info"
                ctl.log(level, str(body.get("text") or "")[:300])
                if isinstance(body.get("lcd_timing"), dict):
                    ctl.bus.publish("lcd_timing", body["lcd_timing"])
                return self._send(200, {"ok": True})
            if path == "/api/setup":
                op = body.get("op")
                st = ctl.settings
                later = [x for x in st.get("setup_later", "").split(",") if x]
                if op == "seen":
                    st["setup_seen"] = "yes"
                elif op in ("later", "now") and body.get("step") in setup_check.CAN_WAIT:
                    later = [x for x in later if x != body["step"]] + ([body["step"]] if op == "later" else [])
                    st["setup_later"] = ",".join(later)
                elif op == "install_helper":
                    if not ctl.connected:
                        return self._send(409, {"error": "the remote isn't connected"})
                    ok, msg = ctl.install_helper()
                    return self._send(200 if ok else 500, {"ok": ok, "message": msg})
                elif op == "open_guide":     # a fixed address, never one from the page
                    webbrowser.open(setup_check.INSTALL_GUIDE)
                    return self._send(200, {"ok": True})
                elif op == "trust_key":
                    return self._send(200, {"ok": True, "removed": ctl.trust_new_host_key()})
                elif op == "key_file":
                    f = str(body.get("path") or "").strip().strip('"')
                    if f and not Path(f).is_file():
                        return self._send(400, {"error": "There's no file at that path."})
                    st["ssh_key"] = f
                    ctl.reconnect()
                else:
                    return self._send(400, {"error": "unknown op"})
                ctl.save_settings()
                return self._send(200, ctl.setup_view(self.backups))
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
            if body.get("in_pane"):        # the page opens it in the GitHub pane itself
                return self._send(200, {"ok": True})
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


EDGE_PROFILE = Path(os.environ.get("PCC_EDGE_PROFILE") or HERE / ".edge-harmony-ng")   # override: tests only
# PC Control's own window (host/, built with "dotnet build -c Release"): the page, with GitHub
# embedded in its GitHub pane. Without it, the page opens in an Edge app window instead.
HOST_EXE = HERE / "host" / "out" / "PCControlHost.exe"
WEBVIEW_DATA = Path(os.environ.get("PCC_WEBVIEW_DATA") or HERE / ".webview")   # override: tests only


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


def quiet_profile():
    """No password saving or form filling in the window's profile: you sign in to GitHub
    there, and Edge shouldn't keep (or offer to keep) the password. Set before each start,
    as Edge reads its preferences only when it starts."""
    prefs = EDGE_PROFILE / "Default" / "Preferences"
    try:
        data = json.loads(prefs.read_text("utf-8"))
    except (OSError, ValueError):
        return
    want = {"credentials_enable_service": False, "credentials_enable_autosignin": False}
    data.setdefault("profile", {})["password_manager_enabled"] = False
    data.setdefault("autofill", {}).update({"profile_enabled": False, "credit_card_enabled": False})
    data.update(want)
    prefs.write_text(json.dumps(data), "utf-8")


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
    if HOST_EXE.is_file() and os.name == "nt":
        subprocess.Popen([str(HOST_EXE), "--url", url, "--data", str(WEBVIEW_DATA)])
        return
    # An app window (no tabs, no address bar) in its own profile folder next to the app, so
    # your normal Edge profiles are never used. Sync is off and the first-run pages are
    # skipped: a new profile otherwise signs in with an account already on the PC, syncs your
    # extensions and opens their welcome pages in a second window.
    browser = find_browser()
    if not browser:
        webbrowser.open(url)
        return
    seed_profile()
    quiet_profile()
    w, h, x, y = window_box()
    subprocess.Popen([browser, f"--app={url}", f"--window-size={w},{h}", f"--window-position={x},{y}",
                      f"--user-data-dir={EDGE_PROFILE}", "--profile-directory=Default",
                      "--no-first-run", "--no-default-browser-check",
                      "--disable-extensions", "--disable-sync", "--disable-background-networking",
                      # Edge's automatic sign-in with an account already on the PC (feature name
                      # found in msedge.dll 158; --disable-sync alone doesn't stop the sign-in).
                      "--disable-features=msImplicitSignin"])


SHORTCUT_NAME = "ng-pc.lnk"
OLD_SHORTCUT_NAMES = ("950 PC Control.lnk", "ng\u00b7pc.lnk")    # earlier names: replaced by the new one


def shortcut_path():
    """The Start menu entry. Windows only offers Pin to Start and Pin to taskbar for shortcuts to
    programs, never for ones to a .cmd file, so this one runs pythonw.exe (Python without a
    console window) on pc_control.py."""
    folder = os.environ.get("PCC_SHORTCUT_DIR") or os.path.join(
        os.environ.get("APPDATA") or "", "Microsoft", "Windows", "Start Menu", "Programs")
    return Path(folder) / SHORTCUT_NAME


def windowless_python():
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return w if w.is_file() else exe


def save_lcd_shot(frame, folder, scale=1, *, cached=False):
    """Save the selected LCD frame:
    a PNG at 1, 2 or 3 times its real 240x320 size, named by time, in `folder` (made if needed)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    stem = time.strftime(("950-cached-" if cached else "950-") + "%Y%m%d-%H%M%S")
    png = rgb565_to_png(frame, scale)
    n = 1
    while True:
        suffix = "" if n == 1 else f"-{n}"
        out = folder / f"{stem}{suffix}.png"
        try:
            file = out.open("xb")
        except FileExistsError:
            n += 1
            continue
        try:
            with file:
                file.write(png)
        except OSError:
            out.unlink(missing_ok=True)
            raise
        return out


def shot_snippet(name, alt="Harmony Elite 950 screen"):
    """The HTML GitHub takes for a screenshot, shown at the remote's real size whatever the PNG's scale
    (a 2x or 3x PNG stays sharp on high-DPI screens)."""
    safe = html_escape(name)
    return f'<img width="{W}" height="{H}" alt="{html_escape(alt)}" src="{safe}" />'


def html_escape(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def make_shortcut():
    path = shortcut_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # WScript.Shell writes the .lnk; the values go in through the environment, so paths with
    # quotes or spaces can't break the script.
    env = dict(os.environ, PCC_LNK=str(path), PCC_TARGET=str(windowless_python()),
               PCC_ARGS=f'"{HERE / "pc_control.py"}"', PCC_DIR=str(HERE), PCC_ICON=f"{WEB / 'icon.ico'},0")
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PCC_LNK); "
              "$s.TargetPath = $env:PCC_TARGET; $s.Arguments = $env:PCC_ARGS; "
              "$s.WorkingDirectory = $env:PCC_DIR; $s.IconLocation = $env:PCC_ICON; "
              "$s.Description = 'Mirror and drive a Harmony Elite 950 running Harmony-NG'; $s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env,
                       capture_output=True, text=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not path.is_file():
        raise ValueError("couldn't make the shortcut: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1])
    for old in OLD_SHORTCUT_NAMES:                 # the app's earlier name: one entry, not two
        (path.parent / old).unlink(missing_ok=True)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="ng-pc")
    ap.add_argument("--port", type=int, default=8950)
    if (HERE / "sim950.py").is_file():
        ap.add_argument("--sim", action="store_true", help="use a simulated 950 (sim950.py)")
    else:
        ap.set_defaults(sim=False)
    ap.add_argument("--no-window", action="store_true", help="don't open a window; print the URL")
    ap.add_argument("--keep-running", action="store_true", help="keep running after the window closes")
    ap.add_argument("--no-github", action="store_true", help="don't watch GitHub")
    ap.add_argument("--make-shortcut", action="store_true", help="add ng-pc to the Start menu, then exit (the installer uses this)")
    args = ap.parse_args(argv)
    if args.make_shortcut:
        print(f"made {make_shortcut()}")
        return
    if sys.stdout is None:
        # Started from the Start menu shortcut (pythonw.exe): there is no console, so what would
        # be printed goes to pc-control.log next to the app, newest run only.
        log_name = "pc-control-sim.log" if args.sim else "pc-control.log"   # a simulated run never overwrites yours
        sys.stdout = sys.stderr = open(HERE / log_name, "w", encoding="utf-8", buffering=1)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    if args.sim:
        def argv_factory():
            return [sys.executable, "-u", str(HERE / "sim950.py")]
    else:
        def argv_factory():   # the key is looked up each time, so a key found or chosen in Setup is used at once
            return ssh_argv(ctl.key().get("path") or str(setup_check.ssh_dir() / "harmony_owner_ed25519"))
    if args.sim:   # the simulator keeps its own settings, so trying things never changes the real ones
        globals()["SETTINGS_FILE"] = HERE / "settings-sim.json"
    journal = logging.Logger("ng-pc events", logging.INFO)
    try:
        event_name = "pc-control-sim-events.jsonl" if args.sim else "pc-control-events.jsonl"
        journal.addHandler(RotatingFileHandler(HERE / event_name, maxBytes=2_000_000, backupCount=2, encoding="utf-8"))
    except OSError as exc:
        print(f"Could not open the ng-pc event log: {exc}", flush=True)
    bus = Bus(journal)
    screens = screen_map.ScreenMap(HERE / ("screen-map-sim.sqlite" if args.sim else "screen-map.sqlite"))
    ctl = Controller(argv_factory, bus, screens)
    if not args.sim:
        ctl.profile = offline_map.SavedProfile(HERE / ".local-950")
    if args.sim:
        ctl.pc_ip = None
    token_path = HERE / ("hub-token-sim.bin" if args.sim else "hub-token.bin")
    root = Path(os.environ.get("PCC_BACKUP_ROOT") or (HERE / "sim-backups" if args.sim else
                                                      (ctl.settings.get("backup_root") or backups.DEFAULT_ROOT)))
    Handler.backups = BackupRunner(ctl, root, token_path,
                                   (lambda: [sys.executable, "-u", str(HERE / "sim950.py")]) if args.sim else (lambda: argv_factory()[:-1]))
    Handler.backups.sim = args.sim
    if not args.sim:
        ctl.read_hub_activity = Handler.backups.read_activity
    threading.Thread(target=Handler.backups.loop, daemon=True).start()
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
    bus.publish("log", {"t": time.strftime("%H:%M:%S"), "level": "info", "text": "ng-pc session started"})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=ctl.run, daemon=True).start()
    threading.Thread(target=ctl.keep_awake_loop, daemon=True).start()
    if not args.sim:
        threading.Thread(target=watch_load, args=(bus, ctl.stop), daemon=True).start()
    if not args.no_github:
        Handler.gh = github_watch.Watcher(bus.publish, lambda: ctl.settings.get("github", "1m"), ctl.log,
                                          user=lambda: ctl.settings.get("github_user") or None)
        threading.Thread(target=Handler.gh.run, daemon=True).start()
    print(f"ng-pc{' (simulated 950)' if args.sim else ''}: {url}", flush=True)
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
    ctl.map_stop.set()
    if ctl.profile:
        ctl.profile.close()
    Handler.backups.stop.set()
    Handler.backups.poke.set()
    if Handler.gh:
        Handler.gh.stop.set()
        Handler.gh.poke.set()
    ctl.drop("exiting")
    server.shutdown()


if __name__ == "__main__":
    main()
