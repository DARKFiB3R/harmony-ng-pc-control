"""Tests for 950 PC Control's host side: py -3.13 -B test_pc_control.py"""

import io
import random
import struct
import unittest
import zlib

import github_watch as gw
import lzo1x
import pc_control as pc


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
        self.assertEqual(pc.canonical({"kind": "tap", "x": 100, "y": 105, "ms": 84}, False), ("tap 100 105 84", False))
        cmd, _ = pc.canonical({"kind": "path", "points": [[120, 245], [120, 115, 400], [120, 115, 150]]}, False)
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
                pc.canonical(action, True)

    def test_rf_guard(self):
        with self.assertRaises(PermissionError):
            pc.canonical({"kind": "key", "code": 116}, False)
        self.assertEqual(pc.canonical({"kind": "key", "code": 116, "ms": 60}, True), ("key 116 60", True))
        self.assertEqual(pc.canonical({"kind": "key", "code": 364}, False), ("key 364 60", False))

    def test_go(self):
        self.assertEqual(pc.canonical({"kind": "go", "dest": "graphic-themes"}, False), ("go 15", False))
        self.assertEqual(pc.canonical({"kind": "go", "dest": "device", "index": 3}, False), ("go 21 3", False))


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
        old = {"m": snap(1, gw.ME), "o": snap(2)}
        new = {"m": snap(1, gw.ME, reviews={"9": ["iranl", "CHANGES_REQUESTED"]}),
               "o": snap(2, reviews={"8": ["iranl", "APPROVED"]})}
        out = gw.diff_prs(old, new, {})
        self.assertIn(("alert", "review", 1), self.kinds(out))
        self.assertIn(("quiet", "review", 2), self.kinds(out))
        self.assertIn("asked for changes", [e["text"] for e in out if e["number"] == 1][0])

    def test_labels_ci_and_merge_on_my_pr(self):
        old = {"m": snap(1, gw.ME)}
        new = {"m": snap(1, gw.ME, labels=["waiting on PR author"], ci="failing", ci_failed=["CI"])}
        self.assertEqual(sorted(self.kinds(gw.diff_prs(old, new, {}))), [("alert", "ci", 1), ("alert", "labels", 1)])
        gone = {"m": ("merged", snap(1, gw.ME))}
        self.assertEqual(self.kinds(gw.diff_prs(old, {}, gone)), [("alert", "merged", 1)])

    def test_conflict_only_when_known_mergeable_turns_false(self):
        # GitHub's 'null' (still computing) must not count as a fresh conflict.
        old = {"m": snap(1, gw.ME, mergeable=None)}
        self.assertEqual(gw.diff_prs(old, {"m": snap(1, gw.ME, mergeable=False)}, {}), [])
        old = {"m": snap(1, gw.ME, mergeable=True)}
        self.assertEqual(self.kinds(gw.diff_prs(old, {"m": snap(1, gw.ME, mergeable=False)}, {})), [("alert", "conflict", 1)])

    def test_new_overlap_with_my_pr(self):
        old = {"m": snap(1, gw.ME, files=["payload/source/remote/a.c"]), "o": snap(2, files=["docs/x.md"])}
        new = {"m": snap(1, gw.ME, files=["payload/source/remote/a.c"]),
               "o": snap(2, files=["docs/x.md", "payload/source/remote/a.c"])}
        out = gw.diff_prs(old, new, {})
        self.assertEqual(self.kinds(out), [("notice", "overlap", 2)])
        self.assertIn("your #1", out[0]["text"])
        self.assertEqual(gw.diff_prs(new, new, {}), [])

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


if __name__ == "__main__":
    unittest.main()
