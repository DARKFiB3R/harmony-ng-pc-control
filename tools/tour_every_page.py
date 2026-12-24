"""A test tour of every page of the 950 through a running PC Control, allowing you to easily see,
per move, whether the page was predicted from the screen map, whether the guess matched, and the
timings.

    py -3.13 tools/tour_every_page.py <token> <number of devices>

The token is the t= value in the window's address. The tour only uses Go-to jumps, sideways
swipes and the Activities and Devices keys: it never taps, so it can't start an activity or press
a device command. Run Map the UI first. Activity commands, Numpad, Favourites and Gestures are
refused while no activity runs."""
import json
import sys
import threading
import time
import urllib.request

PORT, TOKEN = 8950, sys.argv[1]
BASE = f"http://127.0.0.1:{PORT}"
events = []


def listen():
    req = urllib.request.Request(f"{BASE}/events?t={TOKEN}")
    with urllib.request.urlopen(req, timeout=600) as r:
        kind = None
        for raw in r:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: ") and kind in ("predict", "predict_end", "receipt", "log", "frame"):
                events.append((time.monotonic(), kind, json.loads(line[6:])))


def act(a):
    req = urllib.request.Request(f"{BASE}/api/act", data=json.dumps(a).encode(),
                                 headers={"Content-Type": "application/json", "X-PCC-Token": TOKEN})
    urllib.request.urlopen(req, timeout=10).read()


L = {"kind": "path", "fling": True, "points": [[200, 200], [150, 200, 40], [90, 200, 40], [50, 200, 30]]}
R = {"kind": "path", "fling": True, "points": [[40, 200], [90, 200, 40], [150, 200, 40], [190, 200, 30]]}
plan = []
for d in ("activities", "devices", "settings", "preferences", "display", "controls", "power", "system", "themes",
          "graphic-themes", "colour-themes", "wallpaper", "theme-schedule", "day-theme", "night-theme",
          "activity-commands", "numpad", "favorites", "gestures"):
    plan.append((f"go {d}", {"kind": "go", "dest": d}))
for i in range(int(sys.argv[2])):
    plan.append((f"go device {i + 1}", {"kind": "go", "dest": "device", "index": i}))
    plan.append((f"swipe back from device {i + 1}", R))
plan += [("go activities", {"kind": "go", "dest": "activities"}), ("swipe left", L), ("swipe left", L), ("swipe left", L),
         ("swipe right", R), ("swipe right", R), ("swipe right", R),
         ("key Devices", {"kind": "key", "code": 102, "ms": 80}), ("key Activities", {"kind": "key", "code": 364, "ms": 80}),
         ("key Devices", {"kind": "key", "code": 102, "ms": 80})]

threading.Thread(target=listen, daemon=True).start()
time.sleep(1.5)
act({"kind": "wake"})
time.sleep(2)
marks = []
for name, a in plan:
    t0 = time.monotonic()
    act(a)
    marks.append((name, t0))
    time.sleep(2.3)
time.sleep(2)

rows = []
for k, (name, t0) in enumerate(marks):
    t1 = marks[k + 1][1] if k + 1 < len(marks) else t0 + 5
    ev = [e for e in events if t0 <= e[0] < t1]
    pred = next((d for _, kd, d in ev if kd == "predict"), None)
    end = next((d for _, kd, d in ev if kd == "predict_end" and pred and d.get("id") == pred.get("id")), None)
    rec = next((d for _, kd, d in ev if kd == "receipt"), None)
    timing = next((d["text"] for _, kd, d in ev if kd == "log" and d["text"].startswith("timing")), "")
    status = rec["status"] if rec else "?"
    if pred is None:
        shown = "not predicted"
    elif pred["kind"] == "map":
        shown = f"predicted {pred['label']}"
    else:
        shown = "waited (not mapped)"
    match = "" if not end else ("matched" if end.get("matched") else "DIFFERENT" if end.get("matched") is False else "")
    rows.append((name, status, shown, match, end.get("ms") if end else None, timing.split(": ", 1)[-1] if timing else ""))
for r in rows:
    print(" | ".join(str(x) for x in r))
