"""A simulated 950 for testing PC Control without hardware.

It speaks the same line protocol as the shell functions pc_control.py defines
on the remote (pcc_hello, pcc_state, pcc_chk, pcc_do, pcc_run, pcc_log), and
sends screens as real lzop streams. The bridge opens two of these (input and
screen), so they share state through a small JSON file in the temp folder.

The screen is a stand-in, not the real UI: a background picture per view, a
highlighted row where you tap, vertical scrolling from drags (flings go
further), a seconds block in the corner that changes every 10 s (the "clock"),
and blanking after 15 s without input, like the remote.

Pillow is used to load the pictures when available (dev machines); without it
the sim draws plain colour bands.
"""

import hashlib
import json
import os
from pathlib import Path
import random
import shlex
import struct
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lzo1x  # noqa: E402

W, H = 240, 320
STATE = Path(os.environ.get("PCC_SIM_STATE") or Path(tempfile.gettempdir()) / "pcc-sim950-state.json")
IMG = Path(__file__).resolve().parent.parent / "mockups" / "img"
VIEWS = {"activities": "activities-neon-render.png", "devices": "devices-capture.png",
         "settings": "activities-minecraft-render.png"}
SWIPE_PAGES = ("activities", "favorites", "activity_commands", "numpad")
LOCAL = {102, 364, 74, 78, 148, 149, 202, 203}
BLANK_AFTER = 15.0
out = sys.stdout.buffer


BUSY_RATE = float(os.environ.get("PCC_SIM_BUSY", "0"))  # share of state replies that come back busy


def now():
    return time.time()


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"view": "activities", "sel": -1, "scroll": 0, "from": 0, "to": 0, "a0": 0, "a1": 0,
                "last_input": now(), "settings_page": "categories", "jump": 0}


def save_state(st):
    tmp = STATE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st))
    os.replace(tmp, STATE)


_bg = {}


def background(view):
    if view in _bg:
        return _bg[view]
    try:
        from PIL import Image
        im = Image.open(IMG / VIEWS[view]).convert("RGB").resize((W, H), Image.NEAREST)
        px = im.tobytes()
        buf = bytearray(W * H * 2)
        for i in range(W * H):
            r, g, b = px[3 * i], px[3 * i + 1], px[3 * i + 2]
            struct.pack_into("<H", buf, 2 * i, ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
    except Exception:
        colour = {"activities": 0x18E3, "devices": 0x0210, "settings": 0x4208,
                  "favorites": 0x4010, "activity_commands": 0x4402, "numpad": 0x2204,
                  "gestures": 0x3188}[view]
        buf = bytearray()
        for y in range(H):
            c = colour + (0x0841 if (y // 40) % 2 else 0)
            buf += struct.pack("<H", c) * W
    _bg[view] = bytes(buf)
    return _bg[view]


def scroll_now(st, t):
    if t >= st["a1"] or st["a1"] <= st["a0"]:
        return st["to"]
    k = (t - st["a0"]) / (st["a1"] - st["a0"])
    k = 1 - (1 - k) ** 3
    return round(st["from"] + (st["to"] - st["from"]) * k)


def render(st, t):
    src = background(st["view"])
    buf = bytearray(src)
    off = scroll_now(st, t) % 260
    if off:  # roll the list area (y 40..299)
        row = W * 2
        area = src[40 * row:300 * row]
        cut = off * row
        buf[40 * row:300 * row] = area[cut:] + area[:cut]
    if st["sel"] >= 0:  # highlight the tapped row
        y0 = 40 + ((st["sel"] * 40 - off) % 260)
        for y in range(y0, min(y0 + 38, 300)):
            for x in range(4, W - 4):
                i = 2 * (y * W + x)
                v = (buf[i] | buf[i + 1] << 8) ^ 0xF800
                buf[i], buf[i + 1] = v & 255, v >> 8
    secs = int(t) // 10 % 6  # the "clock": a corner block that changes every 10 s
    colour = (0xFFE0, 0x07FF, 0xF81F, 0xFFFF, 0x07E0, 0xF800)[secs]
    for y in range(4, 12):
        for x in range(W - 14, W - 4):
            struct.pack_into("<H", buf, 2 * (y * W + x), colour)
    return bytes(buf)


def ui_state(st, status="state", receipt=None, t=None):
    t = now() if t is None else t
    screen_on = t - st["last_input"] < BLANK_AFTER
    settled = t >= st["a1"]
    rec = {"downs": 0, "ups": 0, "frames": 0, "expected_frames": 0, "down": [-1, -1], "up": [-1, -1],
           "key": 0, "mismatch": False}
    rec.update(receipt or {})
    return {"ok": True, "status": status, "pid": 4242, "grabbed": status != "state",
            "ready": screen_on and settled, "settled": settled, "busy": False, "screen_on": screen_on,
            "touch_enabled": True, "capacitive_enabled": True, "view": st["view"],
            "settings_page": st["settings_page"], "menu": False, "menu_selection": 0,
            "selected_activity": st["sel"] if st["view"] == "activities" else -1,
            "selected_device": st["sel"] if st["view"] == "devices" else -1, "selected_command": -1,
            "settings_selection": st["sel"] if st["view"] == "settings" else 0, "local_focus": False,
            "list_offset": scroll_now(st, t), "home_offset": 0, "jump_target": st["jump"], "receipt": rec}


def line(text):
    out.write(text.encode() + b"\n")


def wake(st):
    """Acquiring the lease wakes the screen; the first touch after blanking only wakes it."""
    was_on = now() - st["last_input"] < BLANK_AFTER
    st["last_input"] = now()
    if not was_on:
        time.sleep(0.25)  # fade-in before ready
    return was_on


def do(args):
    rf = args[:1] == ["--rf"]
    args = args[1:] if rf else args
    st = load_state()
    wake(st)
    save_state(st)
    cmd, *v = args
    v = [int(a) for a in v]
    if cmd == "tap":
        x, y, ms = v
        time.sleep((ms + 12) / 1000)
        if 40 <= y < 300:
            st["sel"] = ((y - 40 + scroll_now(st, now())) % 260) // 40
        st["a0"], st["a1"] = now(), now() + 0.12  # press highlight animation
        st["from"] = st["to"] = scroll_now(st, now())
        rec = {"downs": 1, "ups": 1, "frames": 1, "expected_frames": 1, "down": [x, y], "up": [x, y]}
    elif cmd == "path":
        sx, sy, *segs = v
        pts = [(sx, sy, 12)] + [tuple(segs[i:i + 3]) for i in range(0, len(segs), 3)]
        frames = 1
        for (_, _, ms) in pts[1:]:
            time.sleep(ms / 1000)
            frames += max(1, ms // 12)
        dy = pts[-1][1] - sy
        last = pts[-1]
        prev = pts[-2]
        speed = abs(last[1] - prev[1]) / max(last[2], 1)  # px per ms in the final segment
        cur = scroll_now(st, now())
        target = cur - dy - (int(dy * 3) if speed > 0.4 else 0)
        st["from"], st["to"] = cur, max(0, target)
        st["a0"], st["a1"] = now(), now() + (0.9 if speed > 0.4 else 0.15)
        dx = last[0] - sx
        if st["view"] in SWIPE_PAGES and abs(dx) >= 40 and abs(dx) > 2 * abs(dy):
            index = SWIPE_PAGES.index(st["view"]) + (1 if dx < 0 else -1)
            st.update(view=SWIPE_PAGES[max(0, min(index, len(SWIPE_PAGES) - 1))], **{"from": 0, "to": 0})
        rec = {"downs": 1, "ups": 1, "frames": frames, "expected_frames": frames, "down": [sx, sy],
               "up": [last[0], last[1]]}
    elif cmd == "key":
        code, ms = v
        if code not in LOCAL and not rf:
            line("ui_inject: " + json.dumps(ui_state(st, "rf_required")).replace(" ", ""))
            line("@@RC 1")
            return
        time.sleep(ms / 1000)
        if code == 364:
            st.update(view="activities", sel=-1, **{"from": 0, "to": 0})
        elif code == 102:
            st.update(view="devices", sel=-1, **{"from": 0, "to": 0})
        st["a0"], st["a1"] = now(), now() + 0.2
        rec = {"key": code}
    elif cmd == "go":
        n = v[0]
        if n in (16, 17, 18):     # like the handset firmware: no colour list, wallpaper or schedule page
            line(json.dumps(dict(ui_state(st, "destination_unsupported"), ok=False)).replace(" ", ""))
            line("@@RC 1")
            return
        if n == 21 and len(v) > 1 and v[1] >= 6:     # the simulated remote has 6 devices
            line(json.dumps(dict(ui_state(st, "destination_unavailable"), ok=False)).replace(" ", ""))
            line("@@RC 1")
            return
        if n == 21:
            st.update(view="devices", sel=v[1] if len(v) > 1 else 0, jump=n, **{"from": 0, "to": 0, "a0": now(), "a1": now()})
            save_state(st)
            line(json.dumps(ui_state(st, "jumped")).replace(" ", ""))
            line("@@RC 0")
            return
        view = {1:"activities", 2:"devices", 3:"activity_commands", 4:"numpad", 5:"favorites", 6:"gestures"}.get(n, "settings")
        st.update(view=view, sel=-1, jump=n, **{"from": 0, "to": 0, "a0": now(), "a1": now()})
        st["settings_page"] = "categories" if view != "settings" else "preferences"
        save_state(st)
        line(json.dumps(ui_state(st, "jumped")).replace(" ", ""))
        line("@@RC 0")
        return
    else:
        line("ui_inject: invalid action or arguments")
        line("@@RC 1")
        return
    save_state(st)
    line(json.dumps(ui_state(st, "verified", rec)).replace(" ", ""))
    line("@@RC 0")


cpu = [1000, 0, 500, 50000, 10]


sim_irq = [1000, 0.0]


def info():
    """What pcc_info prints on the real remote. PCC_SIM_UI and PCC_SIM_THEME let tests change it."""
    ui = os.environ.get("PCC_SIM_UI", "5182")
    theme = os.environ.get("PCC_SIM_THEME", "theme-neon")
    return (f"ui_md5={hashlib.md5(ui.encode()).hexdigest()} conf_md5={hashlib.md5(theme.encode()).hexdigest()} "
            f"theme={theme} theme_auto=0 theme_day=light theme_night=dark night_start=16 night_end=7")


def fake_tar():
    """Run as `sim950.py "cd /data && busybox tar cf - ..."`: a small tar, like a 950 backup."""
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, body in (("remote_settings.conf", b"theme=theme-neon\ntimeout=15\n"),
                           ("themes/theme-neon/theme.json", b"{}" * 2000)):
            ti = tarfile.TarInfo(name)
            ti.size = len(body)
            t.addfile(ti, io.BytesIO(body))
    out.write(buf.getvalue())
    out.flush()


def fake_install():
    """What the remote prints for Setup's helper install: the md5 of the file it received."""
    import hashlib
    data = sys.stdin.buffer.read()
    time.sleep(0.6)
    st = load_state()
    st["helper_installed"] = True
    save_state(st)
    line(hashlib.md5(data).hexdigest() + "  /tmp/ui_inject")
    out.flush()


def main():
    if len(sys.argv) > 1 and "tar cf" in sys.argv[1]:
        fake_tar()
        return
    if len(sys.argv) > 1 and "/tmp/ui_inject.new" in sys.argv[1]:
        fake_install()
        return
    defs = True
    for raw in sys.stdin.buffer:
        text = raw.decode().strip()
        if defs:
            if text == 'echo "@@DEFS"':
                line("@@DEFS")
                out.flush()
                defs = False
            continue
        if not text:
            continue
        words = shlex.split(text)
        cmd, args = words[0], words[1:]
        st = load_state()
        if cmd == "pcc_hello":
            service = os.environ.get("PCC_SIM_SERVICE", "1")       # 0: firmware without the automation service
            helper = os.environ.get("PCC_SIM_HELPER") != "missing" or st.get("helper_installed")
            version = "remote-ui-automation-v1" if helper and service != "0" else ""
            line(f"HELLO stride=480 pan=0,0 version={version} helper=simulated ui_pid=4242 zip=lzop service={service} " + info())
            line("@@END")
        elif cmd == "pcc_irq":
            sim_irq[0] += int(float(os.environ.get("PCC_SIM_IRQ", "40")) * (now() - sim_irq[1])) if sim_irq[1] else 0
            sim_irq[1] = now()
            line(f"IRQ  58:  {sim_irq[0]}     cp_intc  musb-hdrc")
            line("@@END")
        elif cmd == "pcc_rf":
            line(json.dumps({"version": 1, "devices": [{"id": str(i + 1), "name": n} for i, n in enumerate(
                ("Amplifier", "TV", "Media player", "Game console", "Blu-ray", "Projector"))]}))
            line("@@END")
        elif cmd == "pcc_conf":
            line("CONF " + info())
            line("@@END")
        elif cmd == "pcc_state":
            time.sleep(0.004)
            line("S " + json.dumps(ui_state(st)).replace(" ", ""))
            line("@@END")
        elif cmd == "pcc_chk":
            time.sleep(0.008)
            t = now()
            if random.random() < BUSY_RATE:
                # What the real helper prints when the service is taken (seen live 2026-12-24).
                line("S ui_inject: " + random.choice(("missing or oversized UI acknowledgement",
                                                      "automation request: Broken pipe")))
                line("@@END")
                continue
            line("S " + json.dumps(ui_state(st, t=t)).replace(" ", ""))
            busy = random.randint(1, 4) + (30 if t < st["a1"] else 0)
            cpu[0] += busy
            cpu[3] += 100 - busy
            line("C cpu  " + " ".join(map(str, cpu)) + " 0 0 0 0 0")
            if t - st["last_input"] < BLANK_AFTER:
                frame = render(st, t)
                h = hashlib.md5(frame).hexdigest()
                if args and args[0] == h:
                    line(f"H {h} 0,0")
                else:
                    line(f"F {h} 0,0")
                    out.write(lzo1x.write_lzop(frame))
                    line("")
                    line("P 0,0")
            line("@@END")
        elif cmd == "pcc_do":
            do(args)
        elif cmd == "pcc_run":
            rf = args[:1] == ["--rf"]
            for c in (args[1:] if rf else args):
                if c.split()[0] == "sleep":
                    wake(st)
                    save_state(st)
                    time.sleep(int(c.split()[1]) / 1000)
                    line(json.dumps(ui_state(st)).replace(" ", ""))
            line("@@RC 0")
        elif cmd == "pcc_log":
            for i in range(min(int(args[0]), 8)):
                line(f"[*] simulated remote_ui log line {i + 1}")
            line("@@END")
        else:
            line(f"sh: {cmd}: not found")
        out.flush()


if __name__ == "__main__":
    main()
