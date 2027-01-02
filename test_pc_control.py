"""Tests for ng-pc's host side: py -3.13 -B test_pc_control.py"""

import gzip
import io
import random
import struct
import time
import unittest
import zlib
from unittest.mock import patch

import github_watch as gw
import lzo1x
import pc_control as pc
import screen_map as sm
import backups as bk

ME = "tester"                       # the account the GitHub diff tests read as


def diff_prs(old, new, gone):
    return gw.diff_prs(old, new, gone, me=ME)


class Lzo(unittest.TestCase):
    def test_round_trips(self):
        rnd = random.Random(1)
        for n in (0, 1, 2, 3, 4, 5, 17, 238, 239, 240, 300, 5000, 70000):
            for kind in range(3):
                if kind == 0:
                    data = bytes(rnd.getrandbits(8) for _ in range(n))
                elif kind == 1:
                    data = bytes(rnd.choice(b"ab") for _ in range(n))
                else:
                    data = bytes((i // rnd.randint(1, 40)) % 7 for i in range(n))
                self.assertEqual(lzo1x.decompress(lzo1x.compress(data), len(data)), data, (n, kind))

    def test_rgb565_frame(self):
        frame = bytearray()
        for y in range(320):
            for x in range(240):
                v = 0x18E3 if (y // 40) % 2 else 0xF800 if 100 < x < 140 else 0x0210
                frame += struct.pack("<H", v)
        self.assertEqual(lzo1x.decompress(lzo1x.compress(frame)), bytes(frame))

    def test_m1_short_match_after_state_literals(self):
        # 17+3 start form, "abc", then an M1 match (distance 3, length 2), end marker.
        self.assertEqual(lzo1x.decompress(bytes([20]) + b"abc" + bytes([8, 0, 0x11, 0, 0])), b"abcab")

    def test_three_byte_match_after_long_literal_run(self):
        data = bytes(random.Random(2).getrandbits(8) for _ in range(2100))
        stream = bytes([0] * 9 + [42]) + data + bytes([0, 0, 0x11, 0, 0])
        self.assertEqual(lzo1x.decompress(stream), data + data[-2049:-2046])

    def test_lzop_container_leaves_following_text(self):
        data = bytes(range(256)) * 600
        pipe = io.BytesIO(lzo1x.write_lzop(data) + b"\nP 0,320\n")
        self.assertEqual(lzo1x.read_lzop(pipe.read), data)
        self.assertEqual(pipe.read(), b"\nP 0,320\n")

    def test_gzip_frame_leaves_following_text(self):
        data = bytes(range(256)) * 600
        pipe = pc.Pipe(io.BytesIO(gzip.compress(data, 1) + b"\nP 0,320\n@@END\n"))
        deadline = time.monotonic() + 5
        page = pc.read_gzip(lambda n: pipe.read(n, deadline), pipe.unread, len(data))
        self.assertEqual(page, data)
        self.assertEqual([pipe.readline(deadline) for _ in range(3)], ["", "P 0,320", "@@END"])

    def test_gzip_bad_or_oversized_frame_is_refused(self):
        stream = gzip.compress(bytes(1000), 1)
        for bad, limit in ((b"not gzip", 1000), (stream, 999), (stream[:-4], 1000)):
            source = io.BytesIO(bad)
            with self.assertRaises(ValueError):
                pc.read_gzip(source.read, lambda rest: None, limit)

    def test_lzop_checksum_mismatch_is_caught(self):
        data = bytes(range(256)) * 600
        stream = bytearray(lzo1x.write_lzop(data))
        stream[-10] ^= 0x40  # corrupt the compressed data
        with self.assertRaises(lzo1x.LzoError):
            lzo1x.read_lzop(io.BytesIO(bytes(stream)).read)

    def test_bad_streams_raise(self):
        for bad in (b"", b"\x00", bytes([30]) + b"ab", bytes([0x20, 0xFF, 0xFF])):
            with self.assertRaises(lzo1x.LzoError):
                lzo1x.decompress(bad)


class Commands(unittest.TestCase):
    def test_tap_and_path(self):
        self.assertEqual(pc.canonical({"kind": "tap", "x": 100, "y": 105, "ms": 84}), ("tap 100 105 84", False))
        cmd, _ = pc.canonical({"kind": "path", "points": [[120, 245], [120, 115, 400], [120, 115, 150]]})
        self.assertEqual(cmd, "path 120 245 120 115 400 120 115 150")

    def test_limits(self):
        bad = [
            {"kind": "tap", "x": 240, "y": 0},
            {"kind": "tap", "x": 0, "y": 0, "ms": 5},
            {"kind": "tap", "x": "1; reboot", "y": 0},
            {"kind": "tap", "x": True, "y": 0},
            {"kind": "path", "points": [[0, 0]] + [[1, 1, 10]] * 25},
            {"kind": "path", "points": [[0, 0], [1, 1, 9990]]},
            {"kind": "key", "code": 1},
            {"kind": "go", "dest": "reboot"},
            {"kind": "go", "dest": "device"},
            {"kind": "shell"},
        ]
        for action in bad:
            with self.assertRaises((ValueError, TypeError), msg=action):
                pc.canonical(action)

    def test_only_hardware_keys_use_rf(self):
        for code in pc.KEYS.values():
            self.assertEqual(pc.canonical({"kind": "key", "code": code}), (f"key {code} 60", True))
        self.assertFalse(pc.canonical({"kind": "wake"})[1])
        self.assertFalse(pc.canonical({"kind": "path", "points": [[0, 0], [1, 1, 80]]})[1])

    def test_go(self):
        self.assertEqual(pc.canonical({"kind": "go", "dest": "graphic-themes"}), ("go 15", False))
        self.assertEqual(pc.canonical({"kind": "go", "dest": "device", "index": 3}), ("go 21 3", False))


class Frames(unittest.TestCase):
    def test_crop_padded_stride(self):
        stride = 512
        page = b"".join(bytes([r % 200]) * 480 + b"\xEE" * 32 for r in range(320))
        out = pc.crop(page, stride)
        self.assertEqual(len(out), pc.FRAME_BYTES)
        self.assertNotIn(b"\xEE", out)

    def test_png(self):
        png = pc.rgb565_to_png(b"\x00\xF8" * (240 * 320))
        self.assertTrue(png.startswith(b"\x89PNG"))
        idat = png[png.index(b"IDAT") + 4:]
        raw = zlib.decompressobj().decompress(idat)
        self.assertEqual(raw[1:4], b"\xFF\x00\x00")  # pure red


def snap(n, user="someone", **kw):
    base = {"repo": gw.UPSTREAM, "number": n, "title": f"PR {n}", "url": f"https://github.com/{gw.UPSTREAM}/pull/{n}",
            "user": user, "draft": False, "labels": [], "sha": "a" * 40, "ci": "running", "ci_failed": [],
            "reviews": {}, "mergeable": True, "files": []}
    base.update(kw)
    return base


class GitHubRules(unittest.TestCase):
    def test_areas(self):
        self.assertEqual(gw.classify(["payload/source/remote/remote_ui.c", "payload/source/hub_ws.c", "docs/API.md"]),
                         ["950", "hub", "docs"])
        self.assertEqual(gw.area("remote/themes/neon.json"), "950")
        self.assertEqual(gw.area("app/ui/src/x.ts"), "app")
        self.assertEqual(gw.area("README.md"), "docs")

    def test_ci_summary_uses_latest_run_per_workflow(self):
        runs = [{"id": 1, "name": "CI", "status": "completed", "conclusion": "failure", "html_url": "u1"},
                {"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
                {"id": 3, "name": "Host Tools", "status": "in_progress", "conclusion": None}]
        self.assertEqual(gw.ci_summary(runs)["state"], "running")
        runs.append({"id": 4, "name": "App UI", "status": "completed", "conclusion": "failure", "html_url": "u4"})
        s = gw.ci_summary(runs)
        self.assertEqual((s["state"], s["failed"], s["url"]), ("failing", ["App UI"], "u4"))
        self.assertEqual(gw.ci_summary([{"id": 5, "name": "CI", "status": "completed", "conclusion": "action_required"}])["state"],
                         "approval")
        self.assertEqual(gw.ci_summary([])["state"], "none")

    def test_review_summary(self):
        r = lambda who, st: {"user": {"login": who}, "state": st}
        self.assertEqual(gw.review_summary([r("a", "CHANGES_REQUESTED"), r("a", "APPROVED")], "me")["state"], "approved")
        self.assertEqual(gw.review_summary([r("a", "APPROVED"), r("a", "COMMENTED")], "me")["state"], "approved")
        self.assertEqual(gw.review_summary([r("me", "APPROVED")], "me")["state"], "none")  # own reviews don't count
        self.assertEqual(gw.review_summary([r("a", "APPROVED"), r("b", "CHANGES_REQUESTED")], "me"),
                         {"state": "changes", "by": ["b"]})

    def test_triage_columns(self):
        col = gw.triage_column
        self.assertEqual(col({"draft": True, "labels": ["ready to merge"]}), "draft")
        self.assertEqual(col({"labels": ["blocked", "ready to merge"]}), "blocked")
        self.assertEqual(col({"labels": ["needs Hub test", "waiting on PR author"]}), "hardware")
        self.assertEqual(col({"labels": ["waiting on review"], "mergeable": False}), "author")
        self.assertEqual(col({"labels": ["waiting on review"]}), "maintainer")
        self.assertEqual(col({"labels": [], "review": {"state": "approved"}, "ci": {"state": "passing"}}), "ready")
        self.assertEqual(col({"labels": [], "user": gw.MAINTAINER}), "own")
        self.assertEqual(col({"labels": [], "user": "x"}), "maintainer")
        self.assertEqual(gw.waiting_on({"labels": [], "user": "x", "ci": {"state": "failing"}}), "you")

    def test_overlaps_ignore_docs_and_translations_for_pairs(self):
        files = {"A": ["payload/source/hub_ws.c", "docs/API.md", "app/ui/src/lib/i18n/locales/de.ts"],
                 "B": ["payload/source/hub_ws.c", "docs/API.md"], "C": ["docs/API.md", "app/ui/src/lib/i18n/locales/de.ts"]}
        ov = gw.overlaps(files)
        self.assertEqual(ov[0], {"file": "payload/source/hub_ws.c", "prs": ["A", "B"], "noise": False})
        self.assertTrue(all(o["noise"] for o in ov[1:]))
        self.assertEqual(gw.overlap_pairs(files), {("A", "B"): ["payload/source/hub_ws.c"]})

    def test_release_notes(self):
        merged = [{"number": 2, "title": "feat(ui): thing", "user": "x", "labels": [], "merged_at": 2},
                  {"number": 1, "title": "Something", "user": "y", "labels": ["bug"], "merged_at": 1},
                  {"number": 3, "title": "chore: tidy", "user": "z", "labels": [], "merged_at": 3}]
        notes = gw.release_notes("v1.0", merged)
        self.assertNotIn("@", notes)  # pasting it must notify nobody
        self.assertLess(notes.index("### Fixes"), notes.index("Something (#1)"))
        self.assertLess(notes.index("### Features"), notes.index("feat(ui): thing (#2)"))
        self.assertLess(notes.index("### Other"), notes.index("chore: tidy (#3)"))

    def test_html_url(self):
        self.assertEqual(gw.html_url("https://api.github.com/repos/o/r/pulls/12"), "https://github.com/o/r/pull/12")
        self.assertEqual(gw.html_url("https://api.github.com/repos/o/r/issues/3"), "https://github.com/o/r/issues/3")
        self.assertIsNone(gw.html_url("https://example.com/x"))


class GitHubDiff(unittest.TestCase):
    def kinds(self, events):
        return [(e["level"], e["kind"], e["number"]) for e in events]

    def test_review_on_my_pr_alerts_others_stay_quiet(self):
        old = {"m": snap(1, ME), "o": snap(2)}
        new = {"m": snap(1, ME, reviews={"9": ["iranl", "CHANGES_REQUESTED"]}),
               "o": snap(2, reviews={"8": ["iranl", "APPROVED"]})}
        out = diff_prs(old, new, {})
        self.assertIn(("alert", "review", 1), self.kinds(out))
        self.assertIn(("quiet", "review", 2), self.kinds(out))
        self.assertIn("asked for changes", [e["text"] for e in out if e["number"] == 1][0])

    def test_labels_ci_and_merge_on_my_pr(self):
        old = {"m": snap(1, ME)}
        new = {"m": snap(1, ME, labels=["waiting on PR author"], ci="failing", ci_failed=["CI"])}
        self.assertEqual(sorted(self.kinds(diff_prs(old, new, {}))), [("alert", "ci", 1), ("alert", "labels", 1)])
        gone = {"m": ("merged", snap(1, ME))}
        self.assertEqual(self.kinds(diff_prs(old, {}, gone)), [("alert", "merged", 1)])

    def test_conflict_only_when_known_mergeable_turns_false(self):
        # GitHub's 'null' (still computing) must not count as a fresh conflict.
        old = {"m": snap(1, ME, mergeable=None)}
        self.assertEqual(diff_prs(old, {"m": snap(1, ME, mergeable=False)}, {}), [])
        old = {"m": snap(1, ME, mergeable=True)}
        self.assertEqual(self.kinds(diff_prs(old, {"m": snap(1, ME, mergeable=False)}, {})), [("alert", "conflict", 1)])

    def test_new_overlap_with_my_pr(self):
        old = {"m": snap(1, ME, files=["payload/source/remote/a.c"]), "o": snap(2, files=["docs/x.md"])}
        new = {"m": snap(1, ME, files=["payload/source/remote/a.c"]),
               "o": snap(2, files=["docs/x.md", "payload/source/remote/a.c"])}
        out = diff_prs(old, new, {})
        self.assertEqual(self.kinds(out), [("notice", "overlap", 2)])
        self.assertIn("your #1", out[0]["text"])
        self.assertEqual(diff_prs(new, new, {}), [])

    def test_store_downgrades_a_second_ping_from_the_same_person(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "t.sqlite")
        st = gw.Store(path)
        e = {"level": "alert", "kind": "review", "repo": gw.UPSTREAM, "number": 1, "title": "t", "text": "x", "actor": "a", "url": None}
        first = st.add_events([e])[0]
        second = st.add_events([dict(e, kind="notification")])[0]
        self.assertEqual((first["level"], second["level"]), ("alert", "notice"))
        st.db.close()


class FakeOut:
    def __init__(self, lines):
        self.lines = list(lines)

    def readline(self, deadline):
        return self.lines.pop(0)


class FakeChannel:
    def __init__(self, lines):
        import threading
        self.lock = threading.Lock()
        self.out = FakeOut(lines)
        self.sent = []
        self.closed = False

    def send(self, text):
        self.sent.append(text)

    def lines_until(self, sentinel, deadline):
        got = []
        while True:
            line = self.out.readline(deadline)
            if line.startswith(sentinel):
                return got, line
            got.append(line)

    def close(self):
        self.closed = True


class BusyState(unittest.TestCase):
    """Seen live on 2026-12-24: `ui_inject state` errors while a gesture holds the service."""

    def controller(self):
        ctl = pc.Controller(lambda: ["true"], pc.Bus())
        ctl.connected, ctl.status, ctl.hello = True, "online", {"stride": "480"}
        return ctl

    def test_error_replies_are_busy_not_garbage(self):
        for line in ("S ui_inject: missing or oversized UI acknowledgement",
                     "S ui_inject: automation request: Broken pipe",
                     'S ui_inject: {"ok":false,"status":"input_busy"}'):
            with self.assertRaises(pc.StateBusy):
                pc.Controller.read_state(line)
        self.assertTrue(pc.Controller.read_state('S {"ok":true,"screen_on":false}') ["ok"])

    def test_busy_check_keeps_stream_in_step_and_last_state(self):
        ctl = self.controller()
        ctl.state = {"ok": True, "screen_on": True, "view": "activities"}
        ctl.scr = FakeChannel(["S ui_inject: automation request: Broken pipe", "C cpu 1 2 3 4 5", "@@END",
                               "LEFTOVER"])
        with self.assertRaises(pc.StateBusy):
            ctl.check_screen()
        self.assertEqual(ctl.scr.out.lines, ["LEFTOVER"])          # read exactly to @@END
        self.assertEqual(ctl.state["view"], "activities")         # last good state kept

    def test_busy_never_touches_the_input_channel(self):
        ctl = self.controller()
        inp = FakeChannel([])
        ctl.inp = inp
        ctl.scr = FakeChannel(["S ui_inject: missing or oversized UI acknowledgement", "@@END"])
        ctl.poll_state = lambda: (_ for _ in ()).throw(pc.StateBusy("busy"))
        ctl.moving = True                     # makes the loop poll state rather than fetch a frame
        ctl.settings["moving"] = "settled"
        import threading
        t = threading.Thread(target=ctl.screen_loop, daemon=True)
        t.start()
        ctl.poke.set()
        t.join(0.6)
        ctl.stop.set(); ctl.poke.set()
        self.assertTrue(ctl.connected)
        self.assertFalse(inp.closed)
        self.assertGreaterEqual(ctl.busy_streak, 1)

    def test_verified_lcd_tracks_external_navigation_and_ignores_torn_capture(self):
        ctl = self.controller()
        pages = []
        ctl.bus.publish = lambda topic, data: pages.append((topic, data))
        now = pc.time.monotonic()
        screen = bytes(pc.FRAME_BYTES)
        stamp = pc.hashlib.md5(screen).hexdigest()
        home = 'S {"screen_on":true,"settled":true,"view":"activities","selected_activity":0}'
        devices = 'S {"screen_on":true,"settled":true,"view":"devices"}'
        ctl.apply_screen_check(home, (stamp, "0", screen, now, now), False, 1, 480, now)
        first = ctl.lcd
        self.assertEqual(first["page"], "theme|activities/grid0/list0")
        header = bytearray(screen)
        header[24 * 2] = 12
        digest = pc.hashlib.md5(header).hexdigest()
        with patch.object(pc.threading, "Timer"):
            ctl.apply_screen_check(devices, (digest, "torn", header, now, now), False, 1, 480, now)
        self.assertIs(ctl.lcd, first)
        self.assertEqual(ctl.frame_hash, stamp)
        ctl.apply_screen_check(devices, (digest, "0", header, now, now), False, 1, 480, now)
        self.assertEqual(ctl.lcd["page"], "theme|devices/list0")
        self.assertEqual(ctl.lcd["content"], first["content"])
        self.assertEqual(ctl.lcd["through"], first["through"])  # no PC gesture
        ctl.gesture_no += 1
        ctl.apply_screen_check(devices, None, True, 0, 480, now)
        self.assertEqual(ctl.lcd["seq"], first["seq"] + 1)
        self.assertEqual(ctl.lcd["through"], 1)  # unchanged, verified after the gesture
        self.assertEqual([k for k, _ in pages].count("frame"), 2)

    def test_screen_sample_started_before_a_gesture_is_discarded(self):
        ctl = self.controller()
        ctl.scr = FakeChannel(['S {"screen_on":true,"settled":true,"view":"settings"}', "@@END"])
        send = ctl.scr.send

        def overlap(command):
            send(command)
            ctl.perform({"kind": "wake"})

        ctl.scr.send = overlap
        with patch.object(ctl, "_perform"):
            ctl.check_screen()
        self.assertIsNone(ctl.state)
        self.assertIsNone(ctl.lcd)


class ScreenMapRules(unittest.TestCase):
    ST = {"screen_on": True, "settled": True, "busy": False, "view": "devices", "settings_page": "categories",
          "menu": False, "selected_activity": 2, "selected_device": -1, "list_offset": 0, "home_offset": 0}

    def test_page_key_names_settled_pages_only(self):
        self.assertEqual(sm.page_key(self.ST), "devices/list0")
        self.assertIsNone(sm.page_key(dict(self.ST, settled=False)))
        self.assertIsNone(sm.page_key(dict(self.ST, screen_on=False)))
        self.assertIsNone(sm.page_key(dict(self.ST, busy=True)))
        self.assertEqual(sm.page_key(dict(self.ST, view="settings", settings_page="display")), "settings/display/list0")
        self.assertEqual(sm.page_key(dict(self.ST, view="activity_commands")), "activity_commands/act2/list0")
        self.assertEqual(sm.page_key(dict(self.ST, list_offset=120)), "devices/list120")
        self.assertEqual(sm.page_label(dict(self.ST, view="settings", settings_page="theme_picker")), "Settings › theme picker")

    def test_action_sig(self):
        self.assertEqual(sm.action_sig({"kind": "key", "code": 102, "ms": 80}), "key:102")
        self.assertEqual(sm.action_sig({"kind": "tap", "x": 17, "y": 33, "ms": 60}),
                         sm.action_sig({"kind": "tap", "x": 30, "y": 47, "ms": 90}))      # same 16 px cell
        self.assertTrue(sm.action_sig({"kind": "tap", "x": 17, "y": 33, "ms": 900}).startswith("hold:"))
        self.assertEqual(sm.action_sig({"kind": "go", "dest": "display"}), "go:display:0")
        self.assertIsNone(sm.action_sig({"kind": "path", "points": [[0, 0], [0, 50, 100]]}))      # a scroll
        self.assertEqual(sm.action_sig({"kind": "path", "points": [[200, 200], [120, 210, 40], [50, 205, 30]]}), "swipe:left")
        self.assertEqual(sm.action_sig({"kind": "path", "points": [[40, 200], [190, 190, 60]]}), "swipe:right")
        self.assertIsNone(sm.action_sig({"kind": "path", "points": [[40, 200], [90, 260, 60]]}))  # diagonal
        self.assertIsNone(sm.action_sig({"kind": "wake"}))

    def test_status_bar_comes_from_the_live_picture(self):
        page, live = bytes(sm.FRAME_BYTES), b"\xff" * sm.FRAME_BYTES
        out = sm.with_fresh_status(page, live)
        px = lambda x, y: out[2 * (y * sm.W + x)]
        self.assertEqual(px(200, 5), 0xFF)      # clock corner refreshed
        self.assertEqual(px(40, 5), 0xFF)       # signal refreshed
        self.assertEqual(px(120, 5), 0)         # the page title stays the stored page's
        self.assertEqual(px(200, 100), 0)       # below the status bar stays the stored page's
        self.assertEqual(sm.with_fresh_status(page, None), page)

    def test_learn_and_predict(self):
        import os, tempfile
        m = sm.ScreenMap(os.path.join(tempfile.mkdtemp(), "map.sqlite"))
        frame = bytes(range(256)) * (sm.FRAME_BYTES // 256)
        self.assertIsNone(m.predict("activities/list0", "key:102"))
        m.learn_page("devices/list0", "Devices", frame)
        m.learn_move("activities/list0", "key:102", "devices/list0")
        key, label, got = m.predict("activities/list0", "key:102")
        self.assertEqual((key, label, got), ("devices/list0", "Devices", frame))
        m.learn_page("settings/display/list0", "Settings › display", frame)
        m.learn_move("activities/list0", "key:102", "settings/display/list0")   # the UI changed: latest wins
        self.assertEqual(m.predict("activities/list0", "key:102")[0], "settings/display/list0")
        self.assertEqual(m.counts(), {"pages": 2, "moves": 1})
        m.close()


class Predictions(unittest.TestCase):
    """The bridge shows what a move led to last time, and files what it really led to."""

    def controller(self):
        import os, tempfile
        ctl = pc.Controller(lambda: ["true"], pc.Bus(), sm.ScreenMap(os.path.join(tempfile.mkdtemp(), "m.sqlite")))
        ctl.events = []
        ctl.bus.publish = lambda kind, data: ctl.events.append((kind, data))
        ctl.state, ctl.state_at = dict(ScreenMapRules.ST, view="activities"), pc.time.monotonic()
        ctl.frame, ctl.frame_hash = bytes(sm.FRAME_BYTES), "a"
        return ctl

    def test_unmapped_move_waits_then_is_learned(self):
        ctl = self.controller()
        ctl.start_prediction({"kind": "key", "code": 102, "ms": 80})
        self.assertEqual(ctl.events[-1][0], "predict")
        self.assertEqual(ctl.events[-1][1]["kind"], "wait")
        ctl.state = dict(ScreenMapRules.ST)                 # the remote settled on Devices
        ctl.frame, ctl.frame_hash = b"\x11" * sm.FRAME_BYTES, "b"
        ctl.page_settled()
        end = [d for k, d in ctl.events if k == "predict_end"][-1]
        self.assertEqual(end["label"], "Devices")
        self.assertIsNone(end["matched"])
        # Next time from Activities, Devices comes from the map.
        ctl.state = dict(ScreenMapRules.ST, view="activities")
        ctl.start_prediction({"kind": "key", "code": 102, "ms": 80})
        self.assertEqual(ctl.events[-1][1]["kind"], "map")
        self.assertEqual(ctl.pred["key"], "theme|devices/list0")
        ctl.state = dict(ScreenMapRules.ST)
        ctl.page_settled()
        self.assertTrue([d for k, d in ctl.events if k == "predict_end"][-1]["matched"])

    def test_rf_keys_dont_dim_the_screen_and_off_means_off(self):
        ctl = self.controller()
        ctl.start_prediction({"kind": "key", "code": 115, "ms": 80})      # Volume +, not mapped
        self.assertFalse([k for k, _ in ctl.events if k == "predict"])
        ctl.settings["predict"] = "off"
        ctl.start_prediction({"kind": "key", "code": 102, "ms": 80})
        self.assertFalse([k for k, _ in ctl.events if k == "predict"])
        self.assertEqual(ctl.learn_from, ("theme|activities/grid0/list0", "key:102"))   # still learns while off

    def test_a_drag_guess_always_gets_an_answer(self):
        ctl = self.controller()
        ctl.awaiting_settle = True                      # a drag ran; the bridge had no guess of its own
        ctl.state = dict(ScreenMapRules.ST)
        ctl.page_settled()
        end = [d for k, d in ctl.events if k == "predict_end"][-1]
        self.assertEqual((end["id"], end["label"], end["cancelled"]), (0, "Devices", False))
        self.assertFalse(ctl.awaiting_settle)

    def test_swipes_are_learned_and_peeked(self):
        ctl = self.controller()
        swipe = {"kind": "path", "points": [[200, 200], [120, 200, 40], [50, 200, 30]], "fling": True}
        self.assertIsNone(ctl.peek("left"))
        ctl.start_prediction(swipe)
        ctl.state = dict(ScreenMapRules.ST, view="numpad")
        ctl.frame, ctl.frame_hash = b"\x22" * sm.FRAME_BYTES, "c"
        ctl.page_settled()
        ctl.state = dict(ScreenMapRules.ST, view="activities")
        self.assertEqual(ctl.peek("left")[sm.W * 2 * 100], 0x22)       # below the status bar: the stored Numpad page
        self.assertIsNone(ctl.peek("right"))
        self.assertIsNone(ctl.peek("up"))

    def test_back_swipe_does_not_offer_a_learned_favorites_picture(self):
        ctl = self.controller()
        source = ctl.pkey(ctl.state)
        favorites = "theme|favorites/act2/list0"
        ctl.map.learn_page(favorites, "Favorites", ctl.frame)
        ctl.map.learn_move(source, "swipe:right", favorites)
        self.assertEqual(ctl.map.predict(source, "swipe:right")[0], favorites)
        ctl.start_prediction({"kind": "path", "points": [[40, 160], [200, 160, 60]]})
        self.assertIsNone(ctl.peek("right"))
        self.assertIsNone(ctl.pred)
        self.assertEqual(ctl.learn_from, (source, "swipe:right"))

    def test_lookahead_uses_exact_same_theme_edges(self):
        ctl = self.controller()
        ctl.connected = True
        future = "theme|activity_commands/act2/list0"
        previous = "theme|favorites/act2/list0"
        ctl.map.learn_page(previous, "Favorites", ctl.frame)
        ctl.map.learn_move(future, "swipe:right", previous)
        ctl.lcd = {"page": ctl.pkey(ctl.state)}
        self.assertEqual(ctl.peek("right", future, with_page=True, chain=True)[0], previous)
        self.assertIsNone(ctl.peek("right", future))
        self.assertIsNone(ctl.peek("right", future.replace("act2", "act3"), with_page=True, chain=True))
        self.assertIsNone(ctl.peek("right", future.replace("theme|", "old|"), with_page=True, chain=True))

    def test_activity_grid_learns_vertical_edges_without_changing_list_drags(self):
        ctl = self.controller()
        grid0 = ctl.pkey(ctl.state)
        up = {"kind": "path", "points": [[120, 245], [120, 90, 100]]}
        self.assertIsNone(sm.action_sig(up, "theme|devices/list0"))
        ctl.start_prediction(up)
        self.assertEqual(ctl.learn_from, (grid0, "swipe:up"))
        ctl.state["selected_activity"] = sm.GRID_SIZE
        grid1 = ctl.pkey(ctl.state)
        ctl.page_settled()
        ctl.state["selected_activity"] = 0
        self.assertEqual(ctl.peek("up", with_page=True), (grid1, ctl.frame))

    def test_settings_swipes_cache_each_selection_in_its_own_screen(self):
        ctl = self.controller()
        up = {"kind": "path", "points": [[120, 230], [120, 90, 80]]}
        for page in ("categories", "display", "controls", "power", "system", "theme_schedule", "theme_picker"):
            first = dict(ScreenMapRules.ST, view="settings", settings_page=page, settings_selection=0)
            second = dict(first, settings_selection=1, local_focus=True)
            ctl.state = first
            source = ctl.pkey(first)
            ctl.start_prediction(up)
            self.assertEqual(ctl.learn_from, (source, "swipe:up"))
            ctl.state = second
            ctl.frame = b"\x22" * sm.FRAME_BYTES
            ctl.page_settled()
            self.assertNotEqual(source, ctl.pkey(second))
            ctl.state = first
            self.assertIsNotNone(ctl.peek("up"))
            self.assertIsNone(ctl.peek("down"))
        ctl.state = dict(ScreenMapRules.ST)
        self.assertIsNone(ctl.peek("up"))


class UsbLink(unittest.TestCase):
    def test_link_present_is_a_local_address_check(self):
        ctl = pc.Controller(lambda: ["true"], pc.Bus())
        ctl.pc_ip = "127.0.0.1"
        self.assertTrue(ctl.link_present())
        ctl.pc_ip = "192.0.2.77"          # a documentation address no PC has
        self.assertFalse(ctl.link_present())
        ctl.pc_ip = None                  # the simulator
        self.assertTrue(ctl.link_present())


class BackupRules(unittest.TestCase):
    def test_names_digest_and_changes(self):
        self.assertEqual(bk.safe_name("before theme/work: v2!"), "before themework v2")
        self.assertEqual(bk.safe_name("../../x"), "x")
        a = {"version": 1, "timestamp": 1, "devices": [1], "activities": [2]}
        b = dict(a, timestamp=99)
        self.assertEqual(bk.bundle_digest(a), bk.bundle_digest(b))          # only the export time differs
        c = dict(b, activities=[3])
        self.assertNotEqual(bk.bundle_digest(a), bk.bundle_digest(c))
        self.assertEqual(bk.changed_sections(a, c), ["activities"])
        self.assertEqual(bk.changed_sections(None, c), [])

    def test_retention_and_schedule(self):
        entries = [{"kind": "auto", "when": i, "id": f"a{i}"} for i in range(13)] + [{"kind": "manual", "when": 1, "id": "m"}]
        self.assertEqual([e["id"] for e in bk.to_prune(entries, 10)], ["a2", "a1", "a0"])   # manual ones never
        self.assertTrue(bk.due("daily", None))
        self.assertFalse(bk.due("daily", 1000, now=1000 + 3600))
        self.assertTrue(bk.due("weekly", 0, now=8 * 86400))
        self.assertFalse(bk.due("off", None))

    def test_token_is_encrypted_for_this_user(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "t.bin")
        bk.save_token(path, "pat_0123456789abcdef")
        with open(path, "rb") as f:
            self.assertNotIn(b"pat_0123", f.read())
        self.assertEqual(bk.load_token(path), "pat_0123456789abcdef")


class HubServices(unittest.TestCase):
    """Use dummy credentials and a fake HTTP transport. Never connect to hardware."""

    def setUp(self):
        from unittest.mock import Mock, patch
        self.runner = object.__new__(pc.BackupRunner)
        self.runner.sim = False
        self.runner.service_lock = pc.threading.Lock()
        self.runner.ctl = Mock(settings={"hub_address": "http://hub.invalid:8089"})
        self.runner.token_path = Mock()
        self.runner.token_path.exists.return_value = True
        self.patch = patch.object(bk, "load_token", return_value="dummy_token")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        opener = patch.object(bk.urllib.request, "build_opener")
        self.client = opener.start().return_value
        self.addCleanup(opener.stop)
        self.flags = {"ok": True, "rf_enabled": True, "bt_enabled": False}

    def replies(self, *states):
        import json
        from unittest.mock import MagicMock
        def answer(state):
            resp = MagicMock()
            resp.__enter__.return_value.read.return_value = json.dumps(state).encode()
            return resp
        self.client.open.side_effect = [answer(s) for s in states]

    def change(self, service, enabled, address="http://hub.invalid:8089"):
        return self.runner.hub_services(dict(service=service, enabled=enabled, address=address))

    def test_read_filters_settings_and_unsupported_flags(self):
        self.replies({"ok": True, "rf_enabled": False, "bt_enabled": "no", "secret": "ignored"})
        status = self.runner.hub_services({})
        self.assertEqual(status, {"ir": None, "address": "http://hub.invalid:8089", "rf": False, "bt": None})
        req = self.client.open.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, "http://hub.invalid:8089/api/services")
        self.assertEqual(req.get_header("Authorization"), "Bearer dummy_token")

    def test_ir_checks_both_emitters_before_and_after_the_write(self):
        import json
        services = dict(self.flags, ir_hub_enabled=True)
        before = {"ok": True, "ir_hub_enabled": True, "ir_remotes": [{"enabled": True}], "ir_enabled": True}
        after = {"ok": True, "ir_hub_enabled": False, "ir_remotes": [{"enabled": False}], "ir_enabled": False}
        self.replies(services, before, after, dict(services, ir_hub_enabled=False), after)
        result = self.change("ir", False)
        self.assertIs(result["ir"], False)
        self.assertIs(result["rf"], True)
        self.assertIs(result["bt"], False)
        calls = [c.args[0] for c in self.client.open.call_args_list]
        self.assertEqual([req.get_method() for req in calls], ["GET", "GET", "POST", "GET", "GET"])
        self.assertTrue(calls[1].full_url.endswith("/api/services/ir"))
        self.assertTrue(calls[2].full_url.endswith("/api/services/ir-toggle"))
        self.assertEqual(json.loads(calls[2].data), {"enable": False})

    def test_ir_cannot_claim_off_for_unconfirmed_partial_or_older_firmware(self):
        for remotes in (None, [], [{"enabled": None}], [{"enabled": True}], [{"enabled": False}, {"enabled": True}]):
            with self.subTest(remotes=remotes):
                resp = {"ok": True, "ir_hub_enabled": False, "ir_remotes": remotes, "ir_enabled": False}
                self.replies(dict(self.flags, ir_hub_enabled=False), resp)
                self.assertIsNone(self.runner.hub_services({})["ir"])
        self.replies(self.flags, dict(self.flags, rf_enabled=False, ir_hub_enabled=False))
        self.assertIsNone(self.runner.hub_services({})["ir"])
        self.assertIsNone(self.runner.hub_services({})["ir"])
        self.assertTrue(all(c.args[0].get_method() == "GET" for c in self.client.open.call_args_list))

    def test_ir_partial_write_is_never_reported_as_disabled(self):
        before = {"ok": True, "ir_hub_enabled": True, "ir_remotes": [{"enabled": True}], "ir_enabled": True}
        partial = {"ok": False, "ir_hub_enabled": False, "ir_remotes": [{"enabled": None}], "ir_enabled": None}
        self.replies(dict(self.flags, ir_hub_enabled=True), before, partial)
        with self.assertRaisesRegex(PermissionError, "only some"):
            self.change("ir", False)

    def test_switches_change_one_service_and_require_readback(self):
        import json
        for name, target in (("rf", False), ("bt", True)):
            self.client.open.reset_mock()
            changed = dict(self.flags, **{f"{name}_enabled": target})
            self.replies(self.flags, {"ok": True}, changed)
            self.assertIs(self.change(name, target)[name], target)
            before, write, after = [call.args[0] for call in self.client.open.call_args_list]
            self.assertEqual([r.get_method() for r in (before, write, after)], ["GET", "POST", "GET"])
            self.assertTrue(write.full_url.endswith(f"/api/services/{name}-toggle"))
            self.assertEqual(json.loads(write.data), {"enable": target})

    def test_no_write_on_noop_or_unsupported_service(self):
        self.replies(self.flags, {"ok": True})
        self.change("rf", True)
        with self.assertRaises(ValueError):
            self.change("bt", True)
        self.assertTrue(all(c.args[0].get_method() == "GET" for c in self.client.open.call_args_list))

    def test_refuses_uncertain_or_changed_targets(self):
        with self.assertRaises(ValueError):
            self.change("rf", "false")
        with self.assertRaises(PermissionError):
            self.change("bt", True, "http://other.invalid")
        with self.assertRaises(ValueError):
            self.change("dry_run", True)
        self.runner.sim = True
        with self.assertRaises(ValueError):
            self.change("rf", False)
        self.client.open.assert_not_called()

    def test_change_requires_a_fresh_confirmed_state(self):
        self.replies(self.flags, {"ok": True}, self.flags)
        with self.assertRaises(PermissionError):
            self.change("rf", False)

    def test_refuses_redirect_and_sanitises_failures(self):
        self.assertIsNone(bk._NoHubRedirect().redirect_request(None, None, 302, "", {}, "http://other.invalid"))
        self.client.open.side_effect = OSError("dummy_token")
        with self.assertRaises(bk.HubError) as err:
            self.runner.hub_services({})
        self.assertNotIn("dummy_token", str(err.exception))

    def test_service_controls_do_not_operate_the_remote_or_dry_run(self):
        for bad in ("wifi", "dry_run", "/api/settings"):
            with self.assertRaises(ValueError):
                self.change(bad, False)
        self.runner.token_path.exists.return_value = False
        with self.assertRaises(ValueError):
            self.runner.hub_services({})
        self.client.open.assert_not_called()

    def test_status_without_required_flags_does_not_change_the_hub(self):
        self.replies({"ok": False}, {"ok": True, "rf_enabled": 1})
        with self.assertRaises(bk.HubError):
            self.change("bt", True)
        with self.assertRaises(ValueError):
            self.change("rf", False)
        self.assertTrue(all(call.args[0].data is None for call in self.client.open.call_args_list))


class HubBackup(unittest.TestCase):
    """Against a stand-in Hub on 127.0.0.1."""

    def setUp(self):
        import http.server, threading, tempfile
        test = self
        self.bundle = {"version": 1, "timestamp": 1, "devices": {"d": 1}, "activities": {"a": 1}, "settings": {}, "mqtt": {},
                       "secrets_left_out": [{"section": "wifi"}]}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer pat_good":
                    self.send_response(401); self.end_headers(); self.wfile.write(b'{"error":"auth"}'); return
                body = pc.json.dumps(dict(test.bundle, timestamp=pc.time.time())).encode()
                self.send_response(200); self.send_header("X-Checksum-CRC32", "123"); self.end_headers(); self.wfile.write(body)
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addr = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.store = bk.Store(tempfile.mkdtemp())

    def tearDown(self):
        self.srv.shutdown()

    def test_backup_skip_unchanged_and_changes(self):
        r1 = bk.backup_hub(self.store, self.addr, "pat_good", "auto")
        self.assertTrue(r1["saved"]["file"].endswith("_auto.json"))
        self.assertEqual(bk.backup_hub(self.store, self.addr, "pat_good", "auto")["skipped"], True)
        self.bundle["activities"] = {"a": 2}
        r3 = bk.backup_hub(self.store, self.addr, "pat_good", "manual", "before change")
        self.assertEqual(r3["saved"]["changed"], ["activities"])
        self.assertEqual(r3["saved"]["name"], "before change")
        self.assertEqual(len(self.store.list("hub")), 2)

    def test_bad_token_says_what_to_do(self):
        with self.assertRaises(bk.HubError) as cm:
            bk.backup_hub(self.store, self.addr, "pat_bad", "auto")
        self.assertIn("access token", str(cm.exception))


class RemoteBackup(unittest.TestCase):
    def test_tar_from_the_simulator(self):
        import sys, tempfile, tarfile
        store = bk.Store(tempfile.mkdtemp())
        res = bk.backup_remote(store, [sys.executable, "-u", str(pc.HERE / "sim950.py")], "most", "auto", "",
                               {"ui_md5": "abc", "conf_md5": "def"})
        path = store.folder("950") / res["saved"]["file"]
        with tarfile.open(path) as t:
            self.assertIn("remote_settings.conf", t.getnames())
        self.assertEqual(store.list("950")[0]["ui_md5"], "abc")
        self.assertIn("--exclude='./remote_ui.bak*'", bk.remote_command("most"))
        self.assertNotIn("--exclude", bk.remote_command("all"))


class MapHealth(unittest.TestCase):
    def test_theme_now(self):
        info = {"theme": "theme-neon", "theme_auto": "0", "theme_day": "light", "theme_night": "dark",
                "night_start": "16", "night_end": "7"}
        self.assertEqual(pc.Controller.theme_now(info, hour=20), "theme-neon")
        info["theme_auto"] = "1"
        self.assertEqual(pc.Controller.theme_now(info, hour=20), "dark")
        self.assertEqual(pc.Controller.theme_now(info, hour=3), "dark")
        self.assertEqual(pc.Controller.theme_now(info, hour=12), "light")

    def test_reasons_for_remapping(self):
        ctl = Predictions().controller()
        ctl.update_remote_info({"ui_md5": "a" * 32, "conf_md5": "c" * 32, "theme": "theme-neon", "theme_auto": "0"})
        ctl.hub_digest = "h1"
        ctl.state = dict(ScreenMapRules.ST)
        ctl.page_settled()                                   # Devices stored under remote_ui aaaa and Hub h1
        self.assertEqual(ctl.map_status()["reasons"], [])
        ctl.hub_digest = "h2"
        self.assertIn("Hub", ctl.map_status()["reasons"][0])
        ctl.update_remote_info({"ui_md5": "b" * 32, "conf_md5": "c" * 32, "theme": "theme-neon", "theme_auto": "0"})
        self.assertIn("remote_ui", ctl.map_status()["reasons"][0])
        ctl.update_remote_info({"ui_md5": "b" * 32, "conf_md5": "d" * 32, "theme": "light", "theme_auto": "0"})
        st = ctl.map_status()
        self.assertEqual(st["theme_pages"], 0)
        self.assertIn("theme is now light", st["reasons"][-1])

    def test_jumps_predict_from_anywhere(self):
        import os, tempfile
        m = sm.ScreenMap(os.path.join(tempfile.mkdtemp(), "m.sqlite"))
        m.learn_page("t|settings/display/list0", "Settings › display", bytes(sm.FRAME_BYTES))
        m.learn_move("t|activities/list0", "go:display:0", "t|settings/display/list0")
        self.assertEqual(m.predict("t|devices/list0", "go:display:0")[0], "t|settings/display/list0")
        self.assertIsNone(m.predict("other|devices/list0", "go:display:0"))        # not across themes
        self.assertEqual(m.route_to("t|settings/display/list0"), ["display", "0"])


class UsbRate(unittest.TestCase):
    def reading(self, ctl, count, dt):
        ctl.scr = FakeChannel([f"IRQ  58:  {count}     cp_intc  musb-hdrc", "@@END"])
        ctl.irq_prev = (ctl.irq_prev[0], ctl.irq_prev[1] - dt) if ctl.irq_prev else None
        ctl.check_irq()

    def test_own_traffic_is_ignored_and_two_highs_warn(self):
        ctl = pc.Controller(lambda: ["true"], pc.Bus())
        ctl.events = []
        ctl.bus.publish = lambda kind, data: ctl.events.append((kind, data))
        self.reading(ctl, 1000, 0)                       # first reading: nothing to compare
        self.reading(ctl, 1700, 10)                      # 70/s: fine
        self.assertEqual(ctl.irq_s, 70)
        ctl.own_usb_at = pc.time.monotonic()             # this app fetched a picture
        self.reading(ctl, 11700, 10)                     # 1000/s, but our own: skipped
        self.assertEqual(ctl.irq_s, 70)
        ctl.own_usb_at = 0.0                             # quiet again
        self.reading(ctl, 21700, 10)                     # 1000/s, nobody of ours
        self.assertFalse(ctl.events[-1][1]["high"])      # one high reading isn't enough
        self.reading(ctl, 31700, 10)
        self.assertTrue(ctl.events[-1][1]["high"])


class SharedMoves(unittest.TestCase):
    def test_a_move_on_one_device_page_predicts_for_all(self):
        import os, tempfile
        m = sm.ScreenMap(os.path.join(tempfile.mkdtemp(), "m.sqlite"))
        m.learn_page("t|devices/list0", "Devices", bytes(sm.FRAME_BYTES))
        m.learn_page("t|devices/dev2/list0", "Devices", bytes(sm.FRAME_BYTES))
        m.learn_move("t|devices/dev2/list0", "swipe:right", "t|devices/list0")
        self.assertEqual(m.predict("t|devices/dev7/list0", "swipe:right")[0], "t|devices/list0")
        self.assertIsNone(m.predict("t|devices/dev7/list40", "swipe:right"))      # a different page shape
        m.learn_move("t|devices/list0", "tap:1:5", "t|devices/dev2/list0")          # leads to a device: not shared
        m.learn_move("t|devices/dev2/list0", "tap:5:5", "t|devices/dev2/list0")
        self.assertIsNone(m.predict("t|devices/dev7/list0", "tap:5:5"))
        self.assertEqual(sm.page_shape("t|activity_commands/act3/list0"), "t|activity_commands/act*/list0")


class RefusedMoves(unittest.TestCase):
    def test_bad_home_jumps_are_dropped_on_open(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "m.sqlite")
        m = sm.ScreenMap(path)
        m.learn_page("t|numpad/list0", "Numpad", bytes(sm.FRAME_BYTES))
        m.learn_page("t|favorites/act1/list0", "Favorites", bytes(sm.FRAME_BYTES))
        m.learn_move("t|numpad/list0", "go:favorites:0", "t|numpad/list0")            # refused: stayed on Numpad
        m.learn_move("t|activities/list0", "go:favorites:0", "t|favorites/act1/list0")  # a real one
        m.close()
        m = sm.ScreenMap(path)
        self.assertEqual(m.counts()["moves"], 1)
        self.assertEqual(m.predict("t|numpad/list0", "go:favorites:0")[0], "t|favorites/act1/list0")


@unittest.skipUnless(pc.os.name == "nt", "Windows shortcut")
class StartMenuShortcut(unittest.TestCase):
    def test_shortcut_runs_pythonw_on_the_app(self):
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as d:
            os.environ["PCC_SHORTCUT_DIR"] = d
            try:
                lnk = pc.make_shortcut()
            finally:
                del os.environ["PCC_SHORTCUT_DIR"]
            self.assertEqual(lnk.name, "ng-pc.lnk")
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); "
                                  "$s.TargetPath; $s.Arguments; $s.WorkingDirectory; $s.IconLocation"],
                                 env=dict(os.environ, L=str(lnk)), capture_output=True, text=True).stdout.splitlines()
            self.assertTrue(out[0].lower().endswith("pythonw.exe"), out[0])
            self.assertEqual(out[1], f'"{pc.HERE / "pc_control.py"}"')
            self.assertEqual(out[2], str(pc.HERE))
            self.assertEqual(out[3], f"{pc.WEB / 'icon.ico'},0")
            self.assertTrue((pc.WEB / "icon.ico").is_file())


class GitHubIdentity(unittest.TestCase):
    def make(self, user):
        import tempfile, os
        d = tempfile.mkdtemp()
        return gw.Watcher(lambda *a: None, lambda: "1m", lambda *a: None, store=gw.Store(os.path.join(d, "t.sqlite")),
                          user=lambda: user)

    def test_no_github_cli_reads_anonymously(self):
        from unittest import mock
        w = self.make("someone")
        with mock.patch.object(gw.subprocess, "run", side_effect=OSError("no gh")):
            self.assertIsNone(w.api.token())
        self.assertEqual(w.me, "someone")          # still reads as the signed-in account, from public data
        sent = {}
        def fake_open(req, timeout=0):
            sent.update(dict(req.header_items()))
            raise gw.urllib.error.URLError("offline")
        with mock.patch.object(gw.urllib.request, "urlopen", fake_open), self.assertRaises(gw.GitHubError):
            w.api.get("/repos/Harmony-NG/harmony-ng")
        self.assertNotIn("Authorization", sent)

    def test_fork_only_when_it_is_a_fork_of_harmony_ng(self):
        from unittest import mock
        w = self.make("someone")
        w.api.user = "someone"
        with mock.patch.object(w.api, "get", return_value={"fork": True, "full_name": "someone/harmony-ng",
                                                          "parent": {"full_name": "Harmony-NG/harmony-ng"}}):
            w.find_fork()
        self.assertEqual(w.fork, "someone/harmony-ng")
        w2 = self.make("other")
        w2.api.user = "other"
        with mock.patch.object(w2.api, "get", return_value={"fork": False, "full_name": "other/harmony-ng"}):
            w2.find_fork()
        self.assertIsNone(w2.fork)
        self.assertEqual(w2.repos(), (gw.UPSTREAM,))


class HubDiscovery(unittest.TestCase):
    def test_reads_a_hubs_announcement(self):
        import struct, socket
        import hub_discovery as hd
        def name(n):
            return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\x00"
        def rr(n, t, data):
            return name(n) + struct.pack(">HHIH", t, 0x8001, 120, len(data)) + data
        inst = "Living Room._harmony-ng._tcp.local"
        host = "harmony-ng-abc.local"
        txt = b"".join(bytes([len(x)]) + x for x in (b"id=abc", b"name=Living Room", b"ver=4.0.0.31", b"auth=1"))
        msg = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 3) + rr(hd.SERVICE, hd.PTR, name(inst)) \
            + rr(inst, hd.SRV, struct.pack(">HHH", 0, 0, 8089) + name(host)) + rr(inst, hd.TXT, txt) \
            + rr(host, hd.A, socket.inet_aton("192.168.1.20"))
        hubs = hd.hubs_from(hd.parse(msg))
        self.assertEqual(hubs, [{"id": "abc", "name": "Living Room", "address": "192.168.1.20", "port": 8089,
                                 "url": "http://192.168.1.20:8089", "version": "4.0.0.31", "auth": True}])


class GitHubPaneHost(unittest.TestCase):
    def test_host_project_pins_signed_packages_and_is_launched(self):
        import json, re
        proj = (pc.HERE / "host" / "PCControlHost.csproj").read_text("utf-8")
        self.assertRegex(proj, r'Microsoft.Web.WebView2" Version="\[[\d.]+\]"')        # exact version
        self.assertIn("<RestorePackagesWithLockFile>true", proj)
        lock = json.loads((pc.HERE / "host" / "packages.lock.json").read_text("utf-8"))
        self.assertIn("Microsoft.Web.WebView2", lock["dependencies"][".NETFramework,Version=v4.8"])
        self.assertEqual(pc.HOST_EXE, pc.HERE / "host" / "out" / "PCControlHost.exe")
        src = (pc.HERE / "host" / "Program.cs").read_text("utf-8")
        self.assertIn('e.Source.StartsWith(origin + "/")', src)           # only the app's page may command it


class Setup(unittest.TestCase):
    """The welcome setup's step model, key finding, and the helper install (against the simulator)."""

    def setUp(self):
        import os, tempfile
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp())
        self._env = os.environ.get("PCC_SSH_DIR")
        os.environ["PCC_SSH_DIR"] = str(self.tmp)
        self._settings = pc.SETTINGS_FILE
        pc.SETTINGS_FILE = self.tmp / "settings.json"     # never the real settings

    def tearDown(self):
        import os
        pc.SETTINGS_FILE = self._settings
        if self._env is None:
            os.environ.pop("PCC_SSH_DIR", None)
        else:
            os.environ["PCC_SSH_DIR"] = self._env

    def test_key_found_like_harmony_ngs_tools(self):
        import setup_check as sc, os, time
        self.assertFalse(sc.find_key()["found"])
        (self.tmp / "harmony_owner_rsa").write_text("old")
        (self.tmp / "harmony_owner_rsa.pub").write_text("pub")
        os.utime(self.tmp / "harmony_owner_rsa", (time.time() - 100, time.time() - 100))
        (self.tmp / "harmony_owner_work").write_text("new")
        self.assertEqual(sc.find_key()["name"], "harmony_owner_work")       # newest, never a .pub
        (self.tmp / "harmony_owner_ed25519").write_text("k")
        self.assertEqual(sc.find_key()["name"], "harmony_owner_ed25519")    # the installer's own name wins
        self.assertFalse(sc.find_key(chosen=str(self.tmp / "nope"))["found"])

    def test_ssh_reads_both_known_hosts_files_and_the_key(self):
        argv = pc.ssh_argv("C:/k/harmony_owner_ed25519")
        joined = " ".join(argv)
        self.assertIn("harmony_ng_known_hosts_remotes", joined)
        self.assertIn("harmony_ng_known_hosts\"", joined)
        self.assertIn("StrictHostKeyChecking=accept-new", argv)
        self.assertEqual(argv[argv.index("-i") + 1], "C:/k/harmony_owner_ed25519")
        self.assertEqual(argv[-1], "sh")
        self.assertNotEqual(pc.ssh_argv("k", shell=False)[-1], "sh")

    def ctx(self, **kw):
        base = {"key": {"found": True, "name": "harmony_owner_ed25519", "path": "p"}, "connected": True,
                "hello": {"version": pc.HELPER_VERSION, "service": "1", "ui_pid": "1"}, "helper_version": pc.HELPER_VERSION,
                "hub_address": "http://h:8089", "token_set": True, "backup_root": "D:/b", "github_user": "someone"}
        base.update(kw)
        return base

    def test_steps_in_order_and_all_done(self):
        import setup_check as sc
        v = sc.build(self.ctx())
        self.assertEqual([s["id"] for s in v["steps"]], list(sc.STEPS))
        self.assertEqual(v["left"], [])
        self.assertTrue(all(s["state"] == "ok" for s in v["steps"]))

    def test_view_only_when_the_firmware_has_no_service(self):
        import setup_check as sc
        v = sc.build(self.ctx(hello={"version": "", "service": "0"}))
        helper = next(s for s in v["steps"] if s["id"] == "helper")
        self.assertEqual(helper["state"], "view_only")
        self.assertIn("Update your remote's firmware", helper["detail"])
        self.assertNotIn("helper", v["left"])          # nothing the user can do: not counted as left

    def test_firmware_client_is_used_and_nothing_is_pushed(self):
        import setup_check as sc
        v = sc.build(self.ctx(hello={"version": pc.HELPER_VERSION, "service": "1", "builtin": "yes"}))
        self.assertIn("built into", next(s for s in v["steps"] if s["id"] == "helper")["detail"])
        ctl = pc.Controller(lambda: ["true"], pc.Bus())
        ctl.hello = {"builtin": "yes"}
        ok, msg = ctl.install_helper()
        self.assertFalse(ok)
        self.assertIn("built in", msg)
        self.assertIn("for f in /data/ui_inject /usr/bin/ui_inject", pc.REMOTE_DEFS)
        self.assertIn(pc.HELPER_VERSION, pc.REMOTE_DEFS)      # a firmware client is used only if its version matches

    def test_missing_steps_are_left_and_later_keeps_the_details(self):
        import setup_check as sc
        v = sc.build(self.ctx(key={"found": False}, connected=False, hub_address="", token_set=False, github_user="",
                              later=["github"]))
        st = {s["id"]: s for s in v["steps"]}
        self.assertEqual(st["key"]["state"], "missing")
        self.assertEqual(st["remote"]["state"], "waiting")
        self.assertEqual(st["helper"]["state"], "waiting")
        self.assertTrue(st["hub_backups"]["needs_hub"])
        self.assertTrue(st["github"]["later"])
        self.assertEqual(st["github"]["state"], "missing")
        self.assertEqual(st["github"]["where"], "GitHub tab › sign in on the GitHub page")
        self.assertEqual(v["left"], ["key", "remote", "hub", "hub_backups", "github"])
        self.assertFalse(st["backups_folder"]["can_later"])

    def test_changed_host_key_is_its_own_case(self):
        import setup_check as sc
        v = sc.build(self.ctx(connected=False, hostkey_changed=True))
        self.assertTrue(next(s for s in v["steps"] if s["id"] == "remote")["hostkey"])

    def test_bundled_helper_matches_its_pinned_hashes(self):
        import setup_check as sc, hashlib
        if not sc.HELPER_FILE.exists():
            # Public checkouts omit the private helper. Setup must offer USB guidance.
            v = sc.build(self.ctx(hello={"service": "1", "builtin": "no", "version": ""}))
            helper = next(s for s in v["steps"] if s["id"] == "helper")
            self.assertTrue(helper["usb_client"])
            return
        data = sc.helper_bytes()
        self.assertEqual(hashlib.md5(data).hexdigest(), sc.HELPER_MD5)
        self.assertIn(sc.HELPER_MD5, sc.helper_install_script(sc.HELPER_MD5))

    def test_install_helper_against_the_simulator(self):
        import sys, os, json
        from pathlib import Path
        import sim950, setup_check as sc, hashlib
        from unittest.mock import patch
        # Exercise the real file checks and simulator transfer with a harmless test payload.
        payload = b"ng-pc simulator fixture"
        fixture = self.tmp / "helper.dat"
        fixture.write_bytes(payload)
        pins = patch.multiple(sc, HELPER_FILE=fixture, HELPER_MD5=hashlib.md5(payload).hexdigest(),
                              HELPER_SHA256=hashlib.sha256(payload).hexdigest())
        self.addCleanup(pins.stop)
        pins.start()
        os.environ["PCC_SIM_HELPER"] = "missing"
        try:
            ctl = pc.Controller(lambda: [sys.executable, "-u", str(Path(pc.__file__).with_name("sim950.py"))], pc.Bus())
            ok, msg = ctl.install_helper()
            self.assertTrue(ok, msg)
            self.assertEqual(ctl.settings["helper_auto"], "yes")       # put back by itself after a remote restart
            self.assertEqual(json.loads(pc.SETTINGS_FILE.read_text())["helper_auto"], "yes")
            self.assertTrue(sim950.load_state().get("helper_installed"))
        finally:
            os.environ.pop("PCC_SIM_HELPER", None)
            st = sim950.load_state(); st.pop("helper_installed", None); sim950.save_state(st)

    def test_unsupported_destination_is_remembered_and_skipped_by_the_map(self):
        ctl = pc.Controller(lambda: ["true"], pc.Bus())
        ctl.remote_info = {"ui_md5": "abc"}
        reply = {"ok": False, "status": "destination_unsupported"}
        ctl.receipt({"kind": "go", "dest": "wallpaper"}, "refused", "destination_unsupported", reply, 5)
        self.assertEqual(ctl.unsupported, {"abc": {"wallpaper"}})
        ctl.receipt({"kind": "go", "dest": "themes"}, "refused", "destination_unavailable", reply, 5)
        self.assertEqual(ctl.unsupported, {"abc": {"wallpaper"}})       # "not now" is never remembered


class Screenshots(unittest.TestCase):
    """The LCD screenshot: saved from the frame the window already has, at 1-3x, with a GitHub snippet."""

    def test_saved_at_scale_with_unique_names(self):
        import tempfile, struct, zlib
        from pathlib import Path
        folder = Path(tempfile.mkdtemp()) / "new" / "shots"
        frame = bytes(pc.FRAME_BYTES)
        a = pc.save_lcd_shot(frame, folder, 2)
        b = pc.save_lcd_shot(frame, folder, 2)
        self.assertNotEqual(a, b)                       # same second, two files
        head = a.read_bytes()[:24]
        self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", head[16:24]), (480, 640))

    def test_snippet_shows_real_size_and_escapes(self):
        s = pc.shot_snippet('a"b<c>.png')
        self.assertIn('width="240" height="320"', s)
        self.assertNotIn('"b<', s)
        self.assertIn("a&quot;b&lt;c&gt;.png", s)


if __name__ == "__main__":
    unittest.main()
